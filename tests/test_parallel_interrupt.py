"""Ctrl-C and ``run_parallel``: a ``KeyboardInterrupt`` drops the items not yet started; every other
exception leaves the batch as it was.

A running item waits for events: ``submitted`` (the whole list is in the pool) and ``left`` (the
pool is being closed, any cancelling done, or the test lets the items go).
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import SimpleQueue

import pytest

import pw_foundation.parallel as parallel
from pw_foundation.output import NullReporter
from pw_foundation.parallel import resilient, run_parallel

LIMIT = 30  # seconds before a wait gives up; no passing run gets near it
MAIN = threading.main_thread().ident


class _Pool(ThreadPoolExecutor):
    batch: _Batch

    def submit(self, fn, /, *args, **kwargs):
        return super().submit(self._take, fn, *args, **kwargs)

    def _take(self, fn, *args, **kwargs) -> None:
        with self.batch.lock:
            self.batch.taken += 1
        fn(*args, **kwargs)

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        super().shutdown(wait=False, cancel_futures=cancel_futures)
        self.batch.left.set()
        super().shutdown(wait=wait)


class _Items(list):
    """A list that says when it has been iterated, and can raise part-way through."""

    def __init__(self, size: int, *, stop_at: int | None = None, stop: BaseException | None = None):
        super().__init__(range(size))
        self.submitted = threading.Event()
        self.over = False
        self._stop_at, self._stop = stop_at, stop

    def __iter__(self) -> Iterator[int]:
        try:
            for item in super().__iter__():
                if item == self._stop_at and self._stop is not None:
                    raise self._stop
                yield item
        finally:
            self.submitted.set()
            self.over = True


class _Batch:
    """Items told apart by the order they start in, from 1.

    Those in ``raises`` raise; the others wait for ``left`` from ``wait_from`` on, by default the
    one after the last that raises.
    """

    def __init__(
        self,
        items: _Items,
        raises: dict[int, BaseException] | None = None,
        *,
        wait_from: int | None = None,
    ):
        self.items, self.raises = items, raises or {}
        self.wait_from = wait_from or max(self.raises, default=0) + 1
        self.left = threading.Event()
        self.lock = threading.Lock()
        self.taken = 0  # off the pool's queue
        self.started = 0
        self.interrupted = False
        self.gave_up = False

    def _wait(self, event: threading.Event) -> None:
        if self.gave_up or not event.wait(LIMIT):
            self.gave_up = True

    def work(self, _item: int) -> None:
        with self.lock:
            self.started += 1
            position = self.started
        self._wait(self.items.submitted)
        if position in self.raises:
            raise self.raises[position]
        if position >= self.wait_from:
            self._wait(self.left)

    def main_thread_waits(self) -> None:
        """Return when every item is submitted and the main thread has stood still for a while,
        or the batch is over."""
        self.items.submitted.wait(LIMIT)
        spot, still = None, 0
        while still < 25 and not self.left.is_set():
            time.sleep(0.02)
            frame = sys._current_frames()[MAIN]
            last, spot = spot, (id(frame), frame.f_lasti)
            still = still + 1 if spot == last else 0

    def let_go_when_the_main_thread_waits(self) -> None:
        def let_go() -> None:
            self.main_thread_waits()
            if not self.interrupted:
                self.left.set()

        threading.Thread(target=let_go, daemon=True).start()

    def run(self, workers: int, fn=None, **kwargs) -> BaseException | None:
        """What ``run_parallel`` raised. No thread of its pool may outlive the call."""
        pool = type("_ThisPool", (_Pool,), {"batch": self})
        original, parallel.ThreadPoolExecutor = parallel.ThreadPoolExecutor, pool
        before = set(threading.enumerate())
        result: BaseException | None = None
        try:
            run_parallel(self.items, fn or self.work, workers, reporter=NullReporter(), **kwargs)
        except BaseException as raised:
            result = raised
        finally:
            parallel.ThreadPoolExecutor = original
        assert not self.gave_up
        assert set(threading.enumerate()) <= before
        return result


@pytest.mark.parametrize("workers", [2, 4])
@pytest.mark.parametrize("raise_at", [1, 2, 3, 9])
def test_an_interrupt_in_a_worker_drops_the_items_not_started(workers, raise_at):
    interrupt = KeyboardInterrupt()
    batch = _Batch(_Items(10 * (raise_at + workers)), {raise_at: interrupt})
    assert batch.run(workers) is interrupt
    assert raise_at <= batch.started <= raise_at + workers


@pytest.mark.parametrize("kind", [ValueError, SystemExit])
def test_an_interrupt_after_a_sibling_raised_drops_the_items_not_started(kind):
    interrupt = KeyboardInterrupt()
    # The second item waits, so the worker that ran the first runs the third.
    batch = _Batch(_Items(40), {1: kind(), 3: interrupt}, wait_from=2)
    assert batch.run(2) is interrupt
    assert 3 <= batch.started <= 4


def _in_a_child_process(function) -> list:
    """What ``function`` printed. A signal or a hang then stops the child, not the suite."""
    code = (
        f"import sys; sys.path.insert(0, {str(Path(__file__).parent)!r}); "
        f"import {function.__module__} as t; t.{function.__name__}()"
    )
    child = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=2 * LIMIT
    )
    assert child.returncode == 0, child.stderr
    return json.loads(child.stdout)


def _interrupted_before_instruction(number: int) -> list | None:
    """Interrupt the main thread before the ``number``-th instruction it runs after the last
    submission; ``None`` when it stood still before that. The first item calls exit."""
    batch, seen = _Batch(_Items(12), {1: SystemExit(1)}, wait_from=3), 0
    tool, instruction = 3, sys.monitoring.events.INSTRUCTION

    def before(code, _offset) -> None:
        nonlocal seen
        if threading.get_ident() != MAIN or code.co_filename == __file__:
            return
        if batch.items.over and not batch.left.is_set():
            seen += 1
            if seen == number:
                sys.monitoring.set_events(tool, 0)
                batch.interrupted = True
                raise KeyboardInterrupt

    batch.let_go_when_the_main_thread_waits()
    sys.monitoring.use_tool_id(tool, __name__)
    sys.monitoring.register_callback(tool, instruction, before)
    sys.monitoring.set_events(tool, instruction)
    raised = batch.run(2)
    sys.monitoring.set_events(tool, 0)
    sys.monitoring.free_tool_id(tool)
    return [type(raised).__name__, batch.started <= 4] if seen == number else None


def _interrupt_each_instruction_of_the_wait() -> None:
    outcomes = map(_interrupted_before_instruction, itertools.count(1))
    print(json.dumps(list(itertools.takewhile(lambda outcome: outcome is not None, outcomes))))


def test_an_interrupt_at_any_point_of_the_wait_drops_the_items_not_started():
    outcomes = _in_a_child_process(_interrupt_each_instruction_of_the_wait)
    assert len(outcomes) >= 20
    assert outcomes == [["KeyboardInterrupt", True]] * len(outcomes)


def _interrupt_while_the_main_thread_waits() -> None:
    batch, landed = _Batch(_Items(40)), []

    def handler(signum, frame) -> None:
        landed.append(signum)
        signal.default_int_handler(signum, frame)

    def interrupt() -> None:
        while batch.started < 2:
            time.sleep(0.02)
        batch.main_thread_waits()
        while not landed:
            signal.pthread_kill(MAIN, signal.SIGINT)
            # One that lands just before the thread blocks goes unseen until the next.
            batch.left.wait(1)

    signal.signal(signal.SIGINT, handler)
    threading.Thread(target=interrupt, daemon=True).start()
    raised = batch.run(2)
    print(json.dumps([type(raised).__name__, batch.started, batch.taken, len(landed)]))


@pytest.mark.skipif(sys.platform == "win32", reason="signal.pthread_kill is POSIX only")
def test_ctrl_c_while_the_main_thread_waits_drops_the_items_not_started():
    outcome = _in_a_child_process(_interrupt_while_the_main_thread_waits)
    assert outcome == ["KeyboardInterrupt", 2, 2, 1]


def test_an_interrupt_during_submission_drops_the_items_not_started():
    interrupt = KeyboardInterrupt()
    batch = _Batch(_Items(40, stop_at=20, stop=interrupt))
    assert batch.run(2) is interrupt
    assert batch.started <= 2


def test_an_interrupt_in_a_worker_while_the_list_is_being_queued_starts_no_more():
    interrupt, second, started = KeyboardInterrupt(), threading.Event(), []

    class Items(_Items):
        def __iter__(self) -> Iterator[int]:
            yield from super().__iter__()
            deadline = time.monotonic() + LIMIT
            while batch.taken < len(self) and time.monotonic() < deadline:
                time.sleep(0.001)

    def work(item: int) -> None:
        started.append(item)
        if item == 0:
            second.wait(LIMIT)
            raise interrupt
        second.set()
        if item == 1:
            batch.left.wait(LIMIT)

    batch = _Batch(Items(10))
    assert batch.run(2, work) is interrupt
    assert sorted(started) == [0, 1]


def test_the_interrupt_raised_is_the_items_own_and_not_that_of_an_item_refused(monkeypatch):
    interrupt, go, others = KeyboardInterrupt(), threading.Event(), threading.Semaphore(0)

    class Outcomes(SimpleQueue):
        def put(self, outcome: BaseException | None) -> None:
            if outcome is interrupt:  # let the other worker finish its item and take the next
                go.set()
                others.acquire(timeout=LIMIT)
                others.acquire(timeout=LIMIT)
            super().put(outcome)
            others.release()

    def work(item: int) -> None:
        if item == 0:
            raise interrupt
        go.wait(LIMIT)

    monkeypatch.setattr(parallel, "SimpleQueue", Outcomes)
    assert _Batch(_Items(10)).run(2, work) is interrupt


@pytest.mark.parametrize("raise_at", [1, 3])
def test_at_one_worker_an_interrupt_leaves_at_once(raise_at):
    interrupt, started = KeyboardInterrupt(), []

    def work(item: int) -> None:
        started.append(item)
        if len(started) == raise_at:
            raise interrupt

    with pytest.raises(KeyboardInterrupt) as caught:
        run_parallel(list(range(10)), work, workers=1, reporter=NullReporter())
    assert caught.value is interrupt
    assert len(started) == raise_at


@pytest.mark.parametrize("workers", [1, 4])
def test_an_interrupted_batch_logs_no_summary(caplog, workers):
    def work(_item: int) -> None:
        raise KeyboardInterrupt

    with caplog.at_level(logging.DEBUG), pytest.raises(KeyboardInterrupt):
        run_parallel(list(range(8)), work, workers, reporter=NullReporter(), failures=[])
    assert caplog.records == []


def test_resilient_does_not_absorb_an_interrupt_and_the_queue_is_dropped():
    interrupt, failures = KeyboardInterrupt(), []
    batch = _Batch(_Items(70), {3: interrupt})
    assert batch.run(4, resilient(failures)(batch.work), failures=failures) is interrupt
    assert 3 <= batch.started <= 7
    assert failures == []


class _OtherExit(BaseException):
    pass


@pytest.mark.parametrize("kind", [SystemExit, GeneratorExit, asyncio.CancelledError, _OtherExit])
def test_any_other_exit_in_a_worker_lets_every_item_run_and_the_first_is_raised(kind):
    first = kind()
    batch = _Batch(_Items(40), {3: first, 40: SystemExit(2)}, wait_from=4)
    batch.let_go_when_the_main_thread_waits()
    assert batch.run(4) is first
    assert batch.started == 40


def _interrupted_while_the_list_fails(kind: type[BaseException], first: str):
    """Item 0 of six exits; item 1 interrupts and the list raises, in either order."""
    interrupt, broken, second, started = KeyboardInterrupt(), kind(), threading.Event(), []

    def the_queue_is_empty() -> None:
        deadline = time.monotonic() + LIMIT
        while batch.taken < 6 and time.monotonic() < deadline:
            time.sleep(0.001)
        assert batch.taken == 6

    class Items(_Items):
        def __iter__(self) -> Iterator[int]:
            yield from super().__iter__()
            if first == "the interrupt":
                the_queue_is_empty()
            raise broken

    def work(item: int) -> None:
        started.append(item)
        if item == 0:
            raise _OtherExit
        if item == 1:
            assert second.wait(LIMIT)
            assert first == "the interrupt" or batch.left.wait(LIMIT)
            raise interrupt
        second.set()
        the_queue_is_empty()

    batch = _Batch(Items(6))
    return batch.run(2, work), interrupt, broken, sorted(started)


@pytest.mark.parametrize("first", ["the interrupt", "the list"])
@pytest.mark.parametrize(
    "kind", [ValueError, SystemExit, GeneratorExit, asyncio.CancelledError, _OtherExit]
)
def test_an_items_interrupt_is_raised_in_place_of_what_its_list_raised(kind, first):
    raised, interrupt, broken, started = _interrupted_while_the_list_fails(kind, first)
    assert raised is interrupt
    assert raised.__context__ is broken
    assert started == [0, 1, 2]


def test_an_items_interrupt_is_raised_when_a_thread_cannot_be_started(monkeypatch):
    interrupt, started, start = KeyboardInterrupt(), [], threading.Thread.start

    def no_second_thread(thread: threading.Thread) -> None:
        if started:
            raise RuntimeError("can't start new thread")
        started.append(thread)
        start(thread)

    def work(_item: int) -> None:
        assert batch.left.wait(LIMIT)
        raise interrupt

    batch = _Batch(_Items(3))
    monkeypatch.setattr(threading.Thread, "start", no_second_thread)
    assert batch.run(2, work) is interrupt


@pytest.mark.parametrize("where", ["in the wait", "while the pool closes"])
def test_an_exit_that_reaches_the_caller_itself_is_raised_and_not_the_items_interrupt(
    where, monkeypatch
):
    """As from a signal handler, which can raise wherever the caller is."""
    leave, broken = SystemExit(3), ValueError("no more items")

    class Outcomes(SimpleQueue):
        def get(self, *args, **kwargs):
            raise leave

    class Batch(_Batch):
        def run(self, workers, fn=None, **kwargs):
            close = _Pool.shutdown

            def shutdown(pool, wait=True, **how) -> None:
                close(pool, wait, **how)
                raise leave

            if where == "while the pool closes":
                monkeypatch.setattr(_Pool, "shutdown", shutdown)
            return super().run(workers, fn, **kwargs)

    def work(_item: int) -> None:
        assert batch.left.wait(LIMIT)
        raise KeyboardInterrupt

    if where == "in the wait":
        monkeypatch.setattr(parallel, "SimpleQueue", Outcomes)
        batch = Batch(_Items(4))
    else:
        batch = Batch(_Items(4, stop_at=3, stop=broken))
    assert batch.run(2, work) is leave


def test_an_error_while_the_items_are_iterated_still_lets_the_submitted_ones_run():
    broken = ValueError("no more items")
    batch = _Batch(_Items(40, stop_at=20, stop=broken))
    assert batch.run(2) is broken
    assert batch.started == 20

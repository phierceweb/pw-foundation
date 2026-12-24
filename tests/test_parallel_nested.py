"""Ctrl-C when an item runs a batch of its own: every batch inside the interrupted one stops too.

The last test runs random trees of batches against a model of what may start. A call waits until its
batch, or one around it, is being closed, so the calls under way at the interrupt are known.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import signal
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import dataclass

import pytest
from test_parallel_interrupt import LIMIT, MAIN, _Batch, _in_a_child_process, _Items

import pw_foundation.parallel as parallel
from pw_foundation.output import NullReporter
from pw_foundation.parallel import run_parallel


def _outcome(items: list, fn: Callable, workers: int, **kwargs) -> str:
    """What the batch raised, by name."""
    try:
        run_parallel(items, fn, workers, reporter=NullReporter(), **kwargs)
    except BaseException as raised:
        return type(raised).__name__
    return "nothing"


@pytest.mark.parametrize(("workers", "size"), [(1, 30), (4, 30), (1, 1), (4, 4)])
def test_an_interrupt_stops_the_batches_its_running_items_started(caplog, workers, size):
    outer, interrupt = _Batch(_Items(4)), KeyboardInterrupt()
    under_way = threading.Semaphore(0)
    calls, raised, failures = [], [], []

    def call(item: int) -> None:
        calls.append(item)
        under_way.release()
        outer.left.wait(LIMIT)

    def work(item: int) -> None:
        if item < 3:
            raised.append(_outcome(list(range(size)), call, workers, failures=failures))
        else:
            assert all(under_way.acquire(timeout=LIMIT) for _ in range(3 * workers))
            raise interrupt

    with caplog.at_level(logging.DEBUG):
        assert outer.run(4, work) is interrupt
    assert len(calls) == 3 * workers
    assert raised == ["KeyboardInterrupt"] * 3
    assert (failures, caplog.records) == ([], [])


def _raised_inside_a_stopped_batch(items: list, leaves_with: BaseException | None):
    """What a one-worker batch raises when the batch around it is stopped during its first item."""
    outer, interrupt = _Batch(_Items(2)), KeyboardInterrupt()
    under_way, raised = threading.Event(), []

    def call(_item: int) -> None:
        under_way.set()
        outer.left.wait(LIMIT)
        if leaves_with is not None:
            raise leaves_with

    def work(item: int) -> None:
        if item == 1:
            under_way.wait(LIMIT)
            raise interrupt
        try:
            run_parallel(items, call, workers=1, reporter=NullReporter())
        except BaseException as exc:
            raised.append(exc)

    assert outer.run(2, work) is interrupt
    return raised[0]


@pytest.mark.parametrize("kind", [SystemExit, GeneratorExit, asyncio.CancelledError])
def test_at_one_worker_an_exit_after_the_stop_gives_way_to_the_interrupt(kind):
    assert type(_raised_inside_a_stopped_batch([0, 1], kind())) is KeyboardInterrupt


def test_at_one_worker_the_items_own_interrupt_and_an_error_of_the_list_stay_as_they_are():
    mine, broken = KeyboardInterrupt(), ValueError("no more items")
    assert _raised_inside_a_stopped_batch([0, 1], mine) is mine
    assert _raised_inside_a_stopped_batch(_Items(3, stop_at=1, stop=broken), None) is broken


@pytest.mark.parametrize("workers", [1, 2])
def test_an_items_interrupt_stops_the_outer_batch_when_the_inner_list_raises_too(workers):
    interrupt, interrupted, started = KeyboardInterrupt(), threading.Event(), []

    class Items(_Items):
        def __iter__(self):
            yield from super().__iter__()
            assert interrupted.wait(LIMIT)
            raise ValueError("no more items")

    def call(_item: int) -> None:
        interrupted.set()
        raise interrupt

    def work(item: int) -> None:
        started.append(item)
        if item == 0:
            run_parallel(Items(2), call, workers=2, reporter=NullReporter())
        assert interrupted.wait(LIMIT)
        time.sleep(0.01)

    with pytest.raises(KeyboardInterrupt) as raised:
        run_parallel(range(100), work, workers=workers, reporter=NullReporter())
    assert raised.value is interrupt
    assert len(started) < 100


@pytest.mark.parametrize("queued", [0, 3])
@pytest.mark.parametrize("kind", [ValueError, SystemExit])
def test_inside_a_stopped_batch_what_the_list_raised_comes_out_at_more_workers_too(kind, queued):
    outer, interrupt, broken = _Batch(_Items(2)), KeyboardInterrupt(), kind("no more items")
    under_way, calls, raised = threading.Semaphore(0), [], []

    class Items(_Items):
        def __iter__(self):
            yield from super().__iter__()
            assert outer.left.wait(LIMIT)
            raise broken

    def call(item: int) -> None:
        calls.append(item)
        under_way.release()
        assert outer.left.wait(LIMIT)

    def work(item: int) -> None:
        if item == 1:
            assert all(under_way.acquire(timeout=LIMIT) for _ in range(2))
            raise interrupt
        try:
            run_parallel(Items(2 + queued), call, workers=2, reporter=NullReporter())
        except BaseException as exc:
            raised.append(exc)

    assert outer.run(2, work) is interrupt
    assert raised[0] is broken
    assert len(calls) == 2


@pytest.mark.parametrize("workers", [1, 2])
@pytest.mark.parametrize("kind", [KeyboardInterrupt, SystemExit])
def test_an_item_that_catches_what_its_batch_raised_goes_on_and_so_do_the_others(kind, workers):
    calls, raised = [], []

    def leave(_item: int) -> None:
        raise kind

    def work(item: int) -> None:
        if item == 0:
            raised.append(_outcome([0], leave, workers))
        run_parallel(list(range(5)), calls.append, workers, reporter=NullReporter())

    assert _outcome(list(range(6)), work, 3) == "nothing"
    assert raised == [kind.__name__]
    assert len(calls) == 30


@dataclass
class _Tree:
    """A batch. An item is a "call" that waits, an "error" or an "exit", raised at once, or a batch,
    which its item starts first thing or after a call."""

    workers: int
    items: list[str | _Tree]
    after_a_call: bool = False

    def at(self, address: tuple) -> str | _Tree:
        item: str | _Tree = self
        for index in address:
            item = item.items[index]
        return item


def _random_tree(rng: random.Random, depth: int = 1) -> _Tree:
    workers = rng.choice([1, 2, 2, 3, 4])
    kinds = ["call"] * 6 + ["error", "exit"] + ["batch"] * 6 * (depth < 3)
    if workers == 1:
        kinds.remove("exit")  # it would end the batch before the interrupt
    items = rng.choices(kinds, k=rng.randint(1, 5))
    if set(items) <= {"error", "exit"}:
        items.append("call")
    batches = [_random_tree(rng, depth + 1) if item == "batch" else item for item in items]
    return _Tree(workers, batches, after_a_call=rng.random() < 0.25)


def _under_way(tree: _Tree, at: tuple = (), gone: frozenset = frozenset()) -> set[tuple]:
    """The items that have made a call by the time every worker is in one. Those in ``gone`` raised
    the interrupt, so a pool may have given their place to the next."""
    calls, free = set(), tree.workers
    for index, item in enumerate(tree.items):
        here = (*at, index)
        if isinstance(item, _Tree) and not item.after_a_call:
            calls |= _under_way(item, here, gone)
        else:
            calls.add(here)
        if item not in ("error", "exit") and (here not in gone or tree.workers == 1):
            free -= 1
        if free == 0:
            break
    return calls


_address: ContextVar[tuple] = ContextVar("address")


class _Pool(ThreadPoolExecutor):
    run: _Run

    def __init__(self, max_workers: int):
        super().__init__(max_workers)
        self.at = _address.get()

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        super().shutdown(wait=False, cancel_futures=cancel_futures)
        self.run.note(self.run.closing, self.at)
        self.run.wait_for_the_batches_inside(self.at)  # none may need what the caller does next
        super().shutdown(wait=wait)


class _Run:
    """A tree, run and interrupted: by the call at ``origin``, or by a signal if there is none."""

    def __init__(self, tree: _Tree, origin: tuple | None):
        self.tree, self.origin = tree, origin
        self.changed = threading.Condition()
        self.started: list[tuple] = []
        self.finished: list[tuple] = []
        self.begun: list[tuple] = []
        self.ended: list[tuple] = []
        self.closing: list[tuple] = []
        self.interrupts: list[object] = []
        self.raised: dict[tuple, str] = {}
        self.broken_off: set[tuple] = set()

    def note(self, where: list, what: object) -> None:
        with self.changed:
            where.append(what)
            self.changed.notify_all()

    def wait(self, ready: Callable[[], bool]) -> None:
        with self.changed:
            assert self.changed.wait_for(ready, LIMIT)

    def wait_for_the_batches_inside(self, at: tuple) -> None:
        self.wait(lambda: {b for b in self.begun if b[: len(at)] == at} - {at} <= set(self.ended))

    def batch(self, at: tuple) -> None:
        items = _Items(len(self.tree.at(at).items))
        _address.set(at)
        if threading.get_ident() == MAIN:
            self.main_thread_in, self.main_thread_items = at, items
        self.raised[at] = "nothing"
        self.note(self.begun, at)
        try:
            run_parallel(
                items,
                lambda i: self.item((*at, i)),
                self.tree.at(at).workers,
                reporter=NullReporter(),
            )
        except BaseException as raised:
            self.raised[at] = type(raised).__name__
            raise
        finally:
            self.note(self.ended, at)

    def item(self, at: tuple) -> None:
        item = self.tree.at(at)
        if not isinstance(item, _Tree) or item.after_a_call:
            self.call(at, item)
        if isinstance(item, _Tree):
            self.batch(at)

    def call(self, at: tuple, item: str | _Tree) -> None:
        self.note(self.started, at)
        if item in ("error", "exit"):
            raise ValueError if item == "error" else SystemExit
        if at == self.origin:
            self.broken_off = {at}
            self.wait(lambda: bool(self.interrupts))
            raise KeyboardInterrupt
        if self.origin is None and threading.get_ident() == MAIN:
            self.broken_off = {at}
            self.main_thread_items.submitted.set()
            time.sleep(LIMIT)  # not a wait on a lock, which the signal could leave held
        self.wait(lambda: any(at[: len(batch)] == batch for batch in self.closing))
        self.note(self.finished, at)

    def interrupt(self) -> None:
        under_way = _under_way(self.tree)
        self.wait(lambda: under_way <= set(self.started))
        if self.origin is not None:
            self.note(self.interrupts, self.origin)
        while not self.interrupts:
            self.main_thread_items.submitted.wait(LIMIT)
            signal.pthread_kill(MAIN, signal.SIGINT)
            # One that lands just before the thread blocks goes unseen until the next.
            time.sleep(0.02)

    def on_signal(self, signum: int, _frame: object) -> None:
        if not self.interrupts:
            self.interrupts.append(signum)
            raise KeyboardInterrupt

    def check(self) -> None:
        parallel.ThreadPoolExecutor = type("_ThisPool", (_Pool,), {"run": self})
        signal.signal(signal.SIGINT, self.on_signal)
        threads = set(threading.enumerate())
        helper = threading.Thread(target=self.interrupt)
        helper.start()
        try:
            self.batch(())
        except BaseException:
            pass
        helper.join()
        started, origin = set(self.started), self.origin or ()
        gone = frozenset(origin[:depth] for depth in range(1, len(origin) + 1))
        waited = {at for at in started if self.tree.at(at) not in ("error", "exit")}
        case = f"{self.tree}, origin {origin}: started {self.started}, raised {self.raised}"
        assert set(self.raised.values()) == {"KeyboardInterrupt"}, case
        assert _under_way(self.tree) <= started <= _under_way(self.tree, gone=gone), case
        assert waited - set(self.finished) == self.broken_off, case
        assert len(self.started) == len(started), case
        assert set(threading.enumerate()) == threads, case

    def kinds(self) -> set[str]:
        under_way = _under_way(self.tree)
        inner = {at: self.tree.at(at) for at in self.raised if at}
        last_items = {(*at, len(batch.items) - 1) for at, batch in inner.items()}
        return (
            {"a signal" if self.origin is None else "a call"}
            | {f"depth {len(self.main_thread_in) + 1 if self.origin is None else len(self.origin)}"}
            | {"one worker" if batch.workers == 1 else "more workers" for batch in inner.values()}
            | {
                "none left to start"
                for at in last_items
                for call in under_way
                if call[: len(at)] == at
            }
            | {
                "started later"
                for at, batch in inner.items()
                if batch.after_a_call and at in under_way
            }
            | {item for item in map(self.tree.at, under_way) if item in ("error", "exit")}
        )


def _interrupt_random_trees(count: int = 300, seed: int = 1) -> None:
    rng, kinds, calls = random.Random(seed), Counter(), []
    for _ in range(count):
        tree = _random_tree(rng)
        origins = [at for at in _under_way(tree) if tree.at(at) not in ("error", "exit")]
        run = _Run(tree, rng.choice([None, rng.choice(sorted(origins))]))
        run.check()
        kinds.update(run.kinds())
    run_parallel([1, 2, 3], lambda _: run_parallel([1, 2], calls.append, 2), 2)
    print(json.dumps([sorted(kind for kind, n in kinds.items() if n >= 10), len(calls)]))


@pytest.mark.skipif(sys.platform == "win32", reason="signal.pthread_kill is POSIX only")
def test_an_interrupt_anywhere_in_a_tree_of_batches_stops_every_one_that_is_running():
    kinds, calls_afterwards = _in_a_child_process(_interrupt_random_trees)
    assert kinds == sorted(
        ["a signal", "a call", "depth 1", "depth 2", "depth 3", "one worker", "more workers"]
        + ["none left to start", "started later", "error", "exit"]
    )
    assert calls_afterwards == 6

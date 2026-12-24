"""Run a function over a batch of items in parallel, with progress and collected failures."""

from __future__ import annotations

import functools
import sys
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import ContextVar, copy_context
from queue import SimpleQueue
from typing import TYPE_CHECKING, Any, Callable

from pw_foundation.exceptions import AppError, FlowException, unwrap_flow_exception
from pw_foundation.log import log_exception

_log = None


def _logger():
    global _log
    if _log is None:
        from pw_foundation.log import get_logger  # structlog loads on first use, not at import

        _log = get_logger(__name__)
    return _log


if TYPE_CHECKING:
    from pw_foundation.output import Reporter


# One list for each pooled batch the running code is inside, empty until that batch is stopped.
# Not an Event: an interrupt inside its `set()` can leave its lock held.
_stops: ContextVar[tuple[list[bool], ...]] = ContextVar("pw_foundation_stops", default=())


def _leave_if_stopped() -> None:
    if any(_stops.get()):
        raise KeyboardInterrupt


def run_parallel(
    items: list,
    fn: Callable,
    workers: int = 1,
    label: str = "Processed",
    progress_callback: Callable[[int, int], Any] | None = None,
    reporter: Reporter | None = None,
    failures: list[tuple[str, str]] | None = None,
) -> None:
    """Run fn over items with optional parallelism and progress tracking.

    Errors from ``fn`` do not stop the batch; they are held until it ends.
    One re-raises unchanged, several raise an ``ExceptionGroup`` over all of
    them. A ``KeyboardInterrupt`` stops the batch, and any batch its running
    items start: items not yet started are dropped, and it is raised after a
    wait for those running in other threads.

    Args:
        items: List of work items to process.
        fn: Callable that takes one item and processes it.
        workers: Number of parallel workers (1 = sequential).
        label: Progress label (e.g. "Processed", "Analyzed").
        progress_callback: Optional (done, total) callback for job tracking.
        reporter: Optional Reporter for progress output. When provided,
            replaces the default ``print()`` progress line.
        failures: Optional list of ``(label, reason)`` tuples, the one passed
            to :func:`resilient`. Turns on the summary log:
            ``batch_complete_all_succeeded`` at INFO, or
            ``batch_complete_with_failures`` at WARNING, whose ``failed``
            also counts the exceptions held from ``fn``.
    """
    total = len(items)
    if total == 0:
        return

    progress_lock = threading.Lock()
    done_count = [0]

    def tracked_fn(item: Any) -> Any:
        result = fn(item)
        with progress_lock:
            done_count[0] += 1
            item_label = _item_label(item)
            if reporter is not None:
                reporter.step(
                    "{label} {done}/{total}: {item}",
                    label=label,
                    done=done_count[0],
                    total=total,
                    item=item_label,
                )
            else:
                print(
                    f"  {label} {done_count[0]}/{total}: {item_label}",
                    file=sys.stderr,
                )
            if progress_callback:
                progress_callback(done_count[0], total)
        return result

    errors: list[Exception] = []
    error_lock = threading.Lock()

    def collecting_fn(item: Any) -> None:
        _leave_if_stopped()
        try:
            tracked_fn(item)
        except Exception as exc:
            with error_lock:
                errors.append(exc)

    escaped: BaseException | None = None
    if workers <= 1:
        for item in items:
            try:
                collecting_fn(item)
            except KeyboardInterrupt:
                raise
            except BaseException:
                _leave_if_stopped()
                raise
    else:
        finished: SimpleQueue[BaseException | None] = SimpleQueue()
        stop: list[bool] = []
        futures: list[Future[None]] = []
        unread: int | None = None  # id() of what reading the items, or starting a thread, raised

        def pooled_fn(item: Any) -> None:
            try:
                _stops.set((*_stops.get(), stop))
                collecting_fn(item)
            except BaseException as exc:
                # Put before `stop` is marked: the item's own interrupt comes first.
                finished.put(exc)
                if isinstance(exc, KeyboardInterrupt):
                    stop.append(True)
            else:
                finished.put(None)

        try:
            with ThreadPoolExecutor(max_workers=workers) as executor:
                # A copy of the caller's context per item: two workers inside one Context at the
                # same time raise "already entered".
                try:
                    futures = [
                        executor.submit(copy_context().run, pooled_fn, item) for item in items
                    ]
                    for _ in futures:
                        # Not as_completed: an interrupt inside it can leave a lock held, a deadlock.
                        exc = finished.get()
                        if isinstance(exc, KeyboardInterrupt):
                            raise exc
                        # Not an `if`: on 3.12 to 3.14 the loop would jump back outside the `try`.
                        escaped = exc if escaped is None else escaped
                except KeyboardInterrupt:
                    stop.append(True)
                    # Without this each queued item would still be taken, only to be refused.
                    executor.shutdown(wait=False, cancel_futures=True)
                    raise
                except BaseException as error:
                    unread = None if futures else id(error)
                    raise
        except BaseException as left:
            # Asked once the pool is closed: a running item can interrupt after the list raised.
            # Inside a stopped batch an interrupt in `finished` can be a refusal's.
            if id(left) == unread and stop and not any(_stops.get()):
                while not isinstance(own := finished.get_nowait(), KeyboardInterrupt):
                    pass
                raise own
            raise
    _leave_if_stopped()
    if escaped is not None:
        raise escaped

    # Two events, so that a log filter can alert on the warning alone.
    if failures is not None:
        failed = len(failures) + len(errors)
        succeeded = total - failed
        if failed == 0:
            _logger().info(
                "batch_complete_all_succeeded",
                label=label,
                total=total,
                succeeded=succeeded,
            )
        else:
            _logger().warning(
                "batch_complete_with_failures",
                label=label,
                total=total,
                succeeded=succeeded,
                failed=failed,
                failure_rate=round(100.0 * failed / total, 2),
            )

    if errors:
        if len(errors) == 1:
            raise errors[0]
        raise ExceptionGroup(f"{label}: {len(errors)} of {total} items failed", errors)


def _item_label(item: Any) -> str:
    """Extract a short label from a work item for progress display."""
    if isinstance(item, tuple) and len(item) >= 2:
        label = str(item[1]) if isinstance(item[0], int) else str(item[0])
        return label[:60]
    return str(item)[:60]


# ─── Resilient worker wrapper ────────────────────────────────────────────────


def resilient(
    failures: list[tuple[str, str]],
    *,
    label_fn: Callable[[Any], str] | None = None,
    reporter: Reporter | None = None,
    log_label: str = "worker failed",
    catch: type[BaseException] | tuple[type[BaseException], ...] = Exception,
) -> Callable[[Callable], Callable]:
    """Wrap a per-item worker for batch resilience inside ``run_parallel``.

    When the wrapped function raises an exception that ``catch`` matches,
    the wrapper logs it, appends ``(label, reason)`` to ``failures``, reports
    it if a reporter is given, and returns the label. Nothing is re-raised.

    ``reason`` is ``str(exc)`` for ``AppError``/``FlowException`` (whose
    messages are intentional) and ``f"{type(exc).__name__}: {exc}"`` for
    everything else.

    Args:
        failures: The caller's list.
        label_fn: Extracts a string label from one item. Defaults to
            ``str(item)``.
        reporter: Optional ``pw_foundation.output.Reporter`` for user-facing
            "✗ {item}: {reason}" lines.
        log_label: Prefix for ``log_exception``'s message.
        catch: Exception types to absorb; narrow it to let others propagate.
            A validation error wrapping a validator's ``InvalidInputError``
            is matched, logged and recorded as that ``InvalidInputError``.

    Example::

        from pw_foundation.parallel import resilient, run_parallel

        failures: list[tuple[str, str]] = []

        @resilient(failures, label_fn=lambda i: i[0], reporter=reporter,
                   log_label="processor failed")
        def process_one(item):
            stem, payload = item
            write_output(stem, transform(payload))  # raise on error: it is recorded
            return stem

        run_parallel(items, process_one, workers=4, label="Processed")
        written = len(items) - len(failures)
    """
    lock = threading.Lock()
    resolved_label_fn = label_fn or str

    def decorator(fn: Callable) -> Callable:
        @functools.wraps(fn)
        def wrapper(item: Any) -> Any:
            label = resolved_label_fn(item)
            try:
                return fn(item)
            except BaseException as raised:
                exc = unwrap_flow_exception(raised) or raised
                if not isinstance(exc, catch):
                    raise
                if isinstance(exc, (AppError, FlowException)):
                    reason = str(exc)
                else:
                    reason = f"{type(exc).__name__}: {exc}"
                log_exception(
                    exc,
                    message_prepend=log_label,
                    additional_context={"item": label},
                )
                if reporter is not None:
                    reporter.error(
                        "  ✗ {item}: {reason}",
                        item=label,
                        reason=reason,
                    )
                with lock:
                    failures.append((label, reason))
                return label

        return wrapper

    return decorator


__all__ = ["run_parallel", "resilient"]

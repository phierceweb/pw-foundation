"""What pw-foundation and pw-core log reaches the handlers ``setup_logging`` installs, whichever
logger those handlers are put on."""

from __future__ import annotations

import itertools
import json
import logging
import random
from collections import Counter
from functools import partial
from pathlib import Path
from typing import NamedTuple

import pytest

import pw_foundation.log as log_mod
from pw_foundation.log import get_logger, setup_logging
from pw_foundation.utils.env import resolve_int

pytestmark = pytest.mark.usefixtures("reset_logging")

PACKAGES = ("pw_foundation", "pw_core")
BAD = "PWF_TEST_NUMBER"


@pytest.fixture(autouse=True)
def _a_malformed_number(monkeypatch):
    monkeypatch.setenv(BAD, "abc")


def _bare_root() -> logging.Logger:
    """The root logger without pytest's handlers, which would stop a first setup."""
    root = logging.getLogger()
    root.handlers.clear()
    return root


def _own_event() -> None:
    resolve_int(None, BAD, default=1)


def _core_event() -> None:
    get_logger("pw_core.mod").warning("core_event")  # pw-core need not be installed


def _core_info() -> None:
    get_logger("pw_core.mod").info("core_info")


def _package_events() -> tuple[str, ...]:
    _own_event()
    _core_event()
    return "env_var_malformed", "core_event"


class _Seen(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.events: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.events.append(record.msg["event"])


def _lines_with(event: str, text: str) -> list[str]:
    return [line for line in text.splitlines() if event in line]


def test_a_named_setup_prints_and_files_the_package_events(capsys, tmp_path):
    _bare_root()
    log_file = tmp_path / "app.jsonl"
    setup_logging(app_logger_name="x", log_file=str(log_file))
    events = _package_events()
    get_logger("x.mod").warning("app_event")

    printed = capsys.readouterr().err
    for event in (*events, "app_event"):
        (line,) = _lines_with(event, printed)
        assert "warning" in line
        assert "{'" not in line  # the raw event dict
    rows = [json.loads(line) for line in log_file.read_text().splitlines()]
    assert [(r["event"], r["logger"]) for r in rows] == [
        ("env_var_malformed", "pw_foundation.utils.env"),
        ("core_event", "pw_core.mod"),
        ("app_event", "x.mod"),
    ]


def test_the_console_level_applies_to_the_package_events(capsys, tmp_path):
    _bare_root()
    log_file = tmp_path / "app.jsonl"
    setup_logging(app_logger_name="x", level="ERROR", log_file=str(log_file))
    events = _package_events()
    assert capsys.readouterr().err == ""
    for event in events:
        assert len(_lines_with(event, log_file.read_text())) == 1


@pytest.mark.parametrize("name", [None, "", "root"])
def test_a_root_setup_puts_nothing_on_the_package_loggers(capsys, tmp_path, name):
    _bare_root()
    log_file = tmp_path / "app.jsonl"
    setup_logging(app_logger_name=name, log_file=str(log_file))
    events = _package_events()
    assert [logging.getLogger(package).handlers for package in PACKAGES] == [[], []]
    printed = capsys.readouterr().err
    for event in events:
        assert len(_lines_with(event, printed)) == 1
        assert len(_lines_with(event, log_file.read_text())) == 1


def test_a_handler_on_root_gets_a_package_event_once_and_so_do_the_installed_ones(capsys, tmp_path):
    root, host = _bare_root(), _Seen()
    root.addHandler(host)
    log_file = tmp_path / "app.jsonl"
    setup_logging(app_logger_name="x", log_file=str(log_file))
    events = _package_events()
    assert host.events == list(events)
    printed = capsys.readouterr().err
    for event in events:
        assert len(_lines_with(event, printed)) == 1
        assert len(_lines_with(event, log_file.read_text())) == 1


class Step(NamedTuple):
    """One ``setup_logging`` call, or the setup ``get_logger`` makes when there is none yet."""

    name: str | None = None
    file: str = "none"
    foreign_first: bool = False  # someone else's handler goes on the chosen logger first
    level: str = "INFO"
    implicit: bool = False


NAMES = (None, "", "root", "x", "y", "x.child")
FILES = ("none", "opens", "cannot be opened")
WATCHED = ("root", *PACKAGES, "x", "y", "x.child")


def _sequences() -> list[tuple[Step, ...]]:
    """Every pair of calls, then longer runs that vary the level and mix in the implicit setup."""
    rng = random.Random(130)
    calls = [Step(*parts) for parts in itertools.product(NAMES, FILES, (False, True))]
    varied = [call._replace(level=level) for call in calls for level in ("INFO", "ERROR")]
    steps = [*varied, *[Step(implicit=True)] * 20]
    longer = [tuple(rng.choices(steps, k=rng.randint(3, 6))) for _ in range(600)]
    return [*itertools.product(calls, repeat=2), *longer]


class _Delivery:
    """How often each handler this module ever installed was handed a record, and was closed."""

    def __init__(self) -> None:
        self.handlers: list[logging.Handler] = []
        self.received: Counter[int] = Counter()
        self.closed: Counter[int] = Counter()

    def watch(self, handler: logging.Handler) -> None:
        if handler in self.handlers:
            return
        self.handlers.append(handler)
        close = handler.close

        def counted_close() -> None:
            self.closed[id(handler)] += 1
            close()

        def swallow(record: logging.LogRecord) -> bool:
            self.received[id(handler)] += 1
            return False  # counted, not written

        handler.close = counted_close  # type: ignore[method-assign]
        handler.addFilter(swallow)

    def of(self, emit) -> Counter[int]:
        self.received.clear()
        emit()
        return Counter(self.received)


def _run(sequence: tuple[Step, ...], tmp_path: Path, reached: Counter[str]) -> None:
    log_files = {
        "none": "",
        "opens": str(tmp_path / "app.jsonl"),
        "cannot be opened": str(tmp_path / "taken" / "app.jsonl"),
    }
    packages = [logging.getLogger(package) for package in PACKAGES]
    before = [(logger.level, logger.propagate) for logger in packages]
    foreign: dict[str, list[logging.Handler]] = {name: [] for name in WATCHED}
    delivery = _Delivery()
    installed: list[logging.Handler] = []
    target, console_level = "root", "INFO"

    for i, step in enumerate(sequence):
        changes = not step.implicit or i == 0
        if changes:
            target = "root" if step.name in (None, "", "root") else step.name
            console_level = step.level
        if step.foreign_first:
            handler = _Seen()
            logging.getLogger(target).addHandler(handler)
            foreign[target].append(handler)

        replaced, kinds = installed, [type(h).__name__ for h in installed]
        if changes:
            kinds = [] if foreign[target] and not installed else ["StreamHandler"]
            if kinds and step.file == "opens":
                kinds.append("RotatingFileHandler")
        if step.implicit:
            get_logger("early.mod")
        elif kinds and step.file == "cannot be opened":
            with pytest.raises(OSError):
                setup_logging(
                    app_logger_name=step.name, log_file=log_files[step.file], level=step.level
                )
        else:
            setup_logging(
                app_logger_name=step.name, log_file=log_files[step.file], level=step.level
            )

        installed = list(log_mod._installed_handlers)
        assert [type(h).__name__ for h in installed] == kinds
        assert (installed == replaced) if not changes else not set(installed) & set(replaced)
        for handler in installed:
            delivery.watch(handler)
        for handler in delivery.handlers:
            assert delivery.closed[id(handler)] == (0 if handler in installed else 1)

        holders = {target, *(PACKAGES if target != "root" else ())}
        for watched in WATCHED:
            expected = foreign[watched] + (installed if watched in holders else [])
            assert set(logging.getLogger(watched).handlers) == set(expected), watched
            assert len(logging.getLogger(watched).handlers) == len(expected), watched
        assert [(logger.level, logger.propagate) for logger in packages] == before

        # The console handler is the first; an event passes it unless its level is ERROR.
        open_to_it = installed[1:] if console_level == "ERROR" else installed
        once_each = Counter({id(h): 1 for h in open_to_it})
        app_logger = get_logger("anything.mod" if target == "root" else f"{target}.mod")
        for emit in (_own_event, _core_event, partial(app_logger.warning, "e")):
            assert delivery.of(emit) == once_each
        # Below WARNING the root logger's level decides, and an earlier root setup lowered it.
        shows = logging.getLogger().level <= logging.INFO
        assert delivery.of(_core_info) == (once_each if shows else Counter())
        if target != "root":
            reached[f"named, a package's info {'shows' if shows else 'does not show'}"] += 1


def test_any_sequence_of_setups_leaves_each_handler_where_the_last_call_put_it(
    tmp_path, reset_logging
):
    root = _bare_root()
    (tmp_path / "taken").touch()
    reached: Counter[str] = Counter()
    for sequence in _sequences():
        _run(sequence, tmp_path, reached)
        for i, step in enumerate(sequence):
            reached["implicit, first" if i == 0 else "implicit, later"] += step.implicit
            reached["a named logger"] += step.name in ("x", "y", "x.child")
            reached["the root logger"] += step.name in (None, "", "root") and not step.implicit
            reached["console at ERROR"] += step.level == "ERROR"
            reached[f"file: {step.file}"] += not step.implicit
            reached["a foreign handler first"] += step.foreign_first
        for name in WATCHED:
            logging.getLogger(name).handlers.clear()
            logging.getLogger(name).setLevel(logging.NOTSET)
        root.setLevel(logging.WARNING)
        reset_logging()
    assert len(reached) == 11
    assert min(reached.values()) > 80, reached

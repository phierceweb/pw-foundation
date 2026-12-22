"""Tests for pw_foundation.log — structured logging."""

from __future__ import annotations

import functools
import json
import logging
import re
import warnings

import pytest
import structlog

import pw_foundation.log as log_mod
from pw_foundation.exceptions import (
    AppError,
    ClientError,
    InvalidInputError,
    TaskError,
)
from pw_foundation.log import get_logger, log_exception, log_verbose, setup_logging


@pytest.fixture(autouse=True)
def _reset_logging():
    """Reset setup state and isolate handler changes (root + 'app')."""
    log_mod._setup_done = False
    log_mod._app_logger_name = ""
    log_mod._installed_handlers.clear()
    root = logging.getLogger()
    app = logging.getLogger("app")
    saved = (root.handlers[:], root.level, app.handlers[:])
    root.handlers.clear()
    app.handlers.clear()
    yield
    log_mod._setup_done = False
    log_mod._app_logger_name = ""
    log_mod._installed_handlers.clear()
    root.handlers[:] = saved[0]
    root.setLevel(saved[1])
    app.handlers[:] = saved[2]


def _console_handlers() -> list[logging.Handler]:
    """This module's console handlers on the root logger (excludes file/pytest)."""
    return [
        h
        for h in logging.getLogger().handlers
        if isinstance(h.formatter, structlog.stdlib.ProcessorFormatter)
        and not isinstance(h, logging.FileHandler)
    ]


class TestSetupLogging:
    def test_repeated_calls_do_not_stack_handlers(self):
        # Clear pytest's own root handlers so setup_logging actually installs.
        logging.getLogger().handlers.clear()
        setup_logging()
        setup_logging()
        assert len(_console_handlers()) == 1

    def test_respects_level_arg(self):
        logging.getLogger().handlers.clear()
        setup_logging(level="DEBUG")
        handlers = _console_handlers()
        assert len(handlers) == 1
        assert handlers[0].level == logging.DEBUG

    def test_reads_env_var(self, monkeypatch):
        monkeypatch.setenv("LOG_LEVEL", "WARNING")
        logging.getLogger().handlers.clear()
        setup_logging()
        handlers = _console_handlers()
        assert len(handlers) == 1
        assert handlers[0].level == logging.WARNING

    def test_file_handler_created(self, tmp_path):
        log_file = tmp_path / "test.jsonl"
        setup_logging(log_file=str(log_file))
        # Default attaches to the root logger: console + file handlers.
        assert len(logging.getLogger().handlers) >= 2

    def test_no_file_handler_when_empty(self, monkeypatch):
        monkeypatch.setenv("LOG_FILE", "/tmp/should_not_be_used.jsonl")
        logging.getLogger().handlers.clear()
        setup_logging(log_file="")
        # Non-empty guard: without it a gutted setup_logging passes trivially.
        assert len(_console_handlers()) == 1
        root = logging.getLogger()
        assert not any(isinstance(h, logging.FileHandler) for h in root.handlers)


class TestExplicitReconfigure:
    """Explicit setup_logging() replaces prior config; implicit setup via
    get_logger never overrides an explicit configuration."""

    def test_explicit_call_reconfigures_after_implicit(self):
        # Clear pytest's own root handlers so setup_logging actually installs.
        logging.getLogger().handlers.clear()
        get_logger("boot.module")  # import-time implicit setup
        setup_logging(level="DEBUG")
        handlers = _console_handlers()
        assert len(handlers) == 1
        assert handlers[0].level == logging.DEBUG

    def test_two_explicit_calls_last_wins(self):
        logging.getLogger().handlers.clear()
        setup_logging(level="INFO")
        setup_logging(level="DEBUG")
        handlers = _console_handlers()
        assert len(handlers) == 1
        assert handlers[0].level == logging.DEBUG

    def test_implicit_does_not_reset_explicit_config(self):
        logging.getLogger().handlers.clear()
        setup_logging(level="WARNING")
        before = _console_handlers()
        get_logger("some.module")
        after = _console_handlers()
        assert after == before
        assert after[0].level == logging.WARNING

    def test_reconfigure_with_foreign_handler_present_reinstalls(self):
        # A consumer handler added between explicit calls must not make a
        # reconfigure remove pw-foundation's handlers and then install nothing.
        root = logging.getLogger()
        root.handlers.clear()
        setup_logging(level="INFO")
        foreign = logging.NullHandler()
        root.addHandler(foreign)
        try:
            setup_logging(level="DEBUG")
            handlers = _console_handlers()
            assert len(handlers) == 1
            assert handlers[0].level == logging.DEBUG
            assert foreign in root.handlers
        finally:
            root.removeHandler(foreign)

    def test_first_setup_respects_preexisting_foreign_handlers(self):
        root = logging.getLogger()
        root.handlers.clear()
        foreign = logging.NullHandler()
        root.addHandler(foreign)
        try:
            setup_logging(level="INFO")
            assert _console_handlers() == []
            assert foreign in root.handlers
        finally:
            root.removeHandler(foreign)


class TestLoggerNameAdoption:
    """The fix for after-the-fact adopters: handlers go on the root logger by
    default, so a consumer's logs reach them whatever its package is named, and
    log_exception logs under the same tree (not a dead "app.exceptions")."""

    def test_default_attaches_to_root_not_app(self):
        # Clear any handler pytest's logging plugin parked on root so the
        # idempotence guard in setup_logging doesn't short-circuit.
        logging.getLogger().handlers.clear()
        logging.getLogger("app").handlers.clear()
        log_mod._setup_done = False

        setup_logging()
        assert logging.getLogger().handlers  # root got the handlers
        assert logging.getLogger("app").handlers == []  # not the legacy "app" logger
        assert log_mod._app_logger_name == ""

    def test_arbitrary_package_logger_has_no_own_handler_but_is_reachable(self):
        logging.getLogger().handlers.clear()
        log_mod._setup_done = False
        setup_logging(level="INFO")

        consumer = logging.getLogger("ingester.services.fetch")
        assert consumer.handlers == []  # relies on propagation
        assert consumer.getEffectiveLevel() <= logging.INFO  # reaches root handler

    def test_named_scoping_still_works(self):
        setup_logging(app_logger_name="myapp")
        assert logging.getLogger("myapp").handlers
        assert log_mod._app_logger_name == "myapp"

    def test_log_exception_logs_under_root_tree(self, caplog):
        setup_logging()
        with caplog.at_level(logging.ERROR):
            log_exception(AppError("boom", context={"k": 1}))
        # Logged under "exceptions" (a child of root), not "app.exceptions".
        assert any(r.name == "exceptions" for r in caplog.records)

    def test_log_exception_name_follows_named_config(self, caplog):
        setup_logging(app_logger_name="myapp")
        with caplog.at_level(logging.ERROR):
            log_exception(AppError("x"))
        assert any(r.name == "myapp.exceptions" for r in caplog.records)
        assert log_mod._app_logger_name == "myapp"


class TestGetLogger:
    def test_returns_bound_logger(self):
        logger = get_logger("test.module")
        assert logger is not None

    def test_triggers_setup(self):
        assert log_mod._setup_done is False
        get_logger("test")
        assert log_mod._setup_done is True


class TestIsConfigured:
    def test_false_before_any_setup(self):
        assert log_mod.is_configured() is False

    def test_true_after_an_explicit_setup(self):
        setup_logging()
        assert log_mod.is_configured() is True

    def test_true_after_get_logger_sets_up_implicitly(self):
        get_logger("test.implicit")
        assert log_mod.is_configured() is True

    def test_a_library_can_claim_its_logger_before_the_implicit_setup(self):
        claimed = logging.getLogger("claimed")
        assert claimed.handlers == []
        try:
            if not log_mod.is_configured():
                setup_logging(app_logger_name="claimed")
            get_logger("claimed.module")
            assert len(claimed.handlers) == 1
            assert _console_handlers() == []
        finally:
            claimed.handlers.clear()


class TestLogVerbose:
    def test_info_when_verbose(self, caplog):
        logger = get_logger("test.verbose")
        with caplog.at_level(logging.DEBUG):
            log_verbose(logger, "hello", verbose=True, key="val")
        rec = next(r for r in caplog.records if r.name == "test.verbose")
        assert rec.levelno == logging.INFO
        assert rec.msg["event"] == "hello"
        assert rec.msg["key"] == "val"

    def test_debug_when_not_verbose(self, caplog):
        logger = get_logger("test.verbose")
        with caplog.at_level(logging.DEBUG):
            log_verbose(logger, "hello", verbose=False, key="val")
        rec = next(r for r in caplog.records if r.name == "test.verbose")
        assert rec.levelno == logging.DEBUG
        assert rec.msg["event"] == "hello"


def _record(caplog) -> logging.LogRecord:
    """The single record log_exception emitted. ``.msg`` is the structlog event
    dict, so assert on keys — never on rendered text."""
    records = [r for r in caplog.records if r.name == "exceptions"]
    assert len(records) == 1, records
    return records[0]


class TestLogException:
    def test_flow_exception_default_warning(self, caplog):
        with caplog.at_level(logging.DEBUG):
            log_exception(InvalidInputError("bad input"))
        rec = _record(caplog)
        assert rec.levelno == logging.WARNING
        assert rec.msg["event"] == "APP-InvalidInputError"
        assert rec.msg["message"] == "bad input"
        assert rec.msg["exc_info"] is False  # no traceback for a FlowException

    def test_app_error_default_error(self, caplog):
        with caplog.at_level(logging.DEBUG):
            log_exception(AppError("boom", context={"task_id": 7}))
        rec = _record(caplog)
        assert rec.levelno == logging.ERROR
        assert rec.msg["event"] == "APP-AppError"
        assert rec.msg["task_id"] == 7
        assert isinstance(rec.msg["exc_info"], AppError)

    def test_custom_log_level(self, caplog):
        with caplog.at_level(logging.DEBUG):
            log_exception(InvalidInputError("x"), log_level="error")
        assert _record(caplog).levelno == logging.ERROR

    def test_message_prepend(self, caplog):
        with caplog.at_level(logging.DEBUG):
            log_exception(AppError("failed"), message_prepend="search step")
        assert _record(caplog).msg["message"] == "search step: failed"

    def test_additional_context_merged(self, caplog):
        with caplog.at_level(logging.DEBUG):
            log_exception(AppError("failed", context={"a": 1}), additional_context={"b": 2})
        rec = _record(caplog)
        assert rec.msg["a"] == 1
        assert rec.msg["b"] == 2

    def test_additional_context_wins_over_exc_context(self, caplog):
        with caplog.at_level(logging.DEBUG):
            log_exception(
                AppError("failed", context={"key": "from_exc"}),
                additional_context={"key": "from_additional"},
            )
        assert _record(caplog).msg["key"] == "from_additional"

    def test_cause_chain_context_merged(self, caplog):
        inner = AppError("inner", context={"inner_key": "inner_val"})
        outer = ClientError("outer", context={"outer_key": "outer_val"}, cause=inner)
        with caplog.at_level(logging.DEBUG):
            log_exception(outer)
        rec = _record(caplog)
        assert rec.msg["inner_key"] == "inner_val"
        assert rec.msg["outer_key"] == "outer_val"

    def test_exc_context_wins_over_ancestor(self, caplog):
        ancestor = AppError("a", context={"k": "ancestor"})
        exc = ClientError("b", context={"k": "exc"}, cause=ancestor)
        with caplog.at_level(logging.DEBUG):
            log_exception(exc)
        assert _record(caplog).msg["k"] == "exc"

    def test_cause_chain_priority(self, caplog):
        # ancestor context < exc context < additional_context
        ancestor = AppError("a", context={"k": "ancestor"})
        exc = ClientError("b", context={"k": "exc"}, cause=ancestor)
        with caplog.at_level(logging.DEBUG):
            log_exception(exc, additional_context={"k": "additional"})
        assert _record(caplog).msg["k"] == "additional"

    def test_furthest_ancestor_wins_among_ancestors(self, caplog):
        oldest = AppError("oldest", context={"k": "oldest"})
        middle = AppError("middle", context={"k": "middle"}, cause=oldest)
        exc = ClientError("top", cause=middle)
        with caplog.at_level(logging.DEBUG):
            log_exception(exc)
        assert _record(caplog).msg["k"] == "oldest"

    def test_event_prefix(self, caplog):
        with caplog.at_level(logging.DEBUG):
            log_exception(InvalidInputError("x"), event_prefix="COMP")
        assert _record(caplog).msg["event"] == "COMP-InvalidInputError"

    def test_a_validation_error_wrapping_an_invalid_input_error_logs_it(self, caplog):
        """pydantic wraps a validator's InvalidInputError; it logs as it did before the wrap."""
        from pydantic import BaseModel, field_validator

        class Window(BaseModel):
            start: str

            @field_validator("start")
            @classmethod
            def _start(cls, v: str) -> str:
                raise InvalidInputError("start must be a date")

        try:
            Window(start="x")
        except Exception as exc:  # the InvalidInputError itself, or pydantic's wrapper round it
            raised = exc
        with caplog.at_level(logging.DEBUG):
            log_exception(raised)
        rec = _record(caplog)
        assert rec.levelno == logging.WARNING
        assert (rec.msg["event"], rec.msg["message"]) == (
            "APP-InvalidInputError",
            "start must be a date",
        )

    def test_non_framework_exception(self, caplog):
        with caplog.at_level(logging.DEBUG):
            log_exception(ValueError("plain python error"))
        rec = _record(caplog)
        assert rec.levelno == logging.ERROR
        assert rec.msg["event"] == "APP-ValueError"
        assert rec.msg["exc_info"] is False

    def test_task_error_with_running_log(self, caplog):
        exc = TaskError("failed", context={"task_id": 1}, running_log="step1\nstep2")
        with caplog.at_level(logging.DEBUG):
            log_exception(exc)
        rec = _record(caplog)
        assert rec.msg["event"] == "APP-TaskError"
        assert rec.msg["task_id"] == 1

    def test_reserved_context_keys_renamed_not_colliding(self, caplog):
        exc = AppError("boom", context={"message": "collide", "event": "e", "exc_info": "x"})
        with caplog.at_level(logging.ERROR):
            log_exception(exc)  # must not raise TypeError
        rec = next(r for r in caplog.records if r.name == "exceptions")
        assert rec.msg["ctx_message"] == "collide"
        assert rec.msg["ctx_event"] == "e"
        assert rec.msg["ctx_exc_info"] == "x"
        assert rec.msg["message"] == "boom"

    def test_circular_cause_chain_handled(self, caplog):
        """Circular __cause__ chains don't cause infinite loops."""
        exc_a = AppError("a", context={"from_a": 1})
        exc_b = AppError("b", context={"from_b": 2}, cause=exc_a)
        exc_a.__cause__ = exc_b
        with caplog.at_level(logging.DEBUG):
            log_exception(exc_b)
        rec = _record(caplog)
        assert rec.msg["from_a"] == 1
        assert rec.msg["from_b"] == 2


class TestExcInfoRendering:
    """ConsoleRenderer owns exception rendering; `format_exc_info` must not sit
    in the console processor chain — structlog 25.x emits a UserWarning when it
    does (a consumer hit it and filtered it, noting it belongs in
    pw-foundation). JSON/file output must still carry the traceback."""

    def test_no_format_exc_info_warning_when_logging_exception(self):
        logging.getLogger().handlers.clear()
        log_mod._setup_done = False
        setup_logging()
        try:
            raise AppError("boom")
        except AppError as e:
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                log_exception(e)
        msgs = [str(w.message) for w in caught]
        assert not any("format_exc_info" in m for m in msgs), msgs

    def test_file_output_still_includes_traceback(self, tmp_path):
        log_file = tmp_path / "exc.jsonl"
        logging.getLogger().handlers.clear()
        log_mod._setup_done = False
        setup_logging(log_file=str(log_file))
        try:
            raise AppError("kaboom")
        except AppError as e:
            log_exception(e)
        for h in logging.getLogger().handlers:
            h.flush()
        content = log_file.read_text()
        assert "kaboom" in content
        assert "AppError" in content
        assert "Traceback" in content


# Joined at runtime: a literal would also show up in the traceback's source lines.
_MARKER = "-".join(("held", "in", "a", "local"))


def _connect(credential: str) -> None:
    headers = {"auth": credential}
    raise ConnectionError(f"refused after {len(headers)} try")


def _load(credential: str) -> None:
    try:
        _connect(credential)
    except ConnectionError as exc:
        raise ClientError("load failed") from exc


def _raised() -> ClientError:
    try:
        _load(_MARKER)
    except ClientError as exc:
        return exc
    raise AssertionError("_load did not raise")


def _log_with_exc_info(exc: BaseException) -> None:
    try:
        raise exc
    except ClientError:
        get_logger("plain").error("load_failed", exc_info=True)


def _setup(**kwargs) -> None:
    logging.getLogger().handlers.clear()  # pytest's own, which would stop setup installing ours
    setup_logging(**kwargs)


_LOG_CALLS = pytest.mark.parametrize("log", [log_exception, _log_with_exc_info])


def _console_text(capsys: pytest.CaptureFixture[str]) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", capsys.readouterr().err)


class TestTracebackLocals:
    """Console tracebacks leave out frame locals unless asked; the file log never has them."""

    @pytest.fixture(autouse=True)
    def _wide_console(self, monkeypatch):
        monkeypatch.setenv("COLUMNS", "200")
        monkeypatch.delenv("LOG_TRACEBACK_LOCALS", raising=False)

    @_LOG_CALLS
    def test_default_shows_the_traceback_without_locals(self, capsys, log):
        _setup()
        log(_raised())
        out = _console_text(capsys)
        assert _MARKER not in out
        assert "test_log.py" in out
        for frame in ("in _load", "in _connect"):
            assert frame in out
        assert "_connect(credential)" in out
        assert "ConnectionError: refused after 1 try" in out
        assert "direct cause" in out
        assert "ClientError: load failed" in out

    def test_implicit_setup_leaves_out_locals(self, capsys):
        logging.getLogger().handlers.clear()
        log_exception(_raised())
        out = _console_text(capsys)
        assert "ClientError: load failed" in out
        assert _MARKER not in out

    @_LOG_CALLS
    def test_env_var_shows_locals(self, capsys, monkeypatch, log):
        monkeypatch.setenv("LOG_TRACEBACK_LOCALS", "true")
        _setup()
        log(_raised())
        assert _MARKER in _console_text(capsys)

    @_LOG_CALLS
    def test_argument_shows_locals(self, capsys, log):
        _setup(traceback_locals=True)
        log(_raised())
        assert _MARKER in _console_text(capsys)

    @pytest.mark.parametrize(("arg", "env"), [(True, "0"), (False, "1")])
    def test_argument_wins_over_env_var(self, capsys, monkeypatch, arg, env):
        monkeypatch.setenv("LOG_TRACEBACK_LOCALS", env)
        _setup(traceback_locals=arg)
        log_exception(_raised())
        assert (_MARKER in _console_text(capsys)) is arg

    def test_reconfiguring_without_the_argument_turns_locals_off_again(self, capsys):
        _setup(traceback_locals=True)
        _setup()
        log_exception(_raised())
        assert _MARKER not in _console_text(capsys)

    def test_malformed_env_var_leaves_out_locals_and_warns_in_the_log(
        self, capsys, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("LOG_TRACEBACK_LOCALS", "maybe")
        log_file = tmp_path / "app.jsonl"
        _setup(log_file=str(log_file))
        (warning,) = [json.loads(line) for line in log_file.read_text().splitlines()]
        assert (warning["event"], warning["var"]) == ("env_var_malformed", "LOG_TRACEBACK_LOCALS")
        log_exception(_raised())
        out = _console_text(capsys)
        assert "env_var_malformed" in out
        assert _MARKER not in out

    def test_locals_stay_off_when_the_log_file_cannot_be_opened(self, capsys, tmp_path):
        (tmp_path / "taken").write_text("")
        with pytest.raises(FileExistsError):
            _setup(log_file=str(tmp_path / "taken" / "app.jsonl"), traceback_locals=True)
        log_exception(_raised())
        out = _console_text(capsys)
        assert "ClientError: load failed" in out
        assert _MARKER not in out

    @_LOG_CALLS
    def test_file_output_is_the_same_either_way(self, tmp_path, log):
        records = []
        for show in (False, True):
            log_file = tmp_path / f"{show}.jsonl"
            _setup(log_file=str(log_file), traceback_locals=show)
            log(_raised())
            (record,) = [json.loads(line) for line in log_file.read_text().splitlines()]
            record.pop("timestamp")
            records.append(record)
        assert "in _connect" in records[0]["exception"]
        assert _MARKER not in json.dumps(records)
        assert records[0] == records[1]

    @pytest.mark.parametrize("colors", [True, False])
    def test_traceback_colors_follow_the_renderer(self, capsys, monkeypatch, colors):
        monkeypatch.delenv("NO_COLOR", raising=False)
        renderer = functools.partial(structlog.dev.ConsoleRenderer, colors=colors)
        monkeypatch.setattr(structlog.dev, "ConsoleRenderer", renderer)
        _setup()
        log_exception(_raised())
        traceback = capsys.readouterr().err.partition("Traceback")[2]
        assert ("\x1b[" in traceback) is colors


def test_importing_a_library_module_leaves_a_consumer_root_level_alone():
    """Implicit setup must not lower the root logger a consumer configured (basicConfig)."""
    import subprocess
    import sys

    code = (
        "import logging; logging.basicConfig(level=logging.WARNING); "
        "import pw_foundation.parallel; from pw_foundation.services import Service; Service(); "
        "print(logging.getLogger().level)"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "30"

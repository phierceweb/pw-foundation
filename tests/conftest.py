"""pw-foundation test configuration: no logging variables from the shell, and a logging reset."""

import logging

import pytest


@pytest.fixture(autouse=True)
def _no_logging_variables_from_the_shell(monkeypatch):
    for name in ("LOG_LEVEL", "LOG_FILE", "LOG_TRACEBACK_LOCALS"):
        monkeypatch.setenv(name, "")  # delenv alone records nothing to undo for an unset name
        monkeypatch.delenv(name)


@pytest.fixture
def reset_logging():
    """Start with no setup made and no handler anywhere; put handlers and levels back afterwards."""
    import pw_foundation.log as log_mod

    def loggers() -> list[logging.Logger]:
        known = logging.root.manager.loggerDict.values()
        return [logging.getLogger(), *(x for x in known if isinstance(x, logging.Logger))]

    def forget_setup() -> None:
        for handler in log_mod._installed_handlers:
            handler.close()
        log_mod._installed_handlers.clear()
        log_mod._app_logger_name = ""
        log_mod._setup_done = False

    saved = {logger: (logger.handlers[:], logger.level) for logger in loggers()}
    for logger in saved:
        logger.handlers.clear()
    forget_setup()
    yield forget_setup
    forget_setup()
    for logger in loggers():
        handlers, level = saved.get(logger, ([], logging.NOTSET))
        logger.handlers[:] = handlers
        logger.setLevel(level)

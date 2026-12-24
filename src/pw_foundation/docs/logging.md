# Logging

Structured logging via [structlog](https://www.structlog.org/). Console output is colored for development; file output is JSON-lines for production log ingestion.

## Setup

Call once at startup, or let it auto-configure on first `get_logger()` call:

```python
from pw_foundation.log import setup_logging

setup_logging(level="INFO", log_file="logs/app.jsonl")
```

Or configure via environment variables (no code needed):

```bash
LOG_LEVEL=DEBUG
LOG_FILE=logs/app.jsonl
# LOG_TRACEBACK_LOCALS=1    # prints secrets too; see "Local variables in tracebacks"
```

Every explicit `setup_logging()` call reconfigures — it replaces the handlers installed by a previous call, so `main()` can change the level even after a module triggered logging at import time. The implicit setup inside `get_logger()` runs only when nothing is configured yet; it never overrides an explicit configuration.

### Which loggers are covered

By default the handlers attach to the **root logger**, so every logger
propagates to them no matter what your top-level package is named. A project
that adopts pw-foundation after the fact (its package is `myproject`, not `app`)
needs no special wiring — `get_logger(__name__)` output reaches the handlers,
and `log_exception()` logs under the same tree.

To scope the handlers to one named logger instead (e.g. to isolate your app's
logs from third-party libraries), pass `app_logger_name`:

```python
setup_logging(app_logger_name="myproject")
```

With a named logger, `myproject.*` records reach the handlers, and so do at least
the warnings and errors that pw-foundation and pw-core log (`pw_foundation.*`, such
as `env_var_malformed`, and `pw_core.*`). `log_exception()` logs under
`myproject.exceptions`. Where the root logger has a handler of its own, these
records show there too.

A library that sets up logging for itself at import can check first, so it does
not replace a setup that `setup_logging()` has already made:

```python
from pw_foundation.log import is_configured, setup_logging

if not is_configured():
    setup_logging(app_logger_name="mylib")
```

`is_configured()` is true once `setup_logging()` has been called, directly or by
the implicit setup.

## Getting a logger

```python
from pw_foundation.log import get_logger

logger = get_logger(__name__)

logger.info("summarize_started", model="gpt-4o", task_id=42)
logger.warning("retry", attempt=3, reason="timeout")
logger.error("summarize_failed", task_id=42)
```

All key-value pairs are included as structured fields in the log record.

## Context binding

Attach fields to all log records within a scope:

```python
from pw_foundation.log import log_context

with log_context(task_id=42, item_id=7):
    logger.info("summarize_started")  # includes task_id=42, item_id=7
    logger.info("summarize_complete")  # same context
# Context cleared after the block
```

Context is context-local via `structlog.contextvars`, so it works correctly with concurrent requests in FastAPI.

## Logging exceptions

`log_exception()` handles the two exception branches differently:

```python
from pw_foundation.log import log_exception

try:
    do_something()
except AppError as e:
    log_exception(e, message_prepend="pipeline failed", event_prefix="MYAPP")
```

| Exception type | Log level | Traceback | Event key |
|---------------|-----------|-----------|-----------|
| `AppError` | ERROR | Full traceback | `MYAPP-SummarizeError` |
| `FlowException` | WARNING | No traceback | `MYAPP-ConfigurationError` |
| Other | ERROR | No traceback | `MYAPP-ValueError` |

A validation error wrapping a validator's `InvalidInputError` is logged as that `InvalidInputError` — see [exceptions.md](exceptions.md#builtin-bases-valueerror-and-runtimeerror).

The event key format `{prefix}-{ClassName}` is designed for grep:

```bash
grep MYAPP-SummarizeError logs/app.jsonl
```

### Local variables in tracebacks

Console tracebacks show frames, source lines and the exception chain, without the frames' local variables. To show the locals while debugging:

```python
setup_logging(traceback_locals=True)  # or LOG_TRACEBACK_LOCALS=1
```

**This prints whatever the frames hold, secrets included**: API keys, request headers, database URLs with passwords. Keep it off wherever console output is stored or shared.

The argument wins over the env var. The env var takes `1` / `true` / `yes` / `on` and `0` / `false` / `no` / `off`; anything else logs an `env_var_malformed` warning and leaves locals off. The JSON-lines file never contains locals.

## Verbose helper

For operations with a `--verbose` flag:

```python
from pw_foundation.log import log_verbose

log_verbose(logger, "summarized text", verbose=verbose, tokens=1200)
# verbose=True  → logger.info(...)
# verbose=False → logger.debug(...)
```

## Third-party log levels

By default `setup_logging` attaches its handlers to the **root** logger, so records
from any library propagate into your output.

A module that imports a library noisy at `ERROR` for routine cases sets that library's level itself and documents the override variable; nothing in pw-foundation does so.

## Output formats

**Console** (development): colored, human-readable via `structlog.dev.ConsoleRenderer`; tracebacks leave out [local variables](#local-variables-in-tracebacks) by default.

**File** (production): JSON-lines via `structlog.processors.JSONRenderer`. Rotates at 10MB, keeps 5 backups.

```json
{"event": "summarize_started", "model": "gpt-4o", "task_id": 42, "level": "info", "timestamp": "2026-04-12T14:30:00Z", "logger": "app.services.summarize"}
```

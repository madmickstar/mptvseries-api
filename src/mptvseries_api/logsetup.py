"""Logging setup: one rotating file plus a console stream, both driven by `.env`.

Why this module exists
----------------------
Every submodule already had `logging.getLogger("mptvseries_api.<part>")`, but nothing ever attached a
handler except two `logging.basicConfig()` calls (console only). So the proxy's real failure modes —
a 404 on `/languages.xml`, an artwork fetch that 502s, a token that v4 keeps rejecting — were visible
only in whatever terminal happened to be running the process, and vanished with it. This adds a file
that survives restarts, with size-bounded rollover so a long-lived home-lab proxy cannot fill its own
disk: `LOG_MAX_BYTES` x (`LOG_BACKUP_COUNT` + 1) is the hard ceiling on log bytes.

Knobs (see `.env.example`)
-------------------------
`LOG_LEVEL` · `LOG_FILE` · `LOG_MAX_BYTES` (default 10 MiB) ·
`LOG_BACKUP_COUNT` (default 5, i.e. the current file + 5 rotated ones) ·
`LOG_TO_CONSOLE`.

Four non-obvious things this file gets right, each measured rather than assumed
-------------------------------------------------------------------------------
1. **Handlers go on the root logger, not on `mptvseries_api`.** The point is to capture uvicorn's
   records too (startup, and one line per request), and those are emitted by `uvicorn.*` loggers.
2. **`cli.py` must pass `log_config=None` to uvicorn.** Measured against uvicorn 0.52.4: `uvicorn.run()`
   applies its own `logging.config.dictConfig`, which *keeps* a root file handler but gives the
   `uvicorn` logger `propagate=False` and its own stderr/stdout handlers — so every server line,
   including each access log, goes to the terminal and never into the rotating file. With
   `log_config=None` uvicorn has no handlers of its own, propagates to root, and the same lines land
   in the file. That is the whole reason serve-mode logging works; do not "tidy up" that argument.
3. **Encoding is pinned to UTF-8.** Messages here contain non-ASCII (`→`, `—`); a log file opened with
   the locale default blows up inside `Handler.emit` on a box where the locale is POSIX/C. A logging
   failure must never be able to break request handling, and this one would.
4. **A relative `LOG_FILE` resolves against the working directory, and every run says which
   directory it picked.** The default `logs/mptvseries_api.log` is deliberately *not* anchored to the
   package or the repository: anchoring it would make a wheel-installed proxy write into site-packages,
   and would silently override an operator who meant "relative to where I run this". So the answer to
   "where did it actually land?" has to come from the process, not from reading the config file — which
   is why `configure_logging` logs the resolved absolute path (plus the cwd) as the first line, into the
   log file itself. A supervisor with a different `WorkingDirectory`, or an alias that cds elsewhere,
   then leaves evidence in the artifact instead of a mystery.

Rotation is per-process: `RotatingFileHandler` does not coordinate between processes, so run one
worker per log file (or give each worker its own `LOG_FILE`). To pin the location to one
directory regardless of where the process is started, set an absolute path in `.env`.
"""

from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path
from typing import TypeVar

from .config import Settings

#: Name used when a path is configured as a directory rather than a file.
DEFAULT_LOG_FILENAME = "mptvseries_api.log"

#: Marks the handlers this module owns, so re-configuring removes ours and never a host
#: application's handlers. Without it, embedding the proxy in another app would let us delete theirs.
_MANAGED_ATTR = "_mptvseries_api_managed_handler"

LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"

_LOGGING_LEVELS = {
    "CRITICAL": logging.CRITICAL,
    "ERROR": logging.ERROR,
    "WARNING": logging.WARNING,
    "INFO": logging.INFO,
    "DEBUG": logging.DEBUG,
}


def resolve_level(name: str) -> int:
    """Map a level name to a level number. Unknown names are an error, not a silent INFO.

    The old `getattr(logging, level.upper(), logging.INFO)` in `create_app` meant a typo in `.env`
    (`LOG_LEVEL=INFP`) produced a proxy that quietly logged nothing at the level you asked for.
    """
    key = name.strip().upper()
    if key not in _LOGGING_LEVELS:
        raise ValueError(f"log_level must be one of {sorted(_LOGGING_LEVELS)}, got {name!r}")
    return _LOGGING_LEVELS[key]


def get_logger(name: str = "mptvseries_api") -> logging.Logger:
    """Logger under the package namespace. Kept as a helper so call sites stay uniform."""
    return logging.getLogger(name)


_HandlerT = TypeVar("_HandlerT", bound=logging.Handler)


def _managed(handler: _HandlerT) -> _HandlerT:
    """Mark and format a handler, preserving its concrete type.

    The generic signature is not decoration. An earlier version annotated this `Handler -> Handler`, which
    widened the return type and forced the startup line to reach for `baseFilename` through `getattr` with
    a fallback — code that can never run (`build_file_handler` returns None only when file logging is off)
    while reading as if it could. Keeping the concrete type means `handler.baseFilename` type-checks, so a
    future rename fails at mypy time instead of silently picking up the fallback string.
    """
    setattr(handler, _MANAGED_ATTR, True)
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    return handler


def _drop_managed_handlers(logger: logging.Logger) -> None:
    for handler in list(logger.handlers):
        if getattr(handler, _MANAGED_ATTR, False):
            logger.removeHandler(handler)
            handler.close()


def _file_target(log_file: Path) -> Path:
    """Resolve the file to write to, creating parent directories.

    A directory (or a bare `logs`) is accepted and gets `DEFAULT_LOG_FILENAME` appended — that shape
    is what people type when they mean "put the log in this folder".

    Returned resolved. `logging.FileHandler` already makes `baseFilename` absolute on its own
    (`os.path.abspath(os.path.expanduser(...))`, measured), so `.resolve()` is not what makes the startup
    line absolute — mutation testing proved that deleting it left every handler-side test green. What it
    does buy is normalisation: `logs/../logs/x.log` and `logs/x.log` collapse to one target instead of two
    spelling variants with separate backup chains, and a symlinked `logs` directory reports the directory
    the bytes really land in. Pinned directly by `test_file_target_returns_an_absolute_resolved_path`,
    because nothing observable through the handler would notice if it were removed.
    """
    target = log_file.expanduser()
    if target.is_dir():
        target = target / DEFAULT_LOG_FILENAME
    target.parent.mkdir(parents=True, exist_ok=True)
    return target.resolve()


def build_file_handler(settings: Settings) -> logging.handlers.RotatingFileHandler | None:
    """Rotating file handler for `settings.log_file`, or None when file logging is off.

    Raises OSError (caller decides how to degrade) rather than swallowing it here, so a
    misconfigured path is reported once, loudly, instead of silently producing no log file at all.
    """
    if settings.log_file is None:
        return None
    target = _file_target(settings.log_file)
    handler = logging.handlers.RotatingFileHandler(
        target,
        maxBytes=settings.log_max_bytes,
        backupCount=settings.log_backup_count,
        encoding="utf-8",
        # mode "a": restarting the proxy appends to the tail of the previous run instead of
        # truncating the only copy of yesterday's errors. Rotation is enforced by size, not by run.
        mode="a",
    )
    return _managed(handler)


def configure_logging(settings: Settings) -> logging.Logger:
    """Attach this app's handlers to the root logger and set the level. Idempotent.

    Idempotency matters twice here: `create_app` is called once per uvicorn reload worker, and tests
    build many apps in one process. Both would otherwise stack duplicate handlers and log every line
    several times — which reads like a bug in the code being debugged.
    """
    root = logging.getLogger()
    level = resolve_level(settings.log_level)
    root.setLevel(level)
    _drop_managed_handlers(root)

    # Set in the success branch below; it is what the startup line reports. `None` here means file logging
    # is off, and nothing downstream guesses at a path when this stays None.
    opened: str | None = None

    if settings.log_file is not None:
        try:
            handler = build_file_handler(settings)
        except OSError as exc:
            # An unwritable log path must not stop the proxy from serving the plugin. Degrade to
            # console and say why, once, instead of failing startup or logging nothing.
            console = _managed(logging.StreamHandler(sys.stderr))
            root.addHandler(console)
            # Absolute, like the success path: a failure line naming `logs/x.log` while cwd is somewhere
            # else is exactly the ambiguity this whole block exists to remove.
            root.warning(
                "log file %s is unusable (%s); falling back to console logging only",
                str(settings.log_file.expanduser().resolve()),
                exc,
            )
            return get_logger()
        if handler is not None:
            root.addHandler(handler)
            # What RotatingFileHandler actually opened. logging.FileHandler makes baseFilename absolute via
            # os.path.abspath(os.path.expanduser(...)), so this is the artifact's own statement of where it
            # is writing rather than a restatement of the configured value.
            opened = handler.baseFilename

    if settings.log_to_console:
        root.addHandler(_managed(logging.StreamHandler(sys.stderr)))

    # uvicorn's loggers are the reason handlers sit on root. If an embedding app (or a previous
    # `dictConfig`) turned their propagation off, server lines stop reaching our file; re-enable it.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logging.getLogger(name).propagate = True

    # Emitted last, once every handler is attached, so this line lands in the log file *and* the console
    # mirror. A relative default resolves against the cwd, so the run has to name the directory it chose:
    # otherwise "where did the log actually go?" is answerable only by guessing where the process was
    # started from, which is how a supervisor with its own WorkingDirectory ends up with logs nobody can
    # find while the operator keeps looking in the project tree.
    if opened is None:
        root.info("logging to console only (LOG_FILE is empty); cwd=%s", Path.cwd())
    else:
        root.info(
            "logging to %s (cwd=%s; rotate at %d bytes, keep %d backup(s))",
            opened,
            Path.cwd(),
            settings.log_max_bytes,
            settings.log_backup_count,
        )

    return get_logger()


__all__ = ["DEFAULT_LOG_FILENAME", "LOG_FORMAT", "configure_logging", "get_logger", "resolve_level"]

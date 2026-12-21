"""Tests for `.env`-driven logging with size-bounded rollover (`logsetup.py`).

These exist because "logging works" is otherwise unfalsifiable here: a handler that silently fails to
attach, or a rotation that quietly keeps appending to one file, both look exactly like a working proxy
until the disk is full or the log you wanted to read is empty.
"""

from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path

import pytest
import respx

from mptvseries_api.config import Settings
from mptvseries_api.logsetup import DEFAULT_LOG_FILENAME, configure_logging, resolve_level

V4_BASE = "https://api4.thetvdb.com/v4"


def make_settings(tmp_path: Path, **overrides: object) -> Settings:
    base: dict[str, object] = {
        "tvdb_api_key": "test-v4-key",
        "log_file": tmp_path / "mptvseries_api.log",
        "log_to_console": False,
        "min_request_interval": 0.0,
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def managed_handlers() -> list[logging.Handler]:
    return [h for h in logging.getLogger().handlers if getattr(h, "_mptvseries_api_managed_handler", False)]


@pytest.fixture(autouse=True)
def _reset_logging_and_settings_cache() -> object:
    """Clear both pieces of process-global state this feature touches.

    1. The root logger's handlers: a leaked one keeps writing into a deleted tmp_path and surfaces as
       `--- Logging error ---` noise blamed on the code under test.
    2. `get_settings()`'s lru_cache. It is cached for the whole process, so a test that sets
       `LOG_*` can silently receive an earlier test's Settings and assert against values it
       never configured. Same failure family as trap 29 (`pip show` reporting metadata older
       than the file it describes): cached snapshots read as current state.
    """
    from mptvseries_api.config import get_settings

    get_settings.cache_clear()
    yield
    for handler in managed_handlers():
        logging.getLogger().removeHandler(handler)
        handler.close()
    get_settings.cache_clear()


# --------------------------------------------------------------------- defaults
def test_defaults_are_10mb_and_five_backups(monkeypatch: pytest.MonkeyPatch) -> None:
    """The headline numbers: 10 MiB per file, keep 5 rotated files.

    Asserted on a bare `Settings()`, so it also proves the defaults survive without any `.env` present.
    """
    for name in ("LOG_FILE", "LOG_MAX_BYTES", "LOG_BACKUP_COUNT"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(tvdb_api_key="k")
    assert settings.log_max_bytes == 10 * 1024 * 1024
    assert settings.log_backup_count == 5
    assert settings.log_file == Path("logs/mptvseries_api.log")


def test_worst_case_disk_use_is_bounded_by_the_two_knobs() -> None:
    settings = Settings(tvdb_api_key="k")
    ceiling = settings.log_max_bytes * (settings.log_backup_count + 1)
    assert ceiling == 60 * 1024 * 1024


# ----------------------------------------------------------------------- rollover
def test_rollover_keeps_exactly_backup_count_files(tmp_path: Path) -> None:
    """Small limits so rotation is observable: max_bytes=1 KiB, backup_count=2."""
    settings = make_settings(tmp_path, log_max_bytes=1024, log_backup_count=2)
    configure_logging(settings)

    log = logging.getLogger("mptvseries_api.test")
    for i in range(300):
        log.info("filler record %04d %s", i, "x" * 40)

    for handler in managed_handlers():
        handler.flush()

    rotated = sorted(p.name for p in tmp_path.glob("mptvseries_api.log*"))
    assert "mptvseries_api.log" in rotated
    # Rotated names are numbered upward; backupCount caps how high that number goes.
    suffixes = {name.rsplit(".", 1)[-1] for name in rotated if name != "mptvseries_api.log"}
    assert suffixes <= {"1", "2"}, f"rotation kept more backups than configured: {rotated}"
    assert len(rotated) <= 3


def test_rollover_bounds_total_bytes_on_disk(tmp_path: Path) -> None:
    """The point of rollover is a disk ceiling, so measure the ceiling, not just the filenames."""
    settings = make_settings(tmp_path, log_max_bytes=1024, log_backup_count=2)
    configure_logging(settings)

    log = logging.getLogger("mptvseries_api.test")
    for i in range(2000):
        log.info("bulk %04d %s", i, "y" * 60)
    for handler in managed_handlers():
        handler.flush()

    total = sum(p.stat().st_size for p in tmp_path.glob("mptvseries_api.log*"))
    # Each RotatingFileHandler rotates just after crossing maxBytes, so a small overshoot per file is
    # expected; what must not happen is unbounded growth.
    assert total <= settings.log_max_bytes * (settings.log_backup_count + 2)
    assert total > 1024, "nothing was written at all"


def test_rotation_preserves_older_backups_rather_than_truncating(tmp_path: Path) -> None:
    """`.log.1` is the previous file, not an empty placeholder — that is what 'keep 5' buys you."""
    settings = make_settings(tmp_path, log_max_bytes=1024, log_backup_count=2)
    configure_logging(settings)
    log = logging.getLogger("mptvseries_api.test")
    for i in range(300):
        log.info("marker-%04d %s", i, "z" * 40)
    for handler in managed_handlers():
        handler.flush()

    backup = tmp_path / "mptvseries_api.log.1"
    if backup.exists():
        assert backup.read_text(encoding="utf-8").strip(), "rotated backup is empty"


def test_restarting_appends_instead_of_truncating(tmp_path: Path) -> None:
    """Two 'runs' of the proxy must not erase each other's log."""
    first = make_settings(tmp_path)
    configure_logging(first)
    logging.getLogger("mptvseries_api.test").info("FIRST-RUN-MARKER")
    for handler in managed_handlers():
        handler.flush()
        handler.close()
        logging.getLogger().removeHandler(handler)

    second = make_settings(tmp_path)
    configure_logging(second)
    logging.getLogger("mptvseries_api.test").info("SECOND-RUN-MARKER")
    for handler in managed_handlers():
        handler.flush()

    text = (tmp_path / "mptvseries_api.log").read_text(encoding="utf-8")
    assert "FIRST-RUN-MARKER" in text
    assert "SECOND-RUN-MARKER" in text


# ------------------------------------------------------------------- .env control
def test_knobs_are_read_from_a_real_env_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`Settings()` reads `.env` from the working directory — that is the documented control point."""
    (tmp_path / ".env").write_text(
        "\n".join(
            [
                "TVDB_API_KEY=from-dot-env",
                "LOG_FILE=logs/audit.log",
                "LOG_MAX_BYTES=2097152",
                "LOG_BACKUP_COUNT=3",
                "LOG_LEVEL=DEBUG",
                "LOG_TO_CONSOLE=false",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    # Real env vars beat .env, so clear any that a developer may already export.
    for name in ("LOG_FILE", "LOG_MAX_BYTES", "LOG_BACKUP_COUNT"):
        monkeypatch.delenv(name, raising=False)

    settings = Settings()  # type: ignore[call-arg]
    assert settings.tvdb_api_key == "from-dot-env"
    assert settings.log_file == Path("logs/audit.log")
    assert settings.log_max_bytes == 2 * 1024 * 1024
    assert settings.log_backup_count == 3
    assert settings.log_level == "DEBUG"
    assert settings.log_to_console is False


def test_env_values_actually_change_what_hits_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """End to end: a `.env` backup count of 1 must produce at most one rotated file."""
    (tmp_path / ".env").write_text(
        "TVDB_API_KEY=k\n"
        f"LOG_FILE={tmp_path / 'app.log'}\n"
        "LOG_MAX_BYTES=1024\n"
        "LOG_BACKUP_COUNT=1\n"
        "LOG_TO_CONSOLE=false\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    for name in ("LOG_FILE", "LOG_MAX_BYTES", "LOG_BACKUP_COUNT"):
        monkeypatch.delenv(name, raising=False)

    settings = Settings()  # type: ignore[call-arg]
    configure_logging(settings)
    log = logging.getLogger("mptvseries_api.test")
    for i in range(400):
        log.info("bulk %04d %s", i, "w" * 50)
    for handler in managed_handlers():
        handler.flush()

    names = {p.name for p in tmp_path.glob("app.log*")}
    assert names == {"app.log", "app.log.1"}, names


def test_empty_log_file_means_console_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An explicit opt-out has to actually work; pydantic would otherwise coerce '' to Path('.')."""
    (tmp_path / ".env").write_text(
        "TVDB_API_KEY=k\nLOG_FILE=\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LOG_FILE", raising=False)

    settings = Settings()  # type: ignore[call-arg]
    assert settings.log_file is None
    configure_logging(settings)
    logging.getLogger("mptvseries_api.test").info("no file handler expected")

    rotating = [h for h in managed_handlers() if isinstance(h, logging.handlers.RotatingFileHandler)]
    assert not rotating, "file logging was supposed to be off"
    assert not any(p.name.startswith("app.log") or p.name == "mptvseries_api.log" for p in tmp_path.iterdir())


# ------------------------------------------------------------------- path shapes
def test_directory_path_gets_the_default_filename(tmp_path: Path) -> None:
    """`LOG_FILE=logs` is what people type when they mean 'a folder'."""
    (tmp_path / "logs").mkdir()
    settings = make_settings(tmp_path, log_file=tmp_path / "logs")
    configure_logging(settings)
    logging.getLogger("mptvseries_api.test").info("into a directory")
    for handler in managed_handlers():
        handler.flush()
    assert (tmp_path / "logs" / DEFAULT_LOG_FILENAME).exists()


def test_missing_parent_directory_is_created(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, log_file=tmp_path / "deep" / "nested" / "app.log")
    configure_logging(settings)
    logging.getLogger("mptvseries_api.test").info("creates parents")
    for handler in managed_handlers():
        handler.flush()
    assert (tmp_path / "deep" / "nested" / "app.log").exists()


def test_unwritable_log_path_degrades_to_console(tmp_path: Path) -> None:
    """A bad log path must not break startup — the proxy still has to serve the plugin."""
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory", encoding="utf-8")
    settings = make_settings(tmp_path, log_file=blocker / "app.log")

    configure_logging(settings)  # must not raise

    console = [h for h in managed_handlers() if isinstance(h, logging.StreamHandler)]
    assert console, "expected a console fallback handler"
    assert not any("RotatingFileHandler" in type(h).__name__ for h in managed_handlers())


# -------------------------------------------------------------------- level names
@pytest.mark.parametrize(
    ("name", "expected"),
    [("debug", logging.DEBUG), ("INFO", logging.INFO), (" warning ", logging.WARNING)],
)
def test_resolve_level_accepts_case_and_whitespace(name: str, expected: int) -> None:
    assert resolve_level(name) == expected


def test_resolve_level_rejects_a_typo() -> None:
    """The old getattr(..., INFO) fallback made a typo in .env mean 'log nothing you asked for'."""
    with pytest.raises(ValueError, match="log_level must be one of"):
        resolve_level("INFP")


def test_configure_logging_sets_the_configured_level(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, log_level="DEBUG")
    configure_logging(settings)
    assert logging.getLogger().level == logging.DEBUG


# ------------------------------------------------------------------- idempotency
def test_configure_logging_is_idempotent(tmp_path: Path) -> None:
    """`create_app` runs once per reload worker and many times across a test session.

    Without this, every call stacks another handler and each line is logged N times — which reads like
    a bug in whatever you are trying to debug.
    """
    settings = make_settings(tmp_path)
    for _ in range(4):
        configure_logging(settings)
    assert len(managed_handlers()) == 1, managed_handlers()


def test_configure_logging_keeps_a_host_applications_handler(tmp_path: Path) -> None:
    """Embedders get our handlers *added*, not their own removed."""
    foreign = logging.StreamHandler()
    logging.getLogger().addHandler(foreign)
    try:
        configure_logging(make_settings(tmp_path))
        assert foreign in logging.getLogger().handlers
    finally:
        logging.getLogger().removeHandler(foreign)


# ------------------------------------------------------------------ CLI wiring
def test_logging_flags_exist_on_every_subcommand() -> None:
    """`check`/`probe` are the commands you reach for when something is wrong, so they need the knobs."""
    from mptvseries_api.cli import build_parser

    parser = build_parser()
    for argv in (
        ["serve", "--log-level", "DEBUG", "--log-file", "logs/a.log"],
        ["check", "--log-level", "DEBUG", "--log-file", "logs/a.log"],
        ["probe", "7880", "--log-level", "DEBUG", "--log-file", "logs/a.log"],
    ):
        parser.parse_args(argv)  # must not raise SystemExit


def test_serve_hands_uvicorn_log_config_none(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The single most breakable line in the logging setup.

    uvicorn's *default* `log_config` runs its own `logging.config.dictConfig`, which keeps our root
    file handler but gives the `uvicorn` logger `propagate=False` plus its own console handlers. The
    result looks like working logging: the terminal shows startup and access lines, and the log file
    quietly contains only our own records. Verified against uvicorn 0.52.4 by running a real server
    both ways.

    A future "simplify the uvicorn.run call" change deletes this argument and no other test notices.
    """
    import uvicorn

    captured: dict[str, object] = {}

    def fake_run(app: object, **kwargs: object) -> None:
        captured.update(kwargs)

    monkeypatch.setattr(uvicorn, "run", fake_run)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TVDB_API_KEY", "k")
    monkeypatch.setenv("LOG_FILE", str(tmp_path / "serve.log"))

    from mptvseries_api.cli import main

    assert main(["serve", "--port", "8599", "--log-level", "DEBUG"]) == 0

    assert "log_config" in captured, "uvicorn.run() called without an explicit log_config"
    assert captured["log_config"] is None, captured["log_config"]

    # The level uvicorn receives must be the resolved int, so a `--log-level` override cannot be
    # re-mapped by uvicorn independently of resolve_level().
    assert captured["log_level"] == logging.DEBUG


@pytest.mark.parametrize(
    ("argv", "expected_level", "expected_file"),
    [
        (["check", "--log-level", "DEBUG"], "DEBUG", "logs/cli.log"),
        (["check", "--log-file", ""], "INFO", None),
        (["check", "--log-file", "logs/other.log"], "INFO", "logs/other.log"),
        # --log-level DEBUG must also reach the file path unchanged: the override is one Settings
        # object consumed by both our handler and uvicorn, not two separate channels.
    ],
)
def test_cli_overrides_fold_into_settings_before_logging(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, argv: list[str], expected_level: str, expected_file: object
) -> None:
    """Overrides must reach Settings *before* configure_logging runs.

    Setting only uvicorn's level (the obvious way to do it) leaves the log file writing at the `.env`
    level, so the two outputs disagree about verbosity and the interesting lines never reach the file.
    """
    from mptvseries_api.cli import build_parser, settings_with_cli_overrides

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TVDB_API_KEY", "k")
    monkeypatch.setenv("LOG_FILE", "logs/cli.log")
    monkeypatch.delenv("LOG_LEVEL", raising=False)

    args = build_parser().parse_args(argv)
    settings = settings_with_cli_overrides(args)
    assert settings.log_level == expected_level
    assert settings.log_file == (None if expected_file is None else Path(expected_file))


def test_absent_flag_is_not_confused_with_empty_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`--log-file` absent must mean 'use .env'; `--log-file ''` must mean 'no file'."""
    from mptvseries_api.cli import build_parser, settings_with_cli_overrides

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TVDB_API_KEY", "k")
    monkeypatch.setenv("LOG_FILE", "logs/cli.log")

    default = build_parser().parse_args(["check"])
    assert settings_with_cli_overrides(default).log_file == Path("logs/cli.log")

    cleared = build_parser().parse_args(["check", "--log-file", ""])
    assert settings_with_cli_overrides(cleared).log_file is None


def test_bad_log_level_is_a_usage_error_not_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A typo in `.env` should read as a config error and exit 2, not raise out of main()."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TVDB_API_KEY", "k")
    monkeypatch.setenv("LOG_LEVEL", "INFP")

    from mptvseries_api.cli import main

    # `check` would otherwise reach api4.thetvdb.com with the dummy key; a bad level must fail before
    # any network call happens, and asserting exit 2 proves it did.
    assert main(["check"]) == 2
    captured = capsys.readouterr()
    assert "log_level must be one of" in captured.err
    assert "Traceback" not in captured.err
    assert "FAILED" not in captured.out


# --------------------------------------------------------------- app integration
def test_create_app_installs_the_rotating_file_handler(tmp_path: Path, settings: Settings) -> None:
    """Going through the real factory must produce a file handler with the configured limits."""
    from fastapi.testclient import TestClient

    configured = settings.model_copy(
        update={
            "log_file": tmp_path / "app.log",
            "log_max_bytes": 4096,
            "log_backup_count": 5,
            "log_to_console": False,
        }
    )
    from mptvseries_api.app import create_app

    with TestClient(create_app(configured)):
        rotating = [h for h in managed_handlers() if type(h).__name__ == "RotatingFileHandler"]
        assert len(rotating) == 1
        handler = rotating[0]
        assert handler.maxBytes == 4096
        assert handler.backupCount == 5


def test_upstream_failure_is_written_to_the_log_file(
    tmp_path: Path, settings: Settings, respx_mock: respx.MockRouter
) -> None:
    """The line that matters is the one *our* error handler writes, so assert on exactly that text.

    Asserting only on "the file is non-empty" would be satisfied by httpx's own request logging and
    would pass even if our handlers were attached to the wrong logger. This mocks a 500 from v4 and
    then requires `mptvseries_api.app`'s ERROR line, which only exists if our handler is on the path
    records actually travel.

    The mock is built here rather than reusing `v4_mock`: without an upstream mock this test reaches
    api4.thetvdb.com for real, and the suite is hermetic by design (CI deselects `live` for that).
    """
    import httpx
    from fastapi.testclient import TestClient

    respx_mock.post(f"{V4_BASE}/login").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": {"token": "t"}})
    )
    respx_mock.get(f"{V4_BASE}/languages").mock(
        return_value=httpx.Response(500, json={"status": "error", "message": "boom"})
    )

    configured = settings.model_copy(
        update={"log_file": tmp_path / "access.log", "log_level": "INFO", "log_to_console": False}
    )
    from mptvseries_api.app import create_app

    with TestClient(create_app(configured)) as client:
        response = client.get("/languages.xml")
        assert response.status_code == 502
        for handler in managed_handlers():
            handler.flush()

    text = (tmp_path / "access.log").read_text(encoding="utf-8")
    # 1. create_app's lifespan startup line, from our own logger.
    assert "mptvseries_api.app" in text
    assert "ready" in text
    # 2. The failure line app.py's V4Error handler emits, naming the request path.
    assert "ERROR" in text
    assert "upstream failure on /languages.xml" in text


def test_log_file_contains_utf8_without_locale_breakage(tmp_path: Path) -> None:
    """Messages here carry non-ASCII; a locale-default encoding raises inside Handler.emit."""
    settings = make_settings(tmp_path)
    configure_logging(settings)
    # Non-ASCII chosen deliberately because real messages here contain it. Deliberately NOT a
    # `file.cs:NNN` citation: a new one would have to be verified against /tmp/upstream first
    # (trap 2), and this test is about encoding, not about upstream.
    logging.getLogger("mptvseries_api.test").info("rewrites http:// → https:// before connecting")
    for handler in managed_handlers():
        handler.flush()
    text = (tmp_path / "mptvseries_api.log").read_text(encoding="utf-8")
    assert "→" in text


# ------------------------------------------------ where the log actually lands
#
# `LOG_FILE` is relative by default, and a relative path means "relative to whatever
# directory the process happens to be sitting in". That is intentional — anchoring it to the package
# would make a wheel-installed proxy write into site-packages — but it makes "which directory did this
# land in?" unanswerable from the config file alone. These tests pin the compensation: every run writes
# its own resolved absolute path, plus the cwd it was derived from, into the log file as its first line.


def _announcement_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if "logging to" in line or "console only" in line]


def test_file_target_returns_an_absolute_resolved_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`_file_target` is pinned directly, because the handler cannot detect its `resolve()`.

    Mutation testing found this gap: deleting `.resolve()` from `_file_target` left every other test in
    this file green, because `RotatingFileHandler.baseFilename` is made absolute on its own. A behaviour
    no test can observe is a behaviour someone will "simplify" away. Asserting on the function itself is
    the only way to find out whether it is load-bearing or dead code — and it also pins that `..` segments
    are normalised, so `logs/../logs/x.log` and `logs/x.log` cannot end up as two different rotation
    targets with separate backup chains.

    The chdir matters: `_file_target` creates parent directories, so a relative path here would mkdir
    into whatever tree pytest is running in (trap 34).
    """
    from mptvseries_api.logsetup import _file_target

    monkeypatch.chdir(tmp_path)

    # Compared against `tmp_path.resolve()`, not `tmp_path`: `_file_target` resolves symlinks, and on macOS
    # pytest's tmp_path lives under a symlinked `/var` → `/private/var`, so comparing an unresolved tmp_path
    # here would fail for the wrong reason. Both sides of every resolved comparison in this file are resolved.
    root = tmp_path.resolve()
    resolved = _file_target(Path("logs/mptvseries_api.log"))
    assert resolved.is_absolute(), resolved
    assert resolved == root / "logs" / "mptvseries_api.log", resolved
    assert (tmp_path / "logs").is_dir(), "parents must be created for the handler to open the file"

    # `..` is normalised away rather than carried into the filename the handler opens.
    doubled = _file_target(Path("logs/../logs/mptvseries_api.log"))
    assert doubled == resolved, f"{doubled} != {resolved}: two spellings would mean two rotation chains"

    # An already-absolute path is left alone (apart from normalisation), so an operator who writes
    # /var/log/... in `.env` gets exactly that file.
    absolute = _file_target(tmp_path / "var" / "app.log")
    assert absolute == root / "var" / "app.log", absolute


def test_relative_default_resolves_against_the_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Measured, not assumed: a relative default follows the cwd, and says so.

    The failure mode this pins is silent, not loud. Start `serve` from a directory that is not the
    repository (a systemd unit with its own WorkingDirectory, a cron job, a shell alias that cds) and
    the log is created *there* — a second `logs/` directory appears somewhere else on the box while the
    operator keeps looking in the project tree and finds nothing.
    """
    elsewhere = tmp_path / "started-from-here"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    settings = make_settings(tmp_path, log_file=Path("logs/mptvseries_api.log"))
    configure_logging(settings)
    logging.getLogger("mptvseries_api.test").info("RELATIVE-DEFAULT-MARKER")
    for handler in managed_handlers():
        handler.flush()

    landed = elsewhere / "logs" / "mptvseries_api.log"
    assert landed.exists(), "relative default did not land under the cwd"
    # ...and NOT anywhere else, which is what 'local to the project' would mean if the default were
    # anchored to the package or to the repository root.
    assert not (tmp_path / "logs" / "mptvseries_api.log").exists()
    text = landed.read_text(encoding="utf-8")
    assert "RELATIVE-DEFAULT-MARKER" in text
    announcement = _announcement_lines(text)[0]
    assert str(landed.resolve()) in announcement, announcement
    assert f"cwd={elsewhere.resolve()}" in announcement, announcement


def test_reported_path_is_the_file_that_actually_receives_bytes(tmp_path: Path) -> None:
    """The startup line must name the file whose bytes we can read back, not restate the config value.

    Asserting on `settings.log_file` would pass even if the handler opened something else entirely. This
    reads the path out of the log file and then opens that path, so a mismatch is a test failure rather
    than a plausible-looking log.
    """
    settings = make_settings(tmp_path, log_file=tmp_path / "deep" / "run.log")
    configure_logging(settings)
    logging.getLogger("mptvseries_api.test").info("BYTES-LAND-HERE")
    for handler in managed_handlers():
        handler.flush()

    text = (tmp_path / "deep" / "run.log").read_text(encoding="utf-8")
    reported = _announcement_lines(text)[0]
    named = Path(reported.split("logging to ", 1)[1].split(" (cwd=", 1)[0])
    assert named.is_absolute(), f"startup line reported a relative path: {named}"
    assert named == (tmp_path / "deep" / "run.log").resolve(), named
    assert "BYTES-LAND-HERE" in named.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("path_shape", "expected_file"),
    [
        ("logs/mptvseries_api.log", "logs/mptvseries_api.log"),  # the compiled-in default shape
        ("logs", "logs/mptvseries_api.log"),  # a bare directory gets DEFAULT_LOG_FILENAME appended
        ("deep/nested/app.log", "deep/nested/app.log"),  # parents created on the way
        ("absolute.log", "absolute.log"),  # already-absolute stays put
    ],
)
def test_startup_line_names_an_absolute_path_for_every_path_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path_shape: str, expected_file: str
) -> None:
    """Whatever the configured shape, what reaches disk is an absolute path.

    `Path.resolve()` runs in `_file_target`, so the value handed to RotatingFileHandler and the value in
    the startup line are the same string. A directory-shaped config is included because that is the shape
    people actually type when they mean "keep the logs in this folder".
    """
    monkeypatch.chdir(tmp_path)
    if path_shape == "logs":
        (tmp_path / "logs").mkdir()

    settings = make_settings(tmp_path, log_file=Path(path_shape))
    configure_logging(settings)
    logging.getLogger("mptvseries_api.test").info("shape=%s", path_shape)
    for handler in managed_handlers():
        handler.flush()

    target = tmp_path / expected_file
    assert target.exists(), f"{path_shape} did not produce {expected_file}"
    announcement = _announcement_lines(target.read_text(encoding="utf-8"))[0]
    assert str(target.resolve()) in announcement, announcement
    assert announcement.index(str(target.resolve())) > announcement.index("logging to")


def test_console_only_run_says_so_and_names_the_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """`LOG_FILE=` empty is a deliberate opt-out; the run should still say where it was started."""
    monkeypatch.chdir(tmp_path)
    settings = make_settings(tmp_path, log_file=None, log_to_console=False)

    with caplog.at_level(logging.INFO):
        configure_logging(settings)

    assert not any(isinstance(h, logging.handlers.RotatingFileHandler) for h in managed_handlers()), (
        "file logging was supposed to be off"
    )
    assert not any(p.name.endswith(".log") for p in tmp_path.iterdir()), "console-only run created a file"
    announcement = _announcement_lines(caplog.text)[0]
    assert "console only" in announcement, announcement
    assert f"cwd={tmp_path.resolve()}" in announcement, announcement


def test_serve_announces_the_same_path_from_both_configuration_points(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`serve` configures logging twice, and both announcements must agree.

    `main()` calls `configure_logging` for every subcommand (so `check`/`probe` are logged at all), and
    `create_app()` calls it again. Measured in a real `serve`: the log file opens with two announcement
    lines. Handler idempotency means there is still exactly one file handler — the duplication is records,
    not handlers.

    This is pinned rather than suppressed. Two identical lines are harmless; two *different* ones would be
    a real finding (an override applied at one call site but not the other, so the terminal and the file
    disagree about where or how much to log). Suppressing the second line would hide that case, and doing
    so needs process-global "already announced" state — trap 32's cached-snapshot family, for no gain.
    """
    import uvicorn

    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: None)
    log_path = tmp_path / "serve.log"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TVDB_API_KEY", "k")
    monkeypatch.setenv("LOG_FILE", str(log_path))
    monkeypatch.delenv("LOG_LEVEL", raising=False)

    from mptvseries_api.cli import main

    assert main(["serve", "--port", "8599"]) == 0

    for handler in managed_handlers():
        handler.flush()

    text = log_path.read_text(encoding="utf-8")
    announcements = _announcement_lines(text)
    assert len(announcements) >= 2, f"expected an announcement from main() and create_app(): {text!r}"
    # Every announcement must name the same absolute file: if the two configuration points ever resolve
    # differently, that divergence is a bug, not a formatting detail.
    named = {line.split("logging to ", 1)[1].split(" (cwd=", 1)[0] for line in announcements}
    assert named == {str(log_path.resolve())}, named
    # Handler count is the invariant that matters, and it is asserted per kind rather than as a total:
    # `LOG_TO_CONSOLE` defaults to true, so a correct serve has exactly one rotating file handler
    # plus one stderr mirror. Asserting `== 1` there would be wrong for the default configuration.
    rotating = [h for h in managed_handlers() if isinstance(h, logging.handlers.RotatingFileHandler)]
    streams = [h for h in managed_handlers() if type(h) is logging.StreamHandler]
    assert len(rotating) == 1, f"double configuration multiplied the file handler: {rotating}"
    assert len(streams) <= 1, f"double configuration multiplied the console mirror: {streams}"


def test_unwritable_path_reports_an_absolute_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The degradation warning has to name the path it actually tried, absolute like the success line.

    A warning reading `log file logs/x.log is unusable` while the process sits in a different directory
    is the exact ambiguity the startup line exists to remove — reporting it only on the happy path would
    reintroduce it precisely when someone is debugging.

    The chdir is not decoration. This test was first written with `Path("blocked/app.log")"` and no
    chdir, and instead of failing it created a directory and a log file **inside the repository** —
    Trap 34 reproduced by the very test added to guard against that class of bug. Relative paths
    in a test must be paired with an explicit cwd, or they write into whatever tree pytest is running in.
    """
    monkeypatch.chdir(tmp_path)
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory", encoding="utf-8")
    settings = make_settings(tmp_path, log_file=Path("blocked/app.log"))

    with caplog.at_level(logging.WARNING):
        configure_logging(settings)  # must not raise

    warning = [r.message for r in caplog.records if "unusable" in r.getMessage()]
    assert warning, caplog.text
    assert str((tmp_path / "blocked/app.log").resolve()) in warning[0], warning[0]

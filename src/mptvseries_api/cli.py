"""Command line entry point (`mptvseries-api`).

Subcommands:
  serve    run the proxy (uvicorn; TLS via --ssl-cert/--ssl-key)
  check    validate config + prove the v4 credentials work, then exit
  probe    fetch one series bundle and report what it contains (smoke test against live v4)

`check`/`probe` exist because the failure modes of this project are silent: a bad mirrors.xml or
a zip entry with the wrong name makes MP-TVSeries log one line and download nothing.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import Sequence

from . import __version__
from .cache import TTLCache
from .config import DEFAULT_CERTFILE, DEFAULT_KEYFILE, Settings, get_settings
from .errors import UpstreamUnavailable
from .logsetup import configure_logging, resolve_level
from .v4client import V4Client, V4Error

log = logging.getLogger("mptvseries_api.cli")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mptvseries-api",
        description="MP-TVSeries metadata proxy (legacy TheTVDB v1 API -> TVDB v4 or TMDb).",
    )
    parser.add_argument("--version", action="version", version=f"mptvseries_api {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the proxy server")
    serve.add_argument("--host", default=None, help="bind address (default: the HOST setting)")
    serve.add_argument("--port", type=int, default=None, help="bind port (default: the PORT setting)")
    serve.add_argument("--ssl-cert", default=None, help="TLS certificate file (default certs/cert.pem if present)")
    serve.add_argument("--ssl-key", default=None, help="TLS private key file (default certs/key.pem if present)")
    serve.add_argument("--public-base-url", default=None, help="base URL advertised in mirrors.xml")
    serve.add_argument("--reload", action="store_true", help="dev auto-reload")
    _add_logging_flags(serve)
    serve.set_defaults(handler=cmd_serve)

    check = sub.add_parser("check", help="validate configuration and v4 credentials")
    _add_logging_flags(check)
    check.set_defaults(handler=cmd_check)

    probe = sub.add_parser("probe", help="fetch a real series bundle and summarise it")
    probe.add_argument("series_id", type=int, help="TheTVDB series id")
    probe.add_argument("--language", default="en")
    _add_logging_flags(probe)
    probe.set_defaults(handler=cmd_probe)

    return parser


def _add_logging_flags(parser: argparse.ArgumentParser) -> None:
    """Logging overrides on every subcommand, not just `serve`.

    Wiring these only to `serve` made them unreachable for `check`/`probe`, which is exactly when you
    want to raise the level — those are the commands you run when something is misbehaving.
    """
    parser.add_argument("--log-level", default=None, help="override LOG_LEVEL for this run")
    parser.add_argument(
        "--log-file",
        default=None,
        help="override LOG_FILE; pass an empty value for console-only logging",
    )


def settings_with_cli_overrides(args: argparse.Namespace) -> Settings:
    """A fresh Settings with any `--log-*` / `--public-base-url` overrides folded in.

    Two things this has to get right, both learned the hard way:

    1. **Re-validate rather than `model_copy(update=…)`.** `model_copy` does not coerce or run
       validators, so `--log-file logs/x.log` stored a plain `str` in a field typed `Path | None`, and
       the first thing that touched it crashed with `AttributeError: 'str' object has no attribute
       'expanduser'`. Re-validating means the override goes through the same coercion as an `.env`
       value, and a genuinely bad one raises at startup instead of mid-request.
    2. **Return a new object rather than mutating the cached one.** `get_settings()` is `lru_cache`d,
       so assigning onto it changes configuration for everything else in the process that reads the
       same cached Settings.

    Overrides also have to land on Settings *before* logging is configured: setting only uvicorn's own
    level leaves the log file writing at the `.env` level, so the two outputs disagree about verbosity
    and the interesting lines never reach the file.
    """
    settings = get_settings()
    overrides: dict[str, object] = {}
    if getattr(args, "log_level", None):
        overrides["log_level"] = args.log_level
    if getattr(args, "log_file", None) is not None:
        # argparse distinguishes "flag absent" (None) from "flag given empty" (""), and the empty
        # form is how you ask for console-only logging.
        overrides["log_file"] = args.log_file or None
    if getattr(args, "public_base_url", None):
        overrides["public_base_url"] = args.public_base_url
    if not overrides:
        return settings
    merged = settings.model_dump(mode="python")
    merged.update(overrides)
    return Settings(**merged)  # type: ignore[arg-type]


def event_loop_for(platform: str) -> str:
    """The `loop` setting for uvicorn.

    Windows' default Proactor loop calls `socket.shutdown()` while dropping a connection. If the client has
    already reset it, that raises WinError 10054, logs a traceback and skips closing the socket and
    detaching it from the server. The selector loop has no such step. It handles at most 512 sockets on
    Windows, far more than a home proxy needs.
    """
    return "asyncio:SelectorEventLoop" if platform == "win32" else "auto"


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    settings = settings_with_cli_overrides(args)
    host = args.host or settings.host
    port = args.port or settings.port
    ssl_certfile = args.ssl_cert or (str(settings.ssl_certfile) if settings.ssl_certfile else None)
    ssl_keyfile = args.ssl_key or (str(settings.ssl_keyfile) if settings.ssl_keyfile else None)
    # Nothing configured: use the pair in ./certs if both files are there.
    if not ssl_certfile and not ssl_keyfile and DEFAULT_CERTFILE.is_file() and DEFAULT_KEYFILE.is_file():
        ssl_certfile, ssl_keyfile = str(DEFAULT_CERTFILE), str(DEFAULT_KEYFILE)

    try:
        # Validated here so a bad --log-level is reported as a usage error (exit 2) rather than
        # surfacing later as a traceback from inside create_app/uvicorn.
        log_level = resolve_level(settings.log_level)
    except ValueError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2

    if not ssl_certfile or not ssl_keyfile:
        log.warning(
            "serving plain HTTP. MP-TVSeries rewrites http:// to https:// (DBOnlineMirrors.cs:136,"
            "166-168), so the plugin will not be able to reach this server until TLS is enabled."
        )

    from .app import create_app

    def load() -> Settings:
        get_settings.cache_clear()
        return settings_with_cli_overrides(args)

    app = create_app(settings, load)
    uvicorn.run(
        app,
        host=host,
        port=port,
        ssl_certfile=ssl_certfile,
        ssl_keyfile=ssl_keyfile,
        loop=event_loop_for(sys.platform),
        # int, so uvicorn cannot re-map a level name differently from resolve_level's.
        log_level=log_level,
        # `log_config=None` is load-bearing, not tidiness. uvicorn's default log_config runs its own
        # logging.config.dictConfig, which keeps our root file handler but gives the `uvicorn` logger
        # propagate=False plus its own console handlers — so startup and every access line go to the
        # terminal and never into the rotating log file. With None, uvicorn logs through root instead.
        log_config=None,
        reload=args.reload,
    )
    return 0


async def _run_check(settings: Settings) -> int:
    """Config + credentials + what the v1 surface will actually publish.

    Ordering is the whole point of this subcommand, and it used to be backwards. `/status` was the first
    upstream call; when it raised (real `/status` answers a bare `"OK"`, not an envelope) everything below
    it — the languages and artwork diagnostics — became unreachable behind a failure that said nothing about
    credentials, which is exactly the question `check` exists to answer.

    So: prove the key through `/login` first, then report upstream health, then diagnose. A failing
    `/status` probe must not abort the run, because it proves nothing either way — measured against the
    real API it answers 200 `"OK"` behind a garbage bearer token.
    """
    print(
        f"config: season_type={settings.season_type} actors={settings.enable_actors} "
        f"banners_in_updates={settings.updates_include_banners}"
    )
    print(f"upstream: {settings.tvdb_v4_base_url}")
    print(f"public base: {settings.public_base_url or '(derived from request)'}")

    if settings.public_base_url and not settings.public_base_url.startswith("https://"):
        print("  WARN public base is not https:// — MP-TVSeries force-upgrades to https and will fail.")

    client = V4Client(settings, TTLCache(max_entries=256))
    try:
        # 1. Credentials, proven by /login. This is the only upstream call that can answer it.
        try:
            auth = await client.verify_credentials()
        except V4Error as exc:
            print(f"FAILED: credentials rejected: {exc}", file=sys.stderr)
            return 1
        expires = auth.get("expires_at") or "?"
        print(f"credentials OK: v4 login succeeded (token valid until {expires})")

        # 2. Upstream health. Reported, never fatal, and never read as evidence about the key.
        status = await client.probe_status()
        detail = status.get("detail")
        print(f"v4 /status probe: {status.get('upstream')}{f' — {detail}' if detail else ''}")
        if status.get("upstream") not in ("success", "answered"):
            print("  NOTE upstream is answering our /login but not /status; expect degraded serving.")

        # 3. Diagnostics. These are the lines that answer "why is languages.xml empty?"
        try:
            payload = await client.get_json("/languages")
            records = payload.get("data") or []
            records = records if isinstance(records, list) else []

            # Same function `languages.xml` itself uses (through publishable_language_rows). This used to
            # re-implement the filter here and the two disagreed: `check` counted a row for every mappable
            # shortCode and printed 11 while the endpoint emitted 10, because it never looked at `id`.
            # Diagnosing an empty languages.xml from a number that is not the one served sends you to the
            # wrong file. It now also prints what upstream's records are actually keyed by, because the
            # measured live table answers `abbreviation` while our fixture says `shortCode`, and those two
            # readings need opposite fixes.
            from .langs import LANGUAGE_CODE_KEYS as _CODE_KEYS
            from .langs import language_record_view

            view = language_record_view(records)
            rows = view.rows
            print(f"v4 languages: {view.record_count} records")
            print(f"languages.xml will publish: {len(rows)} rows (filtered {view.record_count - len(rows)})")
            print(f"  upstream fields seen: {_field_counts(view.payload_field_names)}")
            print(f"  code field names accepted here: {'/'.join(_CODE_KEYS)}")
            print(f"  code fields matched: {_field_counts(view.code_keys_seen) if view.code_keys_seen else 'NONE'}")
            if rows:
                abbreviations = ", ".join(sorted({row[2] for row in rows}))
                print(f"  abbreviations: {abbreviations}")
            else:
                # The states an empty <Languages /> cannot distinguish from outside, named explicitly. The
                # middle one is the defect this output exists to make visible: records arrived, and not one of
                # them carried a field we accept as a code, so "filtered as unmappable" would have been a lie.
                print(f"  NOTE {view.verdict}")
            if view.unmappable_codes:
                sample = ", ".join(view.unmappable_codes[:8])
                print(f"  unmappable codes seen: {sample}{' ...' if len(view.unmappable_codes) > 8 else ''}")
        except V4Error as exc:
            print(f"languages diagnostics FAILED: {exc}", file=sys.stderr)
            return 1

        try:
            types = await client.get_json("/artwork/types")
            print(f"artwork types: {len(types.get('data') or [])}")
        except V4Error as exc:
            # Artwork type ids are resolved at runtime, so this one is worth reporting but it does not
            # make the credentials any less valid.
            print(f"  WARN artwork/types: {exc}", file=sys.stderr)

        return 0
    finally:
        await client.aclose()


def _field_counts(counts: dict[str, int]) -> str:
    """Render a `{name: how_often}` tally for the terminal, sorted so two runs diff cleanly."""
    if not counts:
        return "(none)"
    return ", ".join(f"{key}={count}" for key, count in sorted(counts.items()))


async def _run_probe(settings: Settings, series_id: int, language: str) -> int:
    from .series import SeriesBuilder
    from .zipout import zip_entry_names

    cache = TTLCache(max_entries=512)
    client = V4Client(settings, cache)
    try:
        builder = SeriesBuilder(client, settings)
        bundle = await builder.build_bundle(series_id, language)
        payload = bundle.as_zip()
        names = zip_entry_names(payload)
        print(f"series {series_id} [{language}] -> {len(payload):,} bytes")
        for name in names:
            size = len(bundle.zip_entries()[name])
            print(f"  {name:<20} {size:,} bytes")

        from .updates import UpdatesBuilder

        updates = UpdatesBuilder(client, settings)
        sets = await updates.collect("week")
        document = updates.document(sets)
        print(
            f"updates_week.xml -> {len(document):,} bytes "
            f"(series={len(sets.series)} episodes={len(sets.episodes)} banners={len(sets.banners)}"
            f"{f' degraded={sets.degraded}' if sets.degraded else ''})"
        )
        return 0
    except (V4Error, UpstreamUnavailable) as exc:
        # `UpstreamUnavailable` is caught here too: `probe` is a CLI command, and an upstream failure should
        # print one line and exit 1, not raise through asyncio and print a traceback.
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1
    finally:
        await client.aclose()


def cmd_check(args: argparse.Namespace) -> int:
    return asyncio.run(_run_check(settings_with_cli_overrides(args)))


def cmd_probe(args: argparse.Namespace) -> int:
    settings = settings_with_cli_overrides(args)
    return asyncio.run(_run_probe(settings, args.series_id, args.language))


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        # `check`/`probe` have no create_app() in their path, so logging has to be configured here as
        # well; configure_logging is idempotent, which is what makes it safe for `serve` to run it twice.
        configure_logging(settings_with_cli_overrides(args))
    except ValueError as exc:
        # A bad LOG_LEVEL is a config error, not a crash: report it as one and exit 2.
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    try:
        return int(args.handler(args) or 0)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

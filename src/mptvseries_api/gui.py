"""Settings GUI, served at /. Reads and writes `.env`, then reloads it without a restart."""

from __future__ import annotations

import base64
import os
import platform
import re
import secrets
import shutil
import sys
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, get_args

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import ValidationError

from . import __version__
from .config import Settings
from .logsetup import resolve_level
from .status import check_providers

STATIC = Path(__file__).parent / "static"
ENV_FILE = Path(".env")
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
# Belong to the listening socket, so a reload cannot change them.
NEEDS_RESTART = ("host", "port", "ssl_certfile", "ssl_keyfile")
SECRETS = {"tvdb_api_key", "tvdb_pin", "tmdb_token", "fanart_api_key", "fanart_client_key"}

PAGES: dict[str, dict[str, str]] = {
    "Home": {
        "Metadata provider": "metadata_provider",
    },
    "Server": {
        "Address": "host port public_base_url",
        "Certificates": "ssl_certfile ssl_keyfile",
    },
    "Providers": {
        "TheTVDB": "tvdb_api_key tvdb_pin tvdb_v4_base_url tvdb_artwork_origin",
        "TMDb": "tmdb_token tmdb_base_url tmdb_image_origin",
        "fanart.tv": "fanart_api_key fanart_client_key fanart_base_url",
    },
    "General": {
        "Logging": "log_level log_file log_max_bytes log_backup_count log_to_console",
        "Metadata": "search_limit search_enrich_limit episode_details season_type enable_actors "
        "actors_max_person_lookups max_episode_pages updates_include_banners updates_all_lookback_days "
        "updates_max_lookback_days max_update_pages languages_fallback_url",
        "Connection": "request_timeout retry_max_attempts backoff_initial backoff_max "
        "min_request_interval token_ttl_seconds",
        "Cache": "cache_dir ttl_search ttl_series ttl_episodes ttl_artwork ttl_updates ttl_languages",
    },
}
LOG_LEVELS = ["CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"]
LOG_SIZES_MB = (1, 2, 3, 5, 7, 10)
EDITABLE = {n for page in PAGES.values() for names in page.values() for n in names.split()}


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).lower() if isinstance(value, bool) else str(value)


def _field(name: str, settings: Settings) -> dict[str, Any]:
    annotation = Settings.model_fields[name].annotation
    value = _text(getattr(settings, name))
    options = ["true", "false"] if annotation is bool else [a for a in get_args(annotation) if isinstance(a, str)]
    labels = list(options)
    if name == "log_level":
        value = value.upper()
        options, labels = list(LOG_LEVELS), list(LOG_LEVELS)
    if name == "log_max_bytes":
        options = [str(mb * 1024 * 1024) for mb in LOG_SIZES_MB]
        labels = [f"{mb} MB" for mb in LOG_SIZES_MB]
        # A size set by hand stays selectable, so the page does not misreport it.
        if value not in options:
            options.append(value)
            labels.append(f"{int(value):,} bytes")
    return {
        "name": name,
        "label": name.upper(),
        "value": "" if name in SECRETS else value,
        "is_set": bool(value),
        "secret": name in SECRETS,
        "options": options,
        "labels": labels,
        "from_environment": name.upper() in {k.upper() for k in os.environ},
    }


def _line(key: str, value: str) -> str:
    if "\n" in value or "\r" in value:
        raise ValueError(f"{key}: line breaks are not allowed")
    if re.search(r"""[\s#"']""", value):
        if "'" in value:
            raise ValueError(f"{key}: single quotes are not supported")
        value = f"'{value}'"
    return f"{key}={value}"


def save(changes: dict[str, str], env_file: Path) -> None:
    """Apply `changes` to `env_file`, keeping its comments. Nothing is written if the result is invalid."""
    lines = env_file.read_text(encoding="utf-8").splitlines() if env_file.exists() else []
    for name, value in changes.items():
        if name not in EDITABLE:
            raise ValueError(f"{name} cannot be changed here")
        value = value.strip()
        if name in SECRETS and not value:
            continue
        if name == "port" and value and not (value.isdigit() and 0 < int(value) < 65536):
            raise ValueError("PORT must be a number from 1 to 65535")
        if name in {"ssl_certfile", "ssl_keyfile"} and value and not Path(value).is_file():
            raise ValueError(f"{name.upper()}: file not found: {value}")
        key = name.upper()
        live = [i for i, text in enumerate(lines) if re.match(rf"\s*{key}\s*=", text)]
        found = live or [i for i, text in enumerate(lines) if re.match(rf"\s*#\s*{key}\s*=", text)][:1]
        # A blank value comments the line out, which restores the default.
        new = _line(key, value) if value else f"# {key}="
        for i in found:
            lines[i] = new
        if not found:
            lines.append(new)

    handle, tmp = tempfile.mkstemp(dir=env_file.parent or ".", prefix=".env.")
    os.close(handle)
    try:
        Path(tmp).write_text("\n".join(lines) + "\n", encoding="utf-8")
        resolve_level(Settings(_env_file=tmp).log_level)  # type: ignore[call-arg]
        if env_file.exists():
            shutil.copymode(env_file, tmp)
        os.replace(tmp, env_file)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _errors(exc: ValidationError) -> str:
    return "; ".join(e["msg"].removeprefix("Value error, ") for e in exc.errors())


def build_router(
    started: Settings, current: Callable[[], Settings], reload: Callable[[], Awaitable[Settings]]
) -> APIRouter:
    def restart_needed() -> list[str]:
        return [n.upper() for n in NEEDS_RESTART if getattr(current(), n) != getattr(started, n)]

    def check_header(request: Request) -> None:
        # A custom header cannot be sent cross-site without CORS, which is not enabled.
        if request.headers.get("x-gui") != "1":
            raise HTTPException(403, "Missing X-GUI header")

    async def apply(done: str) -> dict[str, str]:
        try:
            await reload()
        except ValidationError as exc:
            raise HTTPException(422, f"Not applied: {_errors(exc)}") from None
        except (ValueError, OSError) as exc:
            raise HTTPException(422, f"Not applied: {exc}") from None
        waiting = restart_needed()
        if waiting:
            return {"message": f"{done} Restart mptvseries-api to apply {', '.join(waiting)}."}
        return {"message": done}

    def guard(request: Request) -> None:
        password = current().gui_password
        if password:
            scheme, _, token = request.headers.get("authorization", "").partition(" ")
            try:
                given = base64.b64decode(token).decode().partition(":")[2]
            except ValueError:
                given = ""
            if scheme.lower() != "basic" or not secrets.compare_digest(given.encode(), password.encode()):
                raise HTTPException(401, "Password required", {"WWW-Authenticate": 'Basic realm="mptvseries-api"'})
            return
        client = request.client.host if request.client else ""
        # The Host check stops DNS rebinding and a same-machine reverse proxy from passing as local.
        if client not in LOOPBACK or request.url.hostname not in LOOPBACK:
            raise HTTPException(403, "Open this from the server itself, or set GUI_PASSWORD in .env.")

    router = APIRouter(dependencies=[Depends(guard)], include_in_schema=False)

    def logo_path(name: str) -> Path | None:
        candidates = [STATIC / "logos" / f"{name}{ext}" for ext in (".svg", ".png")]
        return next((p for p in candidates if p.is_file()), None)

    @router.get("/", response_class=HTMLResponse)
    def page() -> str:
        return (STATIC / "gui.html").read_text(encoding="utf-8")

    @router.get("/gui")
    def old_address() -> RedirectResponse:
        return RedirectResponse("/")

    @router.get("/gui/config")
    def config() -> dict[str, Any]:
        try:
            saved = Settings()
        except ValidationError:
            saved = current()
        return {
            "pages": {
                page: {title: [_field(n, saved) for n in names.split()] for title, names in sections.items()}
                for page, sections in PAGES.items()
            },
            "logos": [n for n in ("tvdb", "tmdb", "fanart") if logo_path(n)],
            "build": {
                "Version": __version__,
                "Python": sys.version.split()[0],
                "System": platform.platform(),
                "Settings file": str(ENV_FILE.resolve()),
            },
        }

    @router.get("/gui/status")
    async def status() -> dict[str, Any]:
        return {"providers": await check_providers(current()), "restart_needed": restart_needed()}

    @router.post("/gui/config")
    async def update(changes: dict[str, str], request: Request) -> dict[str, str]:
        check_header(request)
        try:
            save(changes, ENV_FILE)
        except ValidationError as exc:
            raise HTTPException(422, _errors(exc)) from None
        except (ValueError, OSError) as exc:
            raise HTTPException(422, str(exc)) from None
        return await apply("Saved and applied.")

    @router.post("/gui/reload")
    async def reload_now(request: Request) -> dict[str, str]:
        check_header(request)
        return await apply("Settings reloaded.")

    @router.get("/gui/favicon.svg")
    def favicon() -> FileResponse:
        return FileResponse(STATIC / "favicon.svg", media_type="image/svg+xml")

    @router.get("/gui/banner.svg")
    def banner() -> FileResponse:
        return FileResponse(STATIC / "banner.svg", media_type="image/svg+xml")

    @router.get("/gui/logo/{name}")
    def logo(name: str) -> FileResponse:
        path = logo_path(name) if name in {"tvdb", "tmdb", "fanart"} else None
        if path is None:
            raise HTTPException(404, "No logo")
        return FileResponse(path)

    return router

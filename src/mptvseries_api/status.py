"""Is the configured metadata provider working? One live, authenticated request per service."""

from __future__ import annotations

from typing import Any

import httpx

from .cache import TTLCache
from .config import Settings
from .v4client import V4Client, V4Error

_TIMEOUT = 10.0
# fanart.tv has no "test my key" endpoint, so ask for a show it certainly knows (Game of Thrones).
_FANART_PROBE_ID = 121361


def _result(name: str, state: str, detail: str) -> dict[str, str]:
    return {"name": name, "state": state, "detail": detail}


async def _tvdb(settings: Settings) -> dict[str, str]:
    quick = settings.model_copy(update={"retry_max_attempts": 1, "request_timeout": _TIMEOUT})
    client = V4Client(quick, TTLCache(max_entries=1))
    try:
        await client.verify_credentials()
    except V4Error as exc:
        return _result("TheTVDB", "failed", str(exc))
    finally:
        await client.aclose()
    return _result("TheTVDB", "ok", "API key accepted.")


async def _get(name: str, url: str, headers: dict[str, str], accepted: set[int], good: str) -> dict[str, str]:
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            response = await client.get(url, headers=headers)
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
        return _result(name, "failed", f"Could not connect: {exc or type(exc).__name__}")
    if response.status_code in accepted:
        return _result(name, "ok", good)
    if response.status_code in (401, 403):
        return _result(name, "failed", f"Key rejected (HTTP {response.status_code}).")
    return _result(name, "failed", f"Unexpected answer (HTTP {response.status_code}).")


async def check_providers(settings: Settings) -> list[dict[str, Any]]:
    """The active provider, plus fanart.tv when TMDb is in use."""
    if settings.metadata_provider == "tvdb":
        return [await _tvdb(settings)]

    agent = {"User-Agent": settings.user_agent}
    results = [
        await _get(
            "TMDb",
            f"{settings.tmdb_base_url.rstrip('/')}/authentication",
            {**agent, "Authorization": f"Bearer {settings.tmdb_token}"},
            {200},
            "Token accepted.",
        )
    ]
    if not settings.fanart_api_key:
        results.append(_result("fanart.tv", "off", "No API key, so there are no series banners."))
        return results
    headers = {**agent, "api-key": settings.fanart_api_key}
    if settings.fanart_client_key:
        headers["client-key"] = settings.fanart_client_key
    url = f"{settings.fanart_base_url.rstrip('/')}/tv/{_FANART_PROBE_ID}"
    results.append(await _get("fanart.tv", url, headers, {200, 404}, "API key accepted."))
    return results

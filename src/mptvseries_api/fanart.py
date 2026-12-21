"""fanart.tv series banners. Looked up by TVDB series id; a failure never breaks a bundle.

Check a key and a show:  python -m mptvseries_api.fanart <tvdb_id> [language]
"""

from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any
from urllib.parse import urlsplit

import httpx

from .cache import TTLCache
from .config import Settings, get_settings

log = logging.getLogger("mptvseries_api.fanart")

ASSET_HOST = "assets.fanart.tv"


class FanartClient:
    def __init__(self, settings: Settings, cache: TTLCache) -> None:
        self.settings = settings
        self.cache = cache
        headers = {"api-key": settings.fanart_api_key or "", "User-Agent": settings.user_agent}
        if settings.fanart_client_key:
            headers["client-key"] = settings.fanart_client_key
        self.http = httpx.AsyncClient(
            base_url=settings.fanart_base_url.rstrip("/"),
            headers=headers,
            timeout=settings.request_timeout,
        )

    async def aclose(self) -> None:
        await self.http.aclose()

    async def banners(self, tvdb_id: int, language: str) -> list[dict[str, Any]]:
        """Banners in the requested language, then English, then textless; most liked first."""
        key = f"fanart:{tvdb_id}"
        items = self.cache.get(key)
        if items is None:
            try:
                response = await self.http.get(f"/tv/{tvdb_id}")
                if response.status_code == 404:
                    items = []
                else:
                    response.raise_for_status()
                    items = response.json().get("tvbanner") or []
            except (httpx.HTTPError, ValueError, AttributeError) as exc:
                log.warning("fanart.tv lookup failed for %s: %s", tvdb_id, exc)
                return []
            self.cache.set(key, items, self.settings.ttl_artwork)

        order = {language: 0, "en": 1, "00": 2, "": 2}
        ranked = []
        for item in items:
            url = urlsplit(str(item.get("url") or ""))
            lang = str(item.get("lang") or "")
            if url.hostname != ASSET_HOST or lang not in order:
                continue
            try:
                likes = int(item.get("likes") or 0)
                banner_id = int(item.get("id") or 0)
            except ValueError:
                continue
            # "series" in the path is what marks it as the series banner for series.xml.
            path = f"fanart/series/{url.path.lstrip('/')}"
            ranked.append((order[lang], -likes, {"id": banner_id, "path": path, "likes": likes, "lang": lang}))
        return [record for _, _, record in sorted(ranked, key=lambda r: r[:2])]


async def _main(tvdb_id: int, language: str) -> None:
    settings = get_settings()
    if not settings.fanart_api_key:
        sys.exit("FANART_API_KEY is not set")
    logging.basicConfig()
    client = FanartClient(settings, TTLCache())
    try:
        found = await client.banners(tvdb_id, language)
    finally:
        await client.aclose()
    print(f"{len(found)} banner(s) for TVDB id {tvdb_id}")
    for banner in found:
        print(f"  [{banner['lang']}] likes={banner['likes']} {banner['path']}")


if __name__ == "__main__":
    asyncio.run(_main(int(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else "en"))

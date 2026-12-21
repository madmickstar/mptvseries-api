"""TMDb provider.

The builders subclass the TVDB ones and hand back v4-shaped dicts, so the XML documents the
plugin parses are produced by the same code for both providers.

IDs: the plugin only knows TVDB series ids. Real ids are resolved via /find; shows TMDb has no
TVDB link for are published as SYNTHETIC_OFFSET + tmdb_id. Episode ids are always synthetic.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from .cache import TTLCache
from .config import UPDATE_WINDOWS, Settings
from .errors import UpstreamUnavailable
from .fanart import FanartClient
from .langs import iso3_code, legacy_code
from .mapping import aliases_text, sort_name
from .search import SearchOutcome
from .series import SeriesBuilder
from .updates import UpdatesBuilder, UpdateSets
from .v4client import V4Error, V4NotFound
from .xmlout import child, element, to_bytes

log = logging.getLogger("mptvseries_api.tmdb")

SYNTHETIC_OFFSET = 900_000_000  # far above real TVDB ids, still inside .NET int32
APPEND_LIMIT = 20

NOTICE = "This product uses TMDB and the TMDB APIs but is not endorsed, certified, or otherwise approved by TMDB."

# TVDB v1 language ids, which the plugin's language table is keyed on.
LANGUAGES: tuple[tuple[int, str, str], ...] = (
    (7, "English", "en"),
    (8, "svenska", "sv"),
    (9, "norsk", "no"),
    (10, "dansk", "da"),
    (11, "suomi", "fi"),
    (13, "Nederlands", "nl"),
    (14, "Deutsch", "de"),
    (15, "italiano", "it"),
    (16, "español", "es"),
    (17, "français", "fr"),
    (18, "polski", "pl"),
    (19, "magyar", "hu"),
    (20, "ελληνικά", "el"),
    (21, "Türkçe", "tr"),
    (22, "русский", "ru"),
    (24, "עברית", "he"),
    (25, "日本語", "ja"),
    (26, "português", "pt"),
    (27, "中文", "zh"),
    (28, "čeština", "cs"),
    (30, "slovenščina", "sl"),
    (31, "hrvatski", "hr"),
    (32, "한국어", "ko"),
)

_STATUS = {"Returning Series": "Continuing", "Canceled": "Canceled", "Ended": "Ended"}
_TYPES = {1: "banner", 2: "Poster", 3: "Background", 7: "seasonposter"}


def _image(kind: str, size: str, path: str | None) -> str:
    """`/abc.jpg` -> `tmdb/poster/w500/abc.jpg`. The kind is in the path for _banner_path_pool."""
    return f"tmdb/{kind}/{size}/{path.lstrip('/')}" if path else ""


class TmdbClient:
    def __init__(self, settings: Settings, cache: TTLCache) -> None:
        self.cache = cache
        self.settings = settings
        self.http = httpx.AsyncClient(
            base_url=settings.tmdb_base_url.rstrip("/"),
            headers={
                "Authorization": f"Bearer {settings.tmdb_token}",
                "User-Agent": settings.user_agent,
            },
            timeout=settings.request_timeout,
        )
        self._ids_path = Path(settings.cache_dir) / "tmdb_ids.json"
        self.ids: dict[int, int] = {}
        try:
            self.ids = {int(k): int(v) for k, v in json.loads(self._ids_path.read_text()).items()}
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            log.warning("ignoring unreadable id map %s: %s", self._ids_path, exc)

    async def aclose(self) -> None:
        await self.http.aclose()

    async def get(self, path: str, params: dict[str, Any] | None = None, ttl: float = 0) -> dict[str, Any]:
        key = f"tmdb:{path}:{sorted((params or {}).items())}"
        cached = self.cache.get(key)
        if cached is not None:
            return cached
        for attempt in range(self.settings.retry_max_attempts):
            try:
                response = await self.http.get(path, params=params)
            except httpx.HTTPError as exc:
                raise V4Error(f"TMDb request failed: {exc}") from exc
            if response.status_code != 429 or attempt + 1 == self.settings.retry_max_attempts:
                break
            await asyncio.sleep(min(self.settings.backoff_initial * 2**attempt, self.settings.backoff_max))
        if response.status_code == 404:
            raise V4NotFound(f"TMDb: {path} not found")
        if response.status_code != 200:
            raise V4Error(f"TMDb {path} answered {response.status_code}", status=response.status_code)
        try:
            data = response.json()
        except ValueError as exc:
            raise V4Error(f"TMDb {path} answered non-JSON") from exc
        self.cache.set(key, data, ttl)
        return data

    def remember(self, tvdb_id: int, tmdb_id: int) -> None:
        if self.ids.get(tvdb_id) == tmdb_id:
            return
        self.ids[tvdb_id] = tmdb_id
        try:
            self._ids_path.parent.mkdir(parents=True, exist_ok=True)
            temp = self._ids_path.with_suffix(".tmp")
            temp.write_text(json.dumps(self.ids))
            os.replace(temp, self._ids_path)
        except OSError as exc:
            log.warning("could not save id map: %s", exc)

    async def resolve(self, series_id: int) -> int:
        if series_id >= SYNTHETIC_OFFSET:
            return series_id - SYNTHETIC_OFFSET
        if series_id in self.ids:
            return self.ids[series_id]
        found = await self.get(f"/find/{series_id}", {"external_source": "tvdb_id"})
        results = found.get("tv_results") or []
        if not results:
            raise V4NotFound(f"TMDb has no series for TVDB id {series_id}")
        self.remember(series_id, results[0]["id"])
        return results[0]["id"]


class TmdbSeriesBuilder(SeriesBuilder):
    def __init__(self, client: TmdbClient, settings: Settings, fanart: FanartClient | None = None) -> None:
        self.fanart = fanart
        self.tmdb = client
        self.settings = settings
        self.client = client  # type: ignore[assignment]  # base class only uses .cache

    async def _details(self, series_id: int, language: str) -> dict[str, Any]:
        tmdb_id = await self.tmdb.resolve(series_id)
        return await self.tmdb.get(
            f"/tv/{tmdb_id}",
            {"language": language, "append_to_response": "external_ids,content_ratings,aggregate_credits"},
            ttl=self.settings.ttl_series,
        )

    async def _banners(self, series_id: int, language: str) -> list[dict[str, Any]]:
        if self.fanart is None or series_id >= SYNTHETIC_OFFSET:
            return []
        return await self.fanart.banners(series_id, language)

    async def series_extended(self, series_id: int) -> dict[str, Any]:
        data = await self._details(series_id, "en")
        network = (data.get("networks") or [{}])[0]
        external = data.get("external_ids") or {}
        ratings = sorted(
            (data.get("content_ratings") or {}).get("results") or [],
            key=lambda r: r.get("iso_3166_1") != "US",
        )
        characters = [
            {
                "id": person.get("id"),
                "personName": person.get("name"),
                "name": ((person.get("roles") or [{}])[0]).get("character"),
                "image": _image("profile", "w185", person.get("profile_path")),
            }
            for person in (data.get("aggregate_credits") or {}).get("cast") or []
        ]
        artworks = [
            {"image": _image("poster", "w500", data.get("poster_path"))},
            {"image": _image("background", "original", data.get("backdrop_path"))},
        ]
        artworks += [{"image": b["path"]} for b in (await self._banners(series_id, "en"))[:1]]
        return {
            "id": series_id,
            "name": data.get("name"),
            "overview": data.get("overview"),
            "status": _STATUS.get(data.get("status") or "", data.get("status")),
            "genres": data.get("genres"),
            "firstAired": data.get("first_air_date"),
            "averageRuntime": (data.get("episode_run_time") or [None])[0],
            "originalNetwork": {"id": network.get("id"), "name": network.get("name")},
            "remoteIds": [{"sourceName": "imdb", "id": external.get("imdb_id")}],
            "contentRatings": [{"rating": r.get("rating")} for r in ratings],
            "characters": characters,
            "seasons": [{"id": s.get("id"), "number": s.get("season_number")} for s in data.get("seasons") or []],
            "artworks": artworks,
        }

    async def series_translation(self, series_id: int, iso3: str) -> dict[str, Any]:
        return await self._details(series_id, legacy_code(iso3, fallback="en") or "en")

    async def _raw_episodes(self, series_id: int, language: str) -> list[dict[str, Any]]:
        tmdb_id = await self.tmdb.resolve(series_id)
        details = await self._details(series_id, language)
        numbers = [s["season_number"] for s in details.get("seasons") or [] if "season_number" in s]
        episodes: list[dict[str, Any]] = []
        for start in range(0, len(numbers), APPEND_LIMIT):
            chunk = numbers[start : start + APPEND_LIMIT]
            page = await self.tmdb.get(
                f"/tv/{tmdb_id}",
                {"language": language, "append_to_response": ",".join(f"season/{n}" for n in chunk)},
                ttl=self.settings.ttl_episodes,
            )
            for number in chunk:
                episodes.extend((page.get(f"season/{number}") or {}).get("episodes") or [])
        return episodes

    async def episodes(self, series_id: int, iso3: str | None) -> list[dict[str, Any]]:
        language = legacy_code(iso3 or "eng", fallback="en") or "en"
        raw = await self._raw_episodes(series_id, language)
        english = {}
        if language != "en":
            english = {e["id"]: e for e in await self._raw_episodes(series_id, "en")}
        result = []
        for episode in raw:
            fallback = english.get(episode.get("id"), {})
            crew = episode.get("crew") or []
            result.append(
                {
                    "id": SYNTHETIC_OFFSET + episode["id"],
                    "number": episode.get("episode_number"),
                    "seasonNumber": episode.get("season_number"),
                    "name": episode.get("name") or fallback.get("name"),
                    "overview": episode.get("overview") or fallback.get("overview"),
                    "aired": episode.get("air_date"),
                    "runtime": episode.get("runtime"),
                    "image": _image("still", "w300", episode.get("still_path")),
                    "_details": {
                        "director": "|".join(c["name"] for c in crew if c.get("job") == "Director"),
                        "writer": "|".join(c["name"] for c in crew if c.get("department") == "Writing"),
                        "guestStars": "|".join(g["name"] for g in episode.get("guest_stars") or []),
                    },
                }
            )
        return result

    async def artworks(self, series_id: int, iso3: str | None) -> list[dict[str, Any]]:
        language = legacy_code(iso3 or "eng", fallback="en") or "en"
        tmdb_id = await self.tmdb.resolve(series_id)
        images = await self.tmdb.get(
            f"/tv/{tmdb_id}/images",
            {"include_image_language": ",".join(dict.fromkeys([language, "en", "null"]))},
            ttl=self.settings.ttl_artwork,
        )
        records: list[dict[str, Any]] = []
        for key, type_id, kind, full, thumb in (
            ("posters", 2, "poster", "w500", "w185"),
            ("backdrops", 3, "background", "original", "w300"),
        ):
            for item in images.get(key) or []:
                code = item.get("iso_639_1")
                records.append(
                    {
                        "id": len(records) + 1,
                        "type": type_id,
                        "image": _image(kind, full, item.get("file_path")),
                        "thumbnail": _image(kind, thumb, item.get("file_path")),
                        "language": iso3_code(code) if code else None,
                        "width": item.get("width"),
                        "height": item.get("height"),
                        "score": item.get("vote_average"),
                    }
                )
        details = await self._details(series_id, language)
        for season in details.get("seasons") or []:
            path = season.get("poster_path")
            if path:
                records.append(
                    {
                        "id": len(records) + 1,
                        "type": 7,
                        "seasonId": season.get("id"),
                        "image": _image("poster", "w500", path),
                        "thumbnail": _image("poster", "w185", path),
                        "width": 500,
                        "height": 750,
                    }
                )
        for banner in await self._banners(series_id, language):
            records.append(
                {
                    "id": banner["id"],
                    "type": 1,
                    "image": banner["path"],
                    "thumbnail": banner["path"],
                    "language": iso3_code(banner["lang"]) if banner["lang"] not in ("", "00") else None,
                    "width": 1000,
                    "height": 185,
                    "score": min(banner["likes"], 10),
                }
            )
        return records

    async def artwork_types(self) -> dict[int, str]:
        return _TYPES

    async def warm_people(self, extended: dict[str, Any]) -> None:
        return None  # TMDb credits already carry names


class TmdbSearch:
    def __init__(self, client: TmdbClient, settings: Settings) -> None:
        self.client = client
        self.settings = settings

    async def search_xml(self, series_name: str, language: str) -> SearchOutcome:
        root = element(None, "Series")
        outcome = SearchOutcome(document=b"")
        try:
            data = await self.client.get(
                "/search/tv", {"query": series_name, "language": language}, ttl=self.settings.ttl_search
            )
            hits = (data.get("results") or [])[: self.settings.search_limit]
            outcome.hits = len(hits)
            for index, hit in enumerate(hits):
                # Past the enrich limit we would publish an id that could differ from the one
                # already in the user's library, so those hits are left out.
                if index >= max(1, self.settings.search_enrich_limit):
                    break
                external = await self.client.get(f"/tv/{hit['id']}/external_ids", ttl=self.settings.ttl_series)
                series_id = external.get("tvdb_id") or SYNTHETIC_OFFSET + hit["id"]
                self.client.remember(series_id, hit["id"])
                record = child(root, "Series")
                name = hit.get("name") or hit.get("original_name") or ""
                child(record, "seriesid", series_id)
                child(record, "id", series_id)
                child(record, "SeriesName", name)
                child(record, "SortName", sort_name(name))
                child(record, "AliasNames", aliases_text([hit.get("original_name")]))
                child(record, "language", language)
                child(record, "Overview", hit.get("overview") or "")
                child(record, "FirstAired", hit.get("first_air_date") or "")
                child(record, "IMDB_ID", external.get("imdb_id") or "")
                poster = _image("poster", "w500", hit.get("poster_path"))
                if poster:
                    child(record, "poster", poster)
        except V4NotFound:
            raise
        except V4Error as exc:
            raise UpstreamUnavailable(f"TMDb search failed: {exc}", status=exc.status) from exc
        outcome.published = len(root)
        outcome.document = to_bytes(root)
        return outcome


class TmdbUpdatesBuilder(UpdatesBuilder):
    """Series-level updates only, and only for series this proxy has already mapped."""

    def __init__(self, client: TmdbClient, settings: Settings) -> None:
        self.tmdb = client
        self.settings = settings
        self.client = client  # type: ignore[assignment]  # keeps the base class attribute populated

    async def collect(self, update_type: str) -> UpdateSets:
        now = int(time.time())
        lookback = UPDATE_WINDOWS.get(update_type, 0) or self.settings.updates_all_lookback_days * 86400
        days = lookback // 86400
        sets = UpdateSets(stamp=now, since=now - lookback, lookback_days=days)
        known = {tmdb_id: tvdb_id for tvdb_id, tmdb_id in self.tmdb.ids.items()}
        if not known:
            return sets
        step = 1 if days <= 31 else 14  # TMDb allows at most 14 days per query
        today = datetime.now(timezone.utc).date()
        start: date = today - timedelta(days=days)
        try:
            while start <= today:
                end = min(start + timedelta(days=step), today)
                stamp = min(
                    now, int(datetime(end.year, end.month, end.day, 23, 59, 59, tzinfo=timezone.utc).timestamp())
                )
                page, total = 1, 1
                while page <= min(total, self.settings.max_update_pages):
                    data = await self.tmdb.get(
                        "/tv/changes",
                        {"start_date": start.isoformat(), "end_date": end.isoformat(), "page": page},
                        ttl=self.settings.ttl_updates,
                    )
                    total = data.get("total_pages") or 1
                    for item in data.get("results") or []:
                        tvdb_id = known.get(item.get("id"))
                        if tvdb_id is not None:
                            sets.series[tvdb_id] = max(stamp, sets.series.get(tvdb_id, 0))
                    page += 1
                if total > self.settings.max_update_pages:
                    sets.degraded.append("tmdb_changes_truncated")
                start = end + timedelta(days=1)
        except V4Error as exc:
            raise UpstreamUnavailable(f"TMDb changes failed: {exc}", status=exc.status) from exc
        return sets

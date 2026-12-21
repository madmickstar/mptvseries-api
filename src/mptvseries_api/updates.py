"""`updates/updates_{day|week|month|all}.zip` emulation.

Legacy shape (OnlineAPI.cs:22,250-254 → Format.Zip with aLanguageId="updates_{type}" and
seriesIDIfZip=-1):

    <Data time="1710000000">        <- attribute, read as updates.Attributes["time"].Value
      <Series><id>7880</id><time>…</time></Series>
      <Episode><id>123456</id><time>…</time></Episode>
      <Banner type="season"><Series>7880</Series><time>…</time></Banner>
    </Data>

The zip must contain an entry named exactly `updates_{type}.xml` — that string is the key the
plugin looks up in the decompressed archive (OnlineAPI.cs:457,468-471), and it is also the name it
uses for its own cache file. An entry called `updates.xml` returns null and silently falls back
to the .xml route.

TRAP (found in GetUpdates.cs, worth stating loudly): series and episode ids are collected with
`Dictionary.Add(...)`:

    this.series.Add(node.SelectSingleNode("id").InnerText, time);      // :145
    this.episodes.Add(node.SelectSingleNode("id").InnerText, time);    // :153

`Add` throws on a duplicate key, and the GetUpdates constructor has no try/catch around it — so
emitting the same series id twice aborts the whole update pass. (Banner/fanart use TryGetValue
and are safe.) We therefore dedupe by id and keep the newest timestamp. v4 happily returns
several updates for one record, so this is not a theoretical concern.

Timestamp semantics: each `<time>` is compared against the plugin's cache-file mtimes
(`file.LastWriteTime <= series.Value` → invalidate), so we must publish v4's real change time,
not "now", or the plugin would either miss updates or churn its entire cache. The root `time`
attribute is different — it becomes DBOption.cUpdateTimeStamp and only drives which window
(day/week/month) is requested next run (OnlineParse.cs:547-548,920-931), so a fresh stamp there
is correct even when the record list is served from cache.

Deleted records (methodInt == 3) are dropped: MP-TVSeries has no delete path, and publishing a
dead id makes it re-download forever.
"""

from __future__ import annotations

import logging
import time as time_module
from dataclasses import dataclass, field
from typing import Any

from .config import ALL_SINCE_FLOOR, UPDATE_WINDOWS, Settings
from .errors import UpstreamUnavailable
from .v4client import V4Client, V4Error
from .xmlout import child, element, to_bytes
from .zipout import build_zip

log = logging.getLogger("mptvseries_api.updates")

METHOD_CREATE = 1
METHOD_UPDATE = 2
METHOD_DELETE = 3

BANNER_TYPES = ("series", "season", "poster", "fanart")


@dataclass(slots=True)
class UpdateSets:
    """Deduped, delete-filtered update records keyed by the id the plugin indexes on."""

    stamp: int
    #: The `since` epoch actually sent upstream, and the window that produced it. Carried on the sets because
    #: the route's diagnostic header has to describe the request that produced these records: when upstream
    #: answers 400 there is no way to tell "our window is out of bounds" from "upstream is broken" without seeing
    #: what we asked for. Measured 2026-10-27: a `since` older than three months answers 400 `InvalidValueType`.
    since: int = 0
    lookback_days: int = 0
    #: True when the configured lookback exceeded `updates_max_lookback_days` and was pulled back inside
    #: upstream's bounds before the call. Reported rather than hidden: a silently clamped window is a feed
    #: shorter than the operator asked for with nothing saying so.
    clamped: bool = False
    series: dict[int, int] = field(default_factory=dict)
    episodes: dict[int, int] = field(default_factory=dict)
    banners: dict[tuple[str, int], int] = field(default_factory=dict)
    #: Upstream fetches that failed but were survivable — today only the opt-in artwork walk. Named here so
    #: the response header can say "this feed is short AND why", instead of a log line nobody reads.
    degraded: list[str] = field(default_factory=list)

    def is_empty(self) -> bool:
        return not self.series and not self.episodes and not self.banners


class UpdatesBuilder:
    def __init__(self, client: V4Client, settings: Settings) -> None:
        self.client = client
        self.settings = settings

    # ------------------------------------------------------------------ public
    async def build_zip(self, update_type: str) -> tuple[bytes, int]:
        # `zip_for` reports the uncompressed document length alongside the archive, which is what the caller
        # logs; re-measuring it here would be a second source for one number.
        return self.zip_for(update_type, await self.build_xml(update_type))

    async def build_xml(self, update_type: str) -> bytes:
        return self.document(await self.collect(update_type))

    def document(self, sets: UpdateSets) -> bytes:
        """Serialise already-collected sets. Public because the route needs the sets too.

        `app.py` reads the record counts out of the same `UpdateSets` it serialises, so the diagnostic header and
        the body cannot describe two different upstream reads — the failure mode this project keeps hitting is a
        diagnostic that disagrees with the thing it describes.
        """
        return self._document(sets)

    def zip_for(self, update_type: str, document: bytes) -> tuple[bytes, int]:
        """Wrap an already-collected document in the archive the plugin expects.

        Split out so a route can collect once and reuse both the counts (for the diagnostic header) and the
        bytes. The entry name is the load-bearing part: `updates_{type}.xml` verbatim, because OnlineAPI.cs:457
        builds `aLanguageId + ".xml"` and :468 looks that key up — an entry called `updates.xml` returns null
        and silently falls back to the .xml route.
        """
        entry_name = f"updates_{update_type}.xml"
        return build_zip({entry_name: document}), len(document)

    async def collect(self, update_type: str) -> UpdateSets:
        window = UPDATE_WINDOWS.get(update_type, 0)
        now = int(time_module.time())
        # v1 `all` means literally everything ever changed. Serving that would invalidate the
        # plugin's entire local cache on every run and stream the whole history through pagination,
        # so the `all` window is replaced by a bounded lookback. max() also keeps `since` off 0,
        # which v4 rejects as an invalid param, and is inert for day/week/month (those land far
        # above the floor).
        lookback = window or self.settings.updates_all_lookback_days * 86400

        # Upstream bounds `since` itself. Measured 2026-10-27 against a real key: a `since` 90 days back answers
        # HTTP 400 {"status":"failure","message":"InvalidValueType: since greater than 3 months ago"} for both
        # type=series and type=episodes, while the month/week/day windows answer 200. The default lookback used
        # to be 90 days — outside the window upstream accepts — so `updates_all` was a guaranteed 400: an error
        # document for the plugin and a failing endpoint for the harness. Clamping here, not merely lowering the
        # default, keeps a stale `.env` from re-creating the defect: the request we send is always inside bounds,
        # and `clamped=True` says a shorter window than configured was used.
        ceiling = self.settings.updates_max_lookback_days * 86400
        clamped = lookback > ceiling
        if clamped:
            log.warning(
                "updates_%s: lookback %d day(s) is outside upstream's window; asking for %d day(s) instead",
                update_type,
                self.settings.updates_all_lookback_days,
                self.settings.updates_max_lookback_days,
            )
            lookback = ceiling

        since = max(ALL_SINCE_FLOOR, now - lookback)
        lookback_days = max(1, (now - since) // 86400)

        cache_key = f"updates:{update_type}:{since // max(60, self.settings.ttl_updates)}"
        cached = self.client.cache.get(cache_key)
        if isinstance(cached, UpdateSets):
            # Re-stamp the root `time` so the plugin's own "how long since last update" maths
            # stays honest even when the record set is served from cache.
            return UpdateSets(stamp=now, series=cached.series, episodes=cached.episodes, banners=cached.banners)

        sets = UpdateSets(stamp=now, since=since, lookback_days=lookback_days, clamped=clamped)

        # A failure here is raised, not swallowed. `Dictionary.Add` semantics make the update feed all-or-
        # nothing for the plugin (GetUpdates.cs:145,153), and an empty feed at HTTP 200 is indistinguishable
        # from "nothing changed in this window" — which is exactly what Windows check T49 could not resolve:
        #   "legitimately empty (nothing changed in the window) OR upstream /updates failed - check the log"
        # The plugin's own fallback for a *failed* fetch is deliberate and safe: OnlineAPI.cs:541 throws on a
        # non-2xx, RetrieveData returns null (:548-557), Generic then returns null (:514) and GetUpdates logs
        # "Failed to get updates from 'zip' file, trying 'xml'..." (:49) before retrying the .xml form (:50)
        # and, if that fails too, falling back to a locally-derived 12h window (:55-92). A 502 therefore buys
        # the plugin its documented recovery path; a 200-with-nothing silently skips it.
        await self._merge_type("series", since, sets.series, update_type)
        await self._merge_type("episodes", since, sets.episodes, update_type)

        if self.settings.updates_include_banners:
            await self._merge_banners(since, sets.banners, sets.degraded)

        self.client.cache.set(cache_key, sets, self.settings.ttl_updates)
        return sets

    # ----------------------------------------------------------------- upstream
    async def _merge_type(self, entity_type: str, since: int, target: dict[int, int], update_type: str) -> None:
        try:
            async for record in self.client.paginate(
                "/updates",
                params={"since": since, "type": entity_type},
                max_pages=self.settings.max_update_pages,
            ):
                if not isinstance(record, dict):
                    continue
                if record.get("methodInt") == METHOD_DELETE:
                    continue
                record_id = _int(record.get("recordId"))
                stamp = _int(record.get("timeStamp"))
                if record_id is None or stamp is None:
                    continue
                # v4's `type` filter is advisory in places; keep only what we asked for.
                kind = str(record.get("entityType") or record.get("recordType") or "").lower()
                if kind and kind not in (entity_type, entity_type.rstrip("s"), f"{entity_type}s"):
                    continue
                _keep_latest(target, record_id, stamp)
        except V4Error as exc:
            # Used to be this same log line and nothing else, which is how an upstream failure became a 200
            # with an empty feed. The message is kept (it is still the operator's detail) and now travels in
            # the response as well as the log.
            log.warning("updates fetch failed for type=%s: %s", entity_type, exc)
            raise UpstreamUnavailable(
                f"updates_{update_type} could not be built: v4 /updates (type={entity_type}) failed: {exc}",
                status=exc.status,
            ) from exc

    async def _merge_banners(self, since: int, target: dict[tuple[str, int], int], degraded: list[str]) -> None:
        """Artwork updates carry no banner subtype and often no seriesId.

        v4's EntityUpdate documents `seriesId` as "only present for episodes records"
        (v4-swagger.yml:2810), so attributing an artwork update to a series' banners.xml needs a
        per-record /artwork/{id} lookup. That is why updates_include_banners defaults to False and
        banner freshness is instead handled by our artwork cache TTL.
        """
        pending: list[tuple[int, int]] = []
        try:
            async for record in self.client.paginate(
                "/updates",
                params={"since": since, "type": "artwork"},
                max_pages=self.settings.max_update_pages,
            ):
                if not isinstance(record, dict) or record.get("methodInt") == METHOD_DELETE:
                    continue
                artwork_id = _int(record.get("recordId"))
                stamp = _int(record.get("timeStamp"))
                if artwork_id is None or stamp is None:
                    continue
                series_id = _int(record.get("seriesId"))
                if series_id is not None:
                    _keep_latest(target, ("series", series_id), stamp)
                else:
                    pending.append((artwork_id, stamp))
        except V4Error as exc:
            # Survivable on purpose, and recorded as survivable rather than hidden. Banner freshness in the
            # updates feed is opt-in (`updates_include_banners`, default False) because v4 artwork updates
            # carry no subtype and usually no seriesId; losing them must not invalidate a series/episode feed
            # that arrived intact. It must also not look like a clean window: `degraded` reaches the response
            # header, so "this run had no banner updates" and "we could not ask" stay distinguishable.
            log.warning("artwork updates fetch failed: %s", exc)
            degraded.append("artwork_updates")
            return

        for artwork_id, stamp in pending[: self.settings.max_update_pages * 50]:
            series_id = await self._series_for_artwork(artwork_id)
            if series_id is not None:
                _keep_latest(target, ("series", series_id), stamp)

    async def _series_for_artwork(self, artwork_id: int) -> int | None:
        cache_key = f"artwork:{artwork_id}:series"
        cached = self.client.cache.get(cache_key)
        if cached is not None:
            return cached if isinstance(cached, int) else None
        try:
            payload = await self.client.get_json(f"/artwork/{artwork_id}/extended")
        except V4Error:
            return None
        data = payload.get("data") or {}
        series_id = _int(data.get("seriesId")) if isinstance(data, dict) else None
        if series_id is not None:
            self.client.cache.set(cache_key, series_id, self.settings.ttl_artwork)
        return series_id

    # -------------------------------------------------------------- serialising
    def _document(self, sets: UpdateSets) -> bytes:
        # `time` is an attribute the plugin reads unguarded: GetUpdates.cs:138 does
        # `updates.Attributes["time"].Value` and throws on a null attribute, so this element can never be
        # emitted without it.
        root = element(None, "Data", attrib={"time": sets.stamp})

        for series_id, stamp in sorted(sets.series.items()):
            record = child(root, "Series")
            child(record, "id", series_id)
            child(record, "time", stamp)

        for episode_id, stamp in sorted(sets.episodes.items()):
            record = child(root, "Episode")
            child(record, "id", episode_id)
            child(record, "time", stamp)

        # `type` is an ATTRIBUTE (GetUpdates.cs selects /Data/Banner[type='season']); the series
        # id lives in a <Series> child element. Inverting those two yields an empty update feed.
        for (banner_type, series_id), stamp in sorted(sets.banners.items()):
            record = child(root, "Banner", attrib={"type": banner_type})
            child(record, "Series", series_id)
            child(record, "time", stamp)

        return to_bytes(root)


# ------------------------------------------------------------------ tiny helpers


def _keep_latest(target: dict[Any, int], key: Any, stamp: int) -> None:
    existing = target.get(key)
    if existing is None or stamp > existing:
        target[key] = stamp


def _int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None

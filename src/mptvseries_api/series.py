"""Build the legacy `series/{id}/all/{lang}.zip` bundle (and its single-file views).

This is the endpoint MP-TVSeries really lives on: one zip per series+language, whose entries
are cached verbatim under Cache/{seriesId}/{lang}/{entry} and then read back as banners.xml
and actors.xml (OnlineAPI.cs:383-409). So the zip must contain, at minimum:

    {lang}.xml      -> <Data><Series/><Episode/></Data>     (UpdateSeries.cs / GetEpisodes.cs)
    banners.xml     -> <Banners><Banner BannerType="..."/></Banners>   (GetBanner.cs / GetFanart)
    actors.xml      -> <Actors><Actor/>...</Actors>         (GetActors.cs)

Element names below are copied from the plugin's own field maps so its dynamic-column path
(DBOnlineSeries.cs:145-152, DBOnlineEpisode.cs:108-119) lands on real columns instead of
creating ad-hoc ones:

    SeriesName Status Genre Overview SortName Airs_DayOfWeek Airs_Time id Language
    SeasonNumber EpisodeNumber EpisodeName FirstAired Overview filename seriesid id

Nodes the plugin dereferences without a null check are emitted even when empty — see
docs/route-map.md ("CRASH" rows). Empty string is tolerated; a missing node throws.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from .config import Settings
from .langs import iso3_code, iso3_variants, legacy_code
from .mapping import (
    BANNER_FANART,
    ArtworkEvidence,
    airs_day,
    aliases_text,
    artwork_shape,
    artwork_types_to_lookup,
    genres_text,
    relative_artwork_path,
    remote_id,
    sort_name,
    status_text,
)
from .v4client import V4Client, V4Error, V4NotFound
from .xmlout import child, element, to_bytes
from .zipout import build_zip

log = logging.getLogger("mptvseries_api.series")


@dataclass(slots=True)
class SeriesBundle:
    series_id: int
    language: str  # legacy 2-letter code used in cache paths and zip entry names
    iso3: str
    series_xml: bytes
    banners_xml: bytes
    actors_xml: bytes
    extra_entries: dict[str, bytes] = field(default_factory=dict)

    def zip_entries(self) -> dict[str, bytes]:
        entries: dict[str, bytes] = {
            f"{self.language}.xml": self.series_xml,
            "banners.xml": self.banners_xml,
            "actors.xml": self.actors_xml,
        }
        # English is the plugin's universal fallback (OnlineAPI.cs:63-64, GetBanner.cs:562-569),
        # so a non-English bundle also carries en.xml when we can produce one cheaply.
        entries.update(self.extra_entries)
        return entries

    def as_zip(self) -> bytes:
        return build_zip(self.zip_entries())


class SeriesBuilder:
    def __init__(self, client: V4Client, settings: Settings) -> None:
        self.client = client
        self.settings = settings

    # ------------------------------------------------------------------ upstream
    async def series_extended(self, series_id: int) -> dict[str, Any]:
        cache_key = f"series:{series_id}:extended"
        payload = await self.client.get_cached(
            f"/series/{series_id}/extended", cache_key=cache_key, ttl=self.settings.ttl_series
        )
        data = payload.get("data")
        if not isinstance(data, dict):
            raise V4NotFound(f"series {series_id} not found")
        return data

    async def series_translation(self, series_id: int, iso3: str) -> dict[str, Any]:
        cache_key = f"series:{series_id}:translation:{iso3}"
        cached = self.client.cache.get(cache_key)
        if cached is not None:
            return cached

        result: dict[str, Any] = {}
        # v4 reports German as `deu` on /languages while the wider ecosystem uses `ger`, and we
        # cannot tell from here which spelling a given endpoint will accept. Committing to one
        # guess silently serves untranslated metadata, so walk the variants before giving up.
        for candidate in iso3_variants(iso3):
            try:
                payload = await self.client.get_json(f"/series/{series_id}/translations/{candidate}")
            except V4NotFound:
                continue
            except V4Error as exc:
                log.warning("series %s translation [%s] failed: %s", series_id, candidate, exc)
                break
            data = payload.get("data") or {}
            if isinstance(data, dict) and data:
                result = data
                break

        # Caching the empty result too is deliberate: without it every request for a language this
        # series does not have would re-run the whole variant fan-out against upstream.
        self.client.cache.set(cache_key, result, self.settings.ttl_series)
        return result

    async def episodes(self, series_id: int, iso3: str | None) -> list[dict[str, Any]]:
        """All episodes for a series, following required `page` pagination.

        v4 exposes two shapes; the translated one is a superset of the base one for our needs,
        so we only pay for the untranslated call when the requested language is unavailable.
        """
        season_type = self.settings.season_type
        cache_key = f"episodes:{series_id}:{iso3 or 'base'}:{season_type}"
        cached = self.client.cache.get(cache_key)
        if cached is not None:
            return cached

        if iso3:
            # v4 does not carry a translated episode page for every language, and it is inconsistent
            # about which 3-letter spelling it accepts. Failing the whole bundle here would be worse
            # than serving untranslated names: MP-TVSeries treats a null response as "no online data"
            # and silently keeps stale metadata.
            for candidate in iso3_variants(iso3):
                try:
                    collected = await self._paginate_episodes(f"/series/{series_id}/episodes/{season_type}/{candidate}")
                except (V4NotFound, V4Error) as exc:
                    log.info("translated episodes unavailable for series %s [%s]: %s", series_id, candidate, exc)
                    continue
                if collected:
                    self.client.cache.set(cache_key, collected, self.settings.ttl_episodes)
                    return collected
            log.info("series %s has no translated episodes for %r; using base records", series_id, iso3)
            return await self.episodes(series_id, None)

        collected = await self._paginate_episodes(f"/series/{series_id}/episodes/{season_type}")
        self.client.cache.set(cache_key, collected, self.settings.ttl_episodes)
        return collected

    async def _paginate_episodes(self, path: str) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        async for page in self.client.paginate(path, max_pages=self.settings.max_episode_pages):
            episodes = _extract_episodes(page)
            if episodes is None:
                continue
            collected.extend(episodes)
        return collected

    async def artwork_types(self) -> dict[int, str]:
        cache_key = "artwork:types"
        cached = self.client.cache.get(cache_key)
        if cached is not None:
            return cached
        try:
            payload = await self.client.get_json("/artwork/types")
        except V4Error as exc:
            log.warning("artwork types unavailable (%s); falling back to name guessing", exc)
            payload = {"data": []}
        lookup = artwork_types_to_lookup(payload.get("data") or [])
        self.client.cache.set(cache_key, lookup, 7 * 24 * 3600)
        return lookup

    # -------------------------------------------------------------------- builders
    async def build_bundle(self, series_id: int, language: str) -> SeriesBundle:
        iso3 = iso3_code(language)
        extended = await self.series_extended(series_id)
        translation = await self.series_translation(series_id, iso3) if iso3 != "eng" else {}
        episodes = await self.episodes(series_id, iso3)
        artworks = await self.artworks(series_id, iso3)
        if not artworks:
            # Artwork is not always translated; an empty banners.xml would leave the plugin with
            # no artwork for that series at all.
            artworks = await self.artworks(series_id, "eng")
        type_names = await self.artwork_types()

        if self.settings.enable_actors:
            await self.warm_people(extended)

        series_xml = to_bytes(self._series_document(extended, translation, episodes, language, iso3))
        banners_xml = to_bytes(self._banners_document(artworks, extended, type_names, language, iso3))
        actors_xml = to_bytes(self._actors_document(extended))

        bundle = SeriesBundle(
            series_id=series_id,
            language=language,
            iso3=iso3,
            series_xml=series_xml,
            banners_xml=banners_xml,
            actors_xml=actors_xml,
        )

        # The plugin re-fetches English artwork when the series language is not "en"
        # (GetBanner.cs:562-569). Shipping en.xml in the same zip costs nothing extra because
        # artworks/extended are already resolved, and saves a whole second round-trip.
        if language != "en":
            en_artworks = await self.artworks(series_id, "eng")
            bundle.extra_entries["en.xml"] = to_bytes(self._series_document(extended, {}, episodes, "en", "eng"))
            bundle.extra_entries["banners_en.xml"] = to_bytes(
                self._banners_document(en_artworks or artworks, extended, type_names, "en", "eng")
            )

        return bundle

    async def build_series_xml(self, series_id: int, language: str) -> bytes:
        iso3 = iso3_code(language)
        extended = await self.series_extended(series_id)
        translation = await self.series_translation(series_id, iso3) if iso3 != "eng" else {}
        episodes = await self.episodes(series_id, iso3)
        return to_bytes(self._series_document(extended, translation, episodes, language, iso3))

    async def build_banners_xml(self, series_id: int, language: str) -> bytes:
        iso3 = iso3_code(language)
        extended = await self.series_extended(series_id)
        artworks = await self.artworks(series_id, iso3) or await self.artworks(series_id, "eng")
        type_names = await self.artwork_types()
        return to_bytes(self._banners_document(artworks, extended, type_names, language, iso3))

    async def build_actors_xml(self, series_id: int) -> bytes:
        extended = await self.series_extended(series_id)
        return to_bytes(self._actors_document(extended))

    async def artworks(self, series_id: int, iso3: str | None) -> list[dict[str, Any]]:
        cache_key = f"artwork:{series_id}:{iso3 or 'any'}"
        cached = self.client.cache.get(cache_key)
        if cached is not None:
            return cached

        params = {"lang": iso3} if iso3 else None
        try:
            payload = await self.client.get_json(f"/series/{series_id}/artworks", params=params)
        except V4Error as exc:
            log.warning("artwork fetch failed for series %s: %s", series_id, exc)
            return []

        data = payload.get("data") or {}
        artworks: list[dict[str, Any]] = []
        if isinstance(data, dict):
            raw = data.get("artworks")
            if isinstance(raw, list):
                artworks = [item for item in raw if isinstance(item, dict)]
        elif isinstance(data, list):
            artworks = [item for item in data if isinstance(item, dict)]

        self.client.cache.set(cache_key, artworks, self.settings.ttl_artwork)
        return artworks

    # -------------------------------------------------------------- documents
    def _series_document(
        self,
        extended: dict[str, Any],
        translation: dict[str, Any],
        episodes: list[dict[str, Any]],
        language: str,
        iso3: str,
    ):
        root = element(None, "Data")

        series_id = _int(extended.get("id")) or 0
        name = _text(translation.get("name")) or _text(extended.get("name"))
        overview = _text(translation.get("overview")) or _text(extended.get("overview"))

        # <Series> MUST be the first child: UpdateSeries.cs:124 comments "first return item
        # SHOULD ALWAYS be the series" and only that node is mapped into DBOnlineSeries.
        series = child(root, "Series")
        child(series, "id", series_id)
        child(series, "seriesid", series_id)
        child(series, "SeriesName", name)
        child(series, "SortName", sort_name(name))
        child(series, "Status", status_text(extended.get("status")))
        child(series, "Genre", genres_text(extended.get("genres")))
        child(series, "Overview", overview)
        child(series, "Airs_DayOfWeek", airs_day(extended.get("airsDays")))
        child(series, "Airs_Time", _text(extended.get("airsTime")))
        # Language arrives as <Language> and is remapped to the lowercase `language` column
        # by the plugin itself (UpdateSeries.cs:128-131). Emit the legacy 2-letter form.
        child(series, "Language", language)
        child(series, "FirstAired", _date(extended.get("firstAired")))
        child(series, "lastupdated", _text(extended.get("lastUpdated")))
        child(series, "slug", _text(extended.get("slug")))
        child(series, "EpisodeCount", len(episodes))
        child(series, "IMDB_ID", remote_id(extended.get("remoteIds"), "imdb"))
        child(series, "zap2it_id", remote_id(extended.get("remoteIds"), "zap2it"))
        child(series, "TraktID", remote_id(extended.get("remoteIds"), "trakt"))
        child(series, "Network", _network_name(extended))
        child(series, "NetworkID", _network_id(extended))
        child(series, "AliasNames", aliases_text(extended.get("aliases")))
        child(series, "Actors", self._actors_pipe(extended))
        child(series, "ContentRating", self._content_rating(extended))
        child(series, "Runtime", _int(extended.get("averageRuntime")) or "")

        banner_paths = _banner_path_pool(extended.get("artworks") or [])
        if banner_paths.get("series"):
            child(series, "banner", banner_paths["series"])
        if banner_paths.get("poster"):
            child(series, "poster", banner_paths["poster"])
        if banner_paths.get("fanart"):
            child(series, "fanart", banner_paths["fanart"])

        for episode in episodes:
            root.append(self._episode_node(episode, series_id, language))

        return root

    def _episode_node(self, episode: dict[str, Any], series_id: int, language: str):
        node = element(None, "Episode")
        child(node, "id", _int(episode.get("id")) or "")
        child(node, "seriesid", series_id)
        child(node, "SeasonNumber", _int(episode.get("seasonNumber")) if episode.get("seasonNumber") is not None else 0)
        child(node, "EpisodeNumber", _int(episode.get("number")) if episode.get("number") is not None else "")
        child(node, "EpisodeName", _text(episode.get("name")))
        child(node, "Overview", _text(episode.get("overview")))
        child(node, "FirstAired", _date(episode.get("aired")))
        # `filename` -> DBOnlineEpisode.cEpisodeThumbnailUrl, later concatenated onto the
        # banners base (OnlineParse.cs:2385) so it must be relative.
        child(node, "filename", relative_artwork_path(_text(episode.get("image"))))
        absolute = episode.get("absoluteNumber")
        child(node, "absolute_number", _int(absolute) if absolute is not None else "")
        child(node, "Runtime", _int(episode.get("runtime")) or "")
        child(node, "Language", language)
        child(node, "seasonid", _int(episode.get("seasonId")) if episode.get("seasonId") is not None else "")
        child(node, "lastupdated", _text(episode.get("lastUpdated")))
        child(node, "is_movie", 1 if episode.get("isMovie") else 0)

        airs_before_season = episode.get("airsBeforeSeason")
        airs_before_episode = episode.get("airsBeforeEpisode")
        airs_after_season = episode.get("airsAfterSeason")
        child(node, "airsbefore_season", _int(airs_before_season) if airs_before_season is not None else "")
        child(node, "airsbefore_episode", _int(airs_before_episode) if airs_before_episode is not None else "")
        child(node, "airsafter_season", _int(airs_after_season) if airs_after_season is not None else "")

        if self.settings.episode_details:
            # v4 base/translated episode records carry no crew; these come from
            # /episodes/{id}/extended and are opt-in because they are N+1 requests.
            details = episode.get("_details") or {}
            child(node, "Director", _text(details.get("director")))
            child(node, "Writer", _text(details.get("writer")))
            child(node, "GuestStars", _text(details.get("guestStars")))
        else:
            child(node, "Director", "")
            child(node, "Writer", "")
            child(node, "GuestStars", "")

        return node

    def _banners_document(
        self,
        artworks: list[dict[str, Any]],
        extended: dict[str, Any],
        type_names: dict[int, str],
        language: str,
        iso3: str,
    ):
        # No <SeriesID> is emitted: GetBanner.cs takes the id from its caller (aSeriesID at
        # :523/:562), not from the document, so there is nothing here for it to read.
        root = element(None, "Banners")
        series_name = _text(extended.get("name"))

        for artwork in artworks or []:
            raw_type = _int(artwork.get("type"))
            type_name = type_names.get(raw_type if raw_type is not None else -1)
            # The whole record is already in scope here, so the evidence mapping.artwork_shape() cannot
            # get from a name costs one argument. seasonId is per-record; the type id is not passed on
            # because it would mean maintaining a live id table we do not have (measured: for 81189 a
            # seasonId is present exactly when the type id is 6 or 7, so the two answers coincide).
            shape = artwork_shape(
                type_name,
                _int(artwork.get("width")),
                _int(artwork.get("height")),
                artwork.get("includesText"),
                ArtworkEvidence(season_id=_int(artwork.get("seasonId"))),
            )
            if shape is None:
                continue

            season_number: int | None = None
            if shape.is_season:
                season_number = _season_for_artwork(artwork, extended)
                if season_number is None:
                    # F3: never emit `<Season>0</Season>` as a guess. GetBanner.cs:214 reads <Season>
                    # unguarded and :489 `if (!localSeasons.Any(s => s[DBSeason.cIndex] ==
                    # seasonPoster.SeasonIndex)) continue;` discards a row whose number matches no local
                    # season, so 0 is only right by luck on a series that genuinely has a Season 0 — which
                    # is exactly why the wrong fallback was never observed. Dropping the row is
                    # deterministic; a guessed number costs no bytes either - :489's continue precedes
                    # DownloadBanner at :494 - so its cost is artwork that silently never appears, plus
                    # :236-237 feeding that guess into the per-season cap list.
                    log.warning(
                        "season artwork %s (series %s) carries seasonId %s which resolves to no season "
                        "in this series; row omitted",
                        _text(artwork.get("id")) or "(no id)",
                        _text(extended.get("id")) or "?",
                        _text(artwork.get("seasonId")) or "none",
                    )
                    continue

            banner = child(root, "Banner", attrib={"BannerType": shape.banner_type})
            child(banner, "id", _int(artwork.get("id")) or "")
            # Language/BannerPath/ThumbnailPath are read unguarded for series/poster/season
            # banners (GetBanner.cs:143-145) — they must exist even when upstream is sparse.
            child(banner, "Language", legacy_code(_text(artwork.get("language")), fallback=language) or language)
            child(banner, "BannerPath", relative_artwork_path(_text(artwork.get("image"))))
            child(banner, "ThumbnailPath", relative_artwork_path(_text(artwork.get("thumbnail"))))
            if shape.banner_type2:
                child(banner, "BannerType2", shape.banner_type2)
            child(banner, "BannerType", shape.banner_type)
            if shape.is_season:
                # Guaranteed non-None by the check above: every emitted season row carries a real number
                # (GetBanner.cs:214 reads it with no null-node check).
                child(banner, "Season", season_number)
            child(banner, "SeriesName", series_name)
            # Rating/RatingCount are guarded by IsNullOrEmpty but NOT by a null-node check
            # (GetBanner.cs:158-165): emit them empty rather than omitting them.
            score = artwork.get("score")
            child(banner, "Rating", _round_score(score))
            child(banner, "RatingCount", "")
            if shape.banner_type == BANNER_FANART:
                child(banner, "Colors", "")
                child(banner, "VignettePath", "")

        return root

    def _actors_document(self, extended: dict[str, Any]):
        root = element(None, "Actors")
        characters = [item for item in (extended.get("characters") or []) if isinstance(item, dict)]

        # DBActor columns are id(int PK), Name, Role, SortOrder(int), Image (DBActor.cs:21-29).
        # v4 Character carries `personName` directly, so no /people fan-out is needed unless it
        # is missing — then we resolve at most actors_max_person_lookups people records.
        pending_people = 0
        for order, character in enumerate(characters):
            actor_id = _int(character.get("id")) or (_int(character.get("peopleId")) or 0)
            if not actor_id:
                continue
            name = _text(character.get("personName"))
            if not name and self.settings.enable_actors:
                people_id = _int(character.get("peopleId"))
                if people_id and pending_people < self.settings.actors_max_person_lookups:
                    pending_people += 1
                    name = _text(self._person_name(people_id))

            actor = child(root, "Actor")
            child(actor, "id", actor_id)
            child(actor, "Name", name or _text(character.get("name")))
            child(actor, "Role", _text(character.get("name")))
            child(actor, "SortOrder", order)
            image = _text(character.get("image")) or _text(character.get("personImgURL"))
            child(actor, "Image", relative_artwork_path(image))

        return root

    def _person_name(self, people_id: int) -> str:
        # Kept synchronous-on-purpose: called rarely and guarded by actors_max_person_lookups.
        # The async caller warms this through `warm_people` when the cap is relevant.
        cached = self.client.cache.get(f"people:{people_id}:name")
        return cached if isinstance(cached, str) else ""

    async def warm_people(self, extended: dict[str, Any]) -> None:
        """Prefetch actor names so `_actors_document` can stay pure and cheap."""
        if not self.settings.enable_actors or self.settings.actors_max_person_lookups == 0:
            return
        characters = [item for item in (extended.get("characters") or []) if isinstance(item, dict)]
        budget = self.settings.actors_max_person_lookups
        for character in characters:
            if _text(character.get("personName")):
                continue
            people_id = _int(character.get("peopleId"))
            if not people_id:
                continue
            cache_key = f"people:{people_id}:name"
            if self.client.cache.get(cache_key) is not None:
                continue
            if budget <= 0:
                break
            budget -= 1
            try:
                payload = await self.client.get_json(f"/people/{people_id}")
            except V4Error as exc:
                log.debug("people %s lookup failed: %s", people_id, exc)
                continue
            data = payload.get("data") or {}
            name = _text(data.get("name")) if isinstance(data, dict) else ""
            self.client.cache.set(cache_key, name, 7 * 24 * 3600)

    # ------------------------------------------------------------------ helpers
    def _actors_pipe(self, extended: dict[str, Any]) -> str:
        """v1 `Actors` is pipe-separated and split by the plugin (TVSeriesPlugin.cs:2050)."""
        names: list[str] = []
        for character in extended.get("characters") or []:
            if not isinstance(character, dict):
                continue
            name = _text(character.get("personName")) or _text(character.get("name"))
            if name and name not in names:
                names.append(name)
        return "|".join(names)

    def _content_rating(self, extended: dict[str, Any]) -> str:
        for rating in extended.get("contentRatings") or []:
            if isinstance(rating, dict):
                name = _text(rating.get("name")) or _text(rating.get("rating"))
                if name:
                    return name
        return ""


# ------------------------------------------------------------------ tiny helpers
def _extract_episodes(page: Any) -> list[dict[str, Any]] | None:
    if isinstance(page, dict):
        episodes = page.get("episodes")
        if isinstance(episodes, list):
            return [item for item in episodes if isinstance(item, dict)]
        if page.get("id") is not None and page.get("seasonNumber") is not None:
            return [page]
    if isinstance(page, list):
        return [item for item in page if isinstance(item, dict)]
    return None


def _int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _text(value: Any) -> str:
    if value is None or isinstance(value, (dict, list)):
        return ""
    return str(value).strip()


def _date(value: Any) -> str:
    """v4 emits ISO strings sometimes carrying a time component; v1 wants YYYY-MM-DD."""
    text = _text(value)
    if not text:
        return ""
    head = text.split("T", 1)[0].split(" ", 1)[0]
    parts = head.split("-")
    if len(parts) == 3 and all(part.isdigit() for part in parts):
        year, month, day = parts
        return f"{int(year):04d}-{int(month):02d}-{int(day):02d}"
    return head


def _round_score(score: Any) -> str:
    if score is None:
        return ""
    try:
        value = float(score)
    except (TypeError, ValueError):
        return ""
    # InvariantCulture parsing on the plugin side (GetBanner.cs:160) => plain dot decimals.
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _network_name(extended: dict[str, Any]) -> str:
    network = extended.get("originalNetwork") or extended.get("latestNetwork")
    if isinstance(network, dict):
        return _text(network.get("name"))
    return _text(network)


def _network_id(extended: dict[str, Any]) -> str:
    network = extended.get("originalNetwork") or extended.get("latestNetwork")
    if isinstance(network, dict):
        value = _int(network.get("id"))
        return "" if value is None else str(value)
    return ""


def _season_for_artwork(artwork: dict[str, Any], extended: dict[str, Any]) -> int | None:
    season_id = _int(artwork.get("seasonId"))
    if season_id is not None:
        for season in extended.get("seasons") or []:
            if isinstance(season, dict) and _int(season.get("id")) == season_id:
                number = _int(season.get("number"))
                if number is not None:
                    return number
    return None


def _banner_path_pool(artworks: list[dict[str, Any]]) -> dict[str, str]:
    """Best-effort banner/poster/fanart relative paths for <Series>'s convenience columns."""
    pool: dict[str, str] = {}
    for artwork in artworks:
        if not isinstance(artwork, dict):
            continue
        path = relative_artwork_path(_text(artwork.get("image")))
        if not path:
            continue
        lowered = path.lower()
        if "background" in lowered and "fanart" not in pool:
            pool["fanart"] = path
        elif "poster" in lowered and "poster" not in pool:
            pool["poster"] = path
        elif "series" in lowered and "series" not in pool:
            pool["series"] = path
    return pool

"""`GetSeries.php?seriesname=&language=` emulation.

Legacy shape (OnlineAPI.cs:20,117-131 — Format.NoExtension via InterfaceWithoutKey, so the
URL carries no api key):

    <Series>                       <- root, iterated as node.ChildNodes
      <Series>                     <- one record per hit (root/record share the name in v1)
        <seriesid>7880</seriesid>  <- special-cased by GetSeries.cs:136
        <SeriesName>Breaking Bad</SeriesName>
        <AliasNames>|...</AliasNames>
        <language>en</language>    <- lowercase; drives the language weighting
        ...                        <- anything else becomes a dynamic column (:144-148)
      </Series>
    </Series>

Two constraints that shape the implementation:

  * `seriesid` must int-parse. GetSeries.cs:73 does `group candidate by (int)candidate.Series[cID]`,
    so a non-numeric id throws and the whole search dies. v4's SearchResult.id is typed as a
    *string* in the OpenAPI, so we coerce and drop anything unparseable.

  * Which string carries the numeric id is an upstream fact, not a guess. Measured 2026-10-27 on a real
    authenticated `/search` (measured on the owner's Windows box by a local probe script, 2026-10-27):
    every hit for "breaking bad" is `id="series-81189"`, `objectID="series-81189"` and a SEPARATE
    `tvdb_id="81189"`. Reading `id`/`objectID` alone — which is what this module used to do, because the
    fixture in tests/fixtures/v4/search.json said `id: "7880"` — drops 100% of real hits (`dropped_ids=9`,
    `published=0`) while HTTP stays 200. So `tvdb_id` is tried first and the prefixed fields are fallbacks.
  * `<language>` decides which record wins: SeriesUserLang / SeriesEng weighting
    (GetSeries.cs:83-84). A record whose <language> does not match the requested language is
    ranked below an English one, so we publish translated names with the requested code and
    fall back to the base record for the rest.

v4 side: `GET /search?query=&type=series&limit=&offset=` (v4-swagger.yml:1350+). We enrich the
top-K hits with `/series/{id}/translations/{lang}` so the name the plugin runs its Levenshtein
match against is actually in the language it asked for.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from .config import Settings
from .errors import UpstreamUnavailable
from .langs import iso3_code, legacy_code, printable_field_name
from .mapping import aliases_text, genres_text, remote_id, sort_name, status_text
from .v4client import V4Client, V4Error
from .xmlout import child, element, to_bytes

log = logging.getLogger("mptvseries_api.search")


@dataclass(slots=True)
class SearchOutcome:
    """The search document plus what it took to produce it.

    Exists because "HTTP 200 + `<Series />` with no children" was the whole of what a caller could observe,
    and it covers three different events: upstream answered with nothing, upstream failed outright, or records
    came back whose ids could not int-parse (GetSeries.cs:73 casts, so an unparseable id must be dropped here
    rather than handed to the plugin). The header `app.py` attaches reports which one happened.
    """

    document: bytes
    hits: int = 0
    published: int = 0
    dropped_ids: int = 0
    translation_failures: int = 0
    #: What the unusable ids actually looked like on the wire (`id=series-81189|tvdb_id=-`).
    #: `dropped_ids=9` alone says records were unusable; it cannot say whether upstream renamed its id
    #: field or genuinely returned junk, and those two have opposite fixes. Capped (see `_describe_id_fields`)
    #: so a 200-hit search cannot size our response header.
    dropped_id_examples: list[str] = field(default_factory=list)

    def header_value(self) -> str:
        base = (
            f"endpoint=search hits={self.hits} published={self.published} "
            f"dropped_ids={self.dropped_ids} translation_failures={self.translation_failures}"
        )
        if self.dropped_id_examples:
            base += " dropped_id_examples=[" + ",".join(self.dropped_id_examples) + "]"
        return base


class SeriesSearch:
    def __init__(self, client: V4Client, settings: Settings) -> None:
        self.client = client
        self.settings = settings

    async def search_xml(self, series_name: str, language: str) -> SearchOutcome:
        iso3 = iso3_code(language)
        root = element(None, "Series")
        outcome = SearchOutcome(document=b"")

        hits = await self._search(series_name, iso3)
        outcome.hits = len(hits)
        if not hits:
            # Empty-but-valid document, deliberately still 200: GetSeries.cs:124 sees ChildNodes.Count == 0
            # and retries the same search with "en" (:126), which is a fallback the plugin only performs when
            # the document parsed. An error document here would skip it.
            #
            # What is NOT allowed any more is an empty document that came from a *failed* upstream call: that
            # case now raises (see `_search`) and answers 502 with XML, because "no results" and "could not
            # ask" have opposite fixes. Measured as Windows check T22, whose hint told the operator to go read
            # a server log this run could not find.
            outcome.document = to_bytes(root)
            return outcome

        for hit in hits[: self.settings.search_limit]:
            series_id = _record_id(hit)
            if series_id is None:
                # Counted, not just debugged: with `hits>0 published=0` in the header this is now visible as
                # "upstream returned records whose ids we could not use", which is a third cause of an empty
                # <Series /> and was previously invisible below DEBUG level.
                outcome.dropped_ids += 1
                example = _describe_id_fields(hit)
                if len(outcome.dropped_id_examples) < _MAX_DROPPED_ID_EXAMPLES:
                    outcome.dropped_id_examples.append(example)
                log.debug("dropping unusable search record id (%s)", example)
                continue

            translated_name = ""
            translated_overview = ""
            if self.settings.search_enrich_limit > 0:
                translated_name, translated_overview, failed = await self._translation(series_id, iso3)
                outcome.translation_failures += int(failed)

            record = child(root, "Series")
            name = translated_name or _text(hit.get("name"))
            child(record, "seriesid", series_id)
            child(record, "id", series_id)
            child(record, "SeriesName", name)
            child(record, "SortName", sort_name(name))
            child(record, "AliasNames", aliases_text(hit.get("aliases")))
            child(record, "language", legacy_code(iso3, fallback="en") or "en")
            child(record, "Overview", translated_overview or _text(hit.get("overview")))
            child(record, "Genre", genres_text(hit.get("genres")))
            child(record, "FirstAired", _date(hit.get("first_air_time")))
            child(record, "Network", _text(hit.get("network")))
            child(record, "Status", status_text(hit.get("status")))
            child(record, "IMDB_ID", remote_id(hit.get("remote_ids"), "imdb"))
            child(record, "zap2it_id", remote_id(hit.get("remote_ids"), "zap2it"))
            child(record, "TraktID", remote_id(hit.get("remote_ids"), "trakt"))
            poster = _text(hit.get("poster") or hit.get("image_url"))
            if poster:
                from .mapping import relative_artwork_path

                child(record, "banner", relative_artwork_path(poster))
                child(record, "poster", relative_artwork_path(poster))

        outcome.published = len(root)
        outcome.document = to_bytes(root)
        return outcome

    # ------------------------------------------------------------------ upstream
    async def _search(self, query: str, iso3: str) -> list[dict[str, Any]]:
        cache_key = f"search:{query.strip().casefold()}:{iso3}"
        cached = self.client.cache.get(cache_key)
        if cached is not None:
            return cached

        params: dict[str, Any] = {
            "query": query,
            "type": "series",
            "limit": self.settings.search_limit,
            "offset": 0,
        }
        try:
            payload = await self.client.get_json("/search", params=params)
        except V4Error as exc:
            # The swallow this replaces returned [] and produced `<Series />` at 200. No test covered it (the
            # strings "v4 search failed" appeared in src/ only), so the suite stayed green while a real proxy
            # answered an upstream 401 as a successful zero-hit search — which is exactly what T22 measured:
            # "an upstream 401 looks identical from curl".
            log.warning("v4 search failed for %r: %s", query, exc)
            raise UpstreamUnavailable(f"v4 /search failed for {query!r}: {exc}", status=exc.status) from exc

        data = payload.get("data") or []
        hits = [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []
        self.client.cache.set(cache_key, hits, self.settings.ttl_search)
        return hits

    async def _translation(self, series_id: int, iso3: str) -> tuple[str, str, bool]:
        """Name/overview in the requested language, plus whether asking for them failed.

        Stays a degradation rather than a failure on purpose: a search hit with no translation is still a hit,
        and GetSeries.cs ranks records by `<language>` (:83-84) so an English name is usable. But it is counted,
        because "this hit was not translated" and "we could not ask whether it was" are different statements —
        the third value of that tuple is what makes them visible in the response header.
        """
        cache_key = f"series:{series_id}:translation:{iso3}"
        cached = self.client.cache.get(cache_key)
        if isinstance(cached, dict):
            return _text(cached.get("name")), _text(cached.get("overview")), False
        if iso3 == "eng":
            return "", "", False
        try:
            payload = await self.client.get_json(f"/series/{series_id}/translations/{iso3}")
        except V4Error as exc:
            log.debug("search hit %s translation [%s] failed: %s", series_id, iso3, exc)
            return "", "", True
        data = payload.get("data") or {}
        if not isinstance(data, dict):
            return "", "", False
        self.client.cache.set(cache_key, data, self.settings.ttl_series)
        return _text(data.get("name")), _text(data.get("overview")), False


#: How many dropped ids the header describes. Three is enough to see a pattern (`series-81189`,
# `series-306432`, `series-348998` all say "the id field is prefixed") without letting a bad upstream
# write an arbitrarily long diagnostic into every cached search response.
_MAX_DROPPED_ID_EXAMPLES = 3
#: Cap on one echoed id value. These strings come from upstream, and this header is capped again by
#: `app.py::_safe_header_value`; capping here too keeps the *diagnostic* readable rather than truncated mid-name.
_MAX_ECHOED_ID_CHARS = 48


def _coerce_id(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _looks_like_a_tvdb_series_id(value: Any) -> bool:
    """True when a field value has the shape of the bare numeric id, not merely *an* int.

    Measured 2026-10-27: real hits carry `id="series-81189"`/`objectID="series-81189"` and `tvdb_id="81189"`.
    A prefixed value int-parses nowhere (`int("series-81189")` raises), so preferring `tvdb_id` cannot regress
    a payload that only ever carried plain numbers — and no number is ever *recovered* out of a prefixed
    reference here, because `objectID`'s tail is upstream's naming convention rather than a promised id.

    The shape test is stricter than `_coerce_id`, and that gap is the point: `int("-81189")`, `int("+81189")`
    and `int("81_189")` all succeed, and each would be published as the plugin's `<seriesid>` — which
    DBOnlineSeries.cs keys on as an int and then uses to build `/series/{id}/all/{lang}.zip`. A negative or
    underscore-spelled id is upstream junk that would fetch (and cache) the wrong series, so it is dropped and
    counted like any other unusable id instead of stored.
    """
    if value is None or isinstance(value, (bool, dict, list)):
        return False
    return str(value).strip().isdigit()


def _record_id(hit: dict[str, Any]) -> int | None:
    """The id MP-TVSeries can store for one v4 search hit, or None if the record has none.

    Order is measured trust: `tvdb_id` (the field that actually carries the numeric id on a real response),
    then `id`, then `objectID`. `objectID` stays last because it is documented as an opaque reference
    (`series-81189`) and only coincidentally int-parses.
    """
    for key in ("tvdb_id", "id", "objectID"):
        value = hit.get(key)
        if not _looks_like_a_tvdb_series_id(value):
            continue
        candidate = _coerce_id(value)
        if candidate is not None:
            return candidate
    return None


def _describe_id_fields(hit: dict[str, Any]) -> str:
    """One record's id-bearing fields as `key=value` pairs, for the diagnostic header.

    Names are filtered through `langs.printable_field_name`: a JSON key is upstream's, not ours, and an
    unfiltered one could forge a header line or a log record (the same rule `payload_field_names` follows).
    Values are capped so three examples always fit inside `_safe_header_value`'s budget.
    """
    parts: list[str] = []
    for key in ("tvdb_id", "id", "objectID"):
        if key not in hit:
            continue
        value = hit.get(key)
        text = "-" if value is None or isinstance(value, (dict, list, bool)) else str(value).strip()
        parts.append(f"{printable_field_name(key)}={text[:_MAX_ECHOED_ID_CHARS] or '-'}")
    return "|".join(parts) if parts else "(no id field)"


def _text(value: Any) -> str:
    if value is None or isinstance(value, (dict, list)):
        return ""
    return str(value).strip()


def _date(value: Any) -> str:
    text = _text(value)
    if not text:
        return ""
    head = text.split("T", 1)[0]
    parts = head.split("-")
    if len(parts) == 3 and all(part.isdigit() for part in parts):
        year, month, day = parts
        return f"{int(year):04d}-{int(month):02d}-{int(day):02d}"
    return head

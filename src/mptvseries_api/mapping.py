"""v4 → v1 field mapping helpers.

Everything here exists because MP-TVSeries matches on *literal strings and element
names*, not on semantics:
  * `SelectNodes("/Banners/Banner[BannerType='series']")` etc. — the BannerType attribute
    value must be exactly one of series|poster|season|fanart (GetBanner.cs:139,178,207,523).
  * `Enum.Parse(typeof(ArtworkStyles), BannerType2)` — BannerType2 must be one of
    graphical|text|blank|season|seasonwide or the artwork degrades to `unknown`
    (GetBanner.cs:36-44,148-156).
  * image paths are concatenated onto `<mirrorpath>//banners/` (DBOnlineMirrors.cs:176,
    OnlineAPI.cs:305), so they must be *relative* and must not repeat `banners/`.

v4 gives us none of that shape directly: artwork carries a numeric `type` id plus absolute
image URLs. So we resolve type ids through `/artwork/types` at runtime (names are the stable
part; ids are not) and fall back to a static table when that call is unavailable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# v1 BannerType buckets the plugin understands. Anything else is invisible to it.
BANNER_SERIES = "series"
BANNER_POSTER = "poster"
BANNER_SEASON = "season"
BANNER_FANART = "fanart"

# ArtworkStyles enum members (GetBanner.cs:38-42).
STYLE_GRAPHICAL = "graphical"
STYLE_TEXT = "text"
STYLE_BLANK = "blank"
STYLE_SEASON = "season"
STYLE_SEASONWIDE = "seasonwide"


@dataclass(frozen=True, slots=True)
class BannerShape:
    banner_type: str
    banner_type2: str | None = None
    is_season: bool = False


@dataclass(frozen=True, slots=True)
class ArtworkEvidence:
    """Per-record facts that an artwork type NAME cannot carry.

    This exists because v4 reuses one display name across levels. Measured live for series 81189:
    'Banner' is id 1 (23 records, none with a seasonId) AND id 6 (34 records, all with one); 'Poster'
    is id 2 (45, none) AND id 7 (154, all). `artwork_types_to_lookup()` collapses both into one string
    before this module ever sees the record, so a name-keyed table can never recover the level. The
    season/series distinction has to arrive as data on the record or it is lost — that is the whole
    season-poster defect.

    `season_id` is the only field today. A URL-shape rule (`/v4/seasons/<id>/`) was designed and then
    withdrawn: measured U = 0 across all 344 artwork records of 81189 — no image path contains that
    literal, so a guard keyed on it would match nothing and stay dead code that still costs a test.
    Withdrawing it is NOT the claim that artwork URLs carry no level information: all 344 paths start
    with `/banners/`, only 46 contain `/v4/series/` and 8 contain `/v4/season`. The 188 season-bearing
    records partition exactly — 170 legacy spellings carrying the season NUMBER
    (`/banners/seasons/81189-<n>.jpg` 136 + `/banners/seasonswide/81189-<n>.jpg` 34, <n> matching that
    file's own seasonId->number map with 0 mismatches) and 18 v4 spellings carrying the seasonId
    (`/banners/series/81189/seasons/<id>/posters/…` 10 + `/banners/v4/season/<id>/posters/…` 8);
    none carries both and none carries neither, and no non-season record has 'season' in its path.
    The rule stays unimplemented — a literal that matches nothing earns no test — and `season_id`
    remains the only field today. Trap 117 records why the earlier wording was wrong.
    """

    season_id: int | None = None


# Static fallback: v4 artwork type name -> legacy shape. Matched case-insensitively on the
# name returned by GET /artwork/types (ArtworkType{id,name,slug,width,height,...}).
_NAME_SHAPES: dict[str, BannerShape] = {
    "series": BannerShape(BANNER_SERIES, STYLE_BLANK),
    "seriesbanner": BannerShape(BANNER_SERIES, STYLE_BLANK),
    "banner": BannerShape(BANNER_SERIES, STYLE_GRAPHICAL),
    "widebanner": BannerShape(BANNER_SERIES, STYLE_GRAPHICAL),
    "poster": BannerShape(BANNER_POSTER),
    "seriesposter": BannerShape(BANNER_POSTER),
    "season": BannerShape(BANNER_SEASON, STYLE_SEASON, is_season=True),
    "seasonbanner": BannerShape(BANNER_SEASON, STYLE_SEASONWIDE, is_season=True),
    "seasonposter": BannerShape(BANNER_SEASON, STYLE_SEASON, is_season=True),
    "background": BannerShape(BANNER_FANART),
    "fanart": BannerShape(BANNER_FANART),
}

# Artwork kinds the plugin has no bucket for — dropping them is better than emitting a
# BannerType its SelectNodes predicates will never match.
_UNSUPPORTED_NAMES = {
    "logo",
    "clearart",
    "clearlogo",
    "namer",
    "bannerlogo",
    "promo",
    "promotext",
    "episode",
    "episodethumb",
    "avatar",
    "headshot",
    "profile",
    "moviebackground",
}

_KEY_PREFIXES = ("the ", "a ", "an ")


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


# Ordered substring fallback. v4 type names are human labels and are frequently compound
# ("Series Background", "Seasonbanner", "Series Banner"), so an exact-match table alone drops
# perfectly usable artwork. Order matters: the most specific patterns come first.
_SUBSTRING_RULES: tuple[tuple[str, BannerShape], ...] = (
    ("seasonbanner", BannerShape(BANNER_SEASON, STYLE_SEASONWIDE, is_season=True)),
    ("seasonposter", BannerShape(BANNER_SEASON, STYLE_SEASON, is_season=True)),
    ("seasonwide", BannerShape(BANNER_SEASON, STYLE_SEASONWIDE, is_season=True)),
    ("background", BannerShape(BANNER_FANART)),
    ("fanart", BannerShape(BANNER_FANART)),
    ("backdrop", BannerShape(BANNER_FANART)),
    ("season", BannerShape(BANNER_SEASON, STYLE_SEASON, is_season=True)),
    ("poster", BannerShape(BANNER_POSTER)),
    ("banner", BannerShape(BANNER_SERIES, STYLE_BLANK)),
)


def artwork_shape(
    type_name: str | None,
    width: int | None,
    height: int | None,
    includes_text: bool | None,
    evidence: ArtworkEvidence | None = None,
) -> BannerShape | None:
    """Map a v4 artwork type name onto the legacy (BannerType, BannerType2) pair.

    Returns None when the plugin would have no use for the artwork.

    `evidence` is optional so every existing call (including the geometry-only tests) keeps its four
    positional arguments. When it carries a seasonId, classification gets one fact the name table cannot
    express — see ArtworkEvidence.
    """
    key = _norm(type_name or "")
    if not key:
        return None

    # Artwork the plugin has no bucket for is dropped rather than emitted with a BannerType its
    # SelectNodes predicates will never match.
    if key in _UNSUPPORTED_NAMES or any(token in key for token in _UNSUPPORTED_NAMES):
        return None

    shape = _NAME_SHAPES.get(key)
    if shape is None:
        for token, candidate in _SUBSTRING_RULES:
            if token in key:
                shape = candidate
                break
    if shape is None:
        # Unknown type name: guess from geometry, but only into buckets the plugin reads.
        if width and height and width >= 2 * height:
            shape = BannerShape(BANNER_SERIES, STYLE_GRAPHICAL)
        elif height and width and height >= 3 * width // 2:
            shape = BannerShape(BANNER_POSTER)
        else:
            return None

    # F1: a seasonId on the record outranks the name. Only POSTER-shaped artwork moves, and only when
    # its geometry does not contradict that (decision taken 2026-11-01, option ii): the plugin's season
    # bucket is a poster gallery — GetPosterSeason writes `"seasons/" + filename` (GetBanner.cs:491) and
    # caps it at ArtworkLimitSeasonPosters = 2 per season (GetBanner.cs:340-354, DBOptions.cs:519-526).
    # A 758x140 strip relocated there would sit among 680x1000 posters and could displace a real season
    # poster inside that cap, because Artwork.CompareTo (:57-79) ranks on language + RatingCount and we
    # emit `<RatingCount />` empty. So the 34 wide type-6 season banners stay series/graphical: nothing
    # moves out of a bucket the plugin reads, and no artwork lands in one it deletes.
    if evidence is not None and evidence.season_id is not None and shape.banner_type == BANNER_POSTER:
        landscape = bool(width and height and width > height)
        if not landscape:
            shape = BannerShape(BANNER_SEASON, STYLE_SEASON, is_season=True)

    # Whether the NAME said wide (Seasonbanner / seasonwide) — never an aspect-ratio guess. See F2 below.
    name_says_wide = shape.banner_type2 == STYLE_SEASONWIDE

    banner_type2 = shape.banner_type2
    if shape.banner_type == BANNER_SERIES:
        # v1 distinguishes text-bearing from graphical from blank wide banners.
        banner_type2 = STYLE_TEXT if includes_text else (banner_type2 or STYLE_BLANK)
    elif shape.is_season or shape.banner_type == BANNER_SEASON:
        # F2: 'season' is the default because it is the value that survives. The old rule derived
        # 'seasonwide' from `width > height`, and GetBanner.cs:337-338 — comment "we dont support season
        # widebanners" — runs RemoveAll(p => p.Style == ArtworkStyles.seasonwide) BEFORE the per-season
        # cap, so every aspect-labelled row was deleted inside doWork() (:246-371), before the separate
        # DownloadBanners() (:373, called later at OnlineParse.cs:1408/1412) could request its image.
        # 'seasonwide' is now reachable only from a type name that literally says wide/banner.
        banner_type2 = STYLE_SEASONWIDE if name_says_wide else STYLE_SEASON

    return BannerShape(shape.banner_type, banner_type2, is_season=shape.is_season or shape.banner_type == BANNER_SEASON)


def artwork_types_to_lookup(records: list[dict]) -> dict[int, str]:
    """id -> type name from GET /artwork/types (ArtworkType records)."""
    out: dict[int, str] = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        name = record.get("name") or record.get("slug") or ""
        try:
            out[int(record["id"])] = str(name)
        except (KeyError, TypeError, ValueError):
            continue
    return out


def relative_artwork_path(url: str | None) -> str:
    """Turn `https://artworks.thetvdb.com/banners/...` into a path safe to append to `<mirrorpath>//banners/`.

    The plugin builds image URLs as base + relative path (OnlineAPI.cs:305, FanartChooser.cs:157),
    so an absolute URL would double the scheme and a `banners/` prefix would duplicate the segment.
    """
    if not url:
        return ""
    value = url.strip()
    value = re.sub(r"^[a-z][a-z0-9+.-]*://[^/]+/", "", value, flags=re.IGNORECASE)
    value = re.sub(r"^banners/", "", value, flags=re.IGNORECASE)
    return value.lstrip("/")


def sort_name(name: str | None) -> str:
    """v1 SortName strips the leading article so 'The Wire' files under W."""
    if not name:
        return ""
    lowered = name.lower()
    for prefix in _KEY_PREFIXES:
        if lowered.startswith(prefix):
            return name[len(prefix) :]
    return name


_STATUS_TEXTS: dict[int, str] = {
    1: "Continuing",
    2: "Ended",
    3: "Canceled",
    4: "In Production",
    5: "Planned",
    6: "Retired",
}


def status_text(status: object) -> str:
    """v4 reports status as an object/string/id; v1 expects the literal words.

    Matters because GetUpdates.cs:59 filters on `Status != "Ended"`.
    """
    if isinstance(status, dict):
        raw = status.get("name") or status.get("status") or status.get("id")
        status = raw
    if isinstance(status, str):
        text = status.strip()
        return text[:1].upper() + text[1:] if text else ""
    if isinstance(status, bool):
        return ""
    if isinstance(status, int):
        return _STATUS_TEXTS.get(status, "")
    return ""


# Authoritative shape (v4-swagger.yml -> components.schemas.SeriesAirsDays):
#   { monday: bool, tuesday: bool, wednesday: bool, thursday: bool, friday: bool,
#     saturday: bool, sunday: bool }
# Older/alternative payloads have been seen carrying a bitmask int or a bare weekday string,
# so those spellings are tolerated too -- but the boolean object is the contract.
_DAY_KEYS: tuple[tuple[str, str], ...] = (
    ("monday", "Mon"),
    ("tuesday", "Tue"),
    ("wednesday", "Wed"),
    ("thursday", "Thu"),
    ("friday", "Fri"),
    ("saturday", "Sat"),
    ("sunday", "Sun"),
)

_BIT_TO_DAY: tuple[tuple[int, str], ...] = (
    (1, "Mon"),
    (2, "Tue"),
    (4, "Wed"),
    (8, "Thu"),
    (16, "Fri"),
    (32, "Sat"),
    (64, "Sun"),
)


def airs_day(airs_days: object) -> str:
    """v1 Airs_DayOfWeek is a single short weekday name; v4 can report several days.

    Multi-day shows collapse to "Any": v1 cannot express more than one day, and returning ""
    would blank the plugin's airing-day display entirely.
    """
    if isinstance(airs_days, dict):
        # SeriesAirsDays: boolean per weekday.
        if any(key in airs_days for key, _ in _DAY_KEYS):
            days = [day for key, day in _DAY_KEYS if airs_days.get(key)]
            if len(days) == 1:
                return days[0]
            return "Any" if days else ""
        # Defensive: some payloads nest the value.
        nested = airs_days.get("value") or airs_days.get("days") or airs_days.get("id")
        return airs_day(nested) if nested is not None else ""

    if isinstance(airs_days, str):
        token = airs_days.strip()
        if not token or token.lower() in {"x", "any", "unknown"}:
            return "Any" if token.lower() == "any" else ""
        normalised = token.lower()
        for key, day in _DAY_KEYS:
            if normalised.startswith(key[:3]):
                return day
        return token[:3].title()

    if isinstance(airs_days, int) and not isinstance(airs_days, bool):
        mask = airs_days & 0x7F
        days = [day for bit, day in _BIT_TO_DAY if mask & bit]
        if len(days) == 1:
            return days[0]
        return "Any" if days else ""

    return ""


def remote_id(remote_ids: list[dict] | None, *source_names: str) -> str:
    """Pull an IMDB/zap2it/trakt id out of v4's RemoteID records."""
    wanted = {name.lower() for name in source_names}
    for record in remote_ids or []:
        if not isinstance(record, dict):
            continue
        source = str(record.get("sourceName") or "").lower()
        if source in wanted:
            value = record.get("id")
            if value:
                return str(value)
    return ""


def genres_text(genres: list[dict] | None) -> str:
    """v1 Genre is pipe-separated (DBSeries.cs:52 FieldsRequiringSplit)."""
    values = []
    for genre in genres or []:
        if isinstance(genre, dict):
            name = genre.get("name")
            if name:
                values.append(str(name))
        elif genre:
            values.append(str(genre))
    return "|".join(values)


def aliases_text(aliases: list | None) -> str:
    """v1 AliasNames is pipe-separated and participates in the plugin's fuzzy match (GetSeries.cs:63-69)."""
    values = []
    for alias in aliases or []:
        if isinstance(alias, dict):
            name = alias.get("name")
            if name:
                values.append(str(name))
        elif alias:
            values.append(str(alias))
    return "|".join(values)

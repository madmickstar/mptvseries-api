"""Mapping-layer tests: the pure functions that decide whether artwork is visible to the plugin."""

from __future__ import annotations

import pytest

from conftest import load_fixture
from mptvseries_api.mapping import (
    BANNER_FANART,
    BANNER_POSTER,
    BANNER_SEASON,
    BANNER_SERIES,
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


@pytest.mark.parametrize(
    ("name", "width", "height", "includes_text", "expected_type", "expected_style"),
    [
        # Exact matches from /artwork/types.
        ("Series", 1280, 720, False, BANNER_SERIES, "blank"),
        ("Widebanner", 1280, 215, False, BANNER_SERIES, "graphical"),
        ("Poster", 1000, 1500, None, BANNER_POSTER, None),
        ("Season", 1000, 1400, None, BANNER_SEASON, "season"),
        ("Seasonbanner", 1280, 215, None, BANNER_SEASON, "seasonwide"),
        ("Background", 1920, 1080, None, BANNER_FANART, None),
        # Compound names must not be dropped: v4 labels them "Series Background".
        ("Series Background", 1920, 1080, None, BANNER_FANART, None),
        ("Series Banner", 1280, 720, True, BANNER_SERIES, "text"),
        # Case/spacing insensitivity.
        ("series background", 1920, 1080, None, BANNER_FANART, None),
        ("  Poster  ", 1000, 1500, None, BANNER_POSTER, None),
        # Style comes from the NAME, never from the aspect ratio. The pair below is the F2 rule measured
        # at both ends: 'seasonwide' is what GetBanner.cs:337-338 RemoveAll deletes outright (comment
        # "we dont support season widebanners"), so it must only ever come from a name that literally
        # says wide. Deriving it from `width > height` labelled every 758x140 season banner for deletion.
        ("Season", 1280, 215, None, BANNER_SEASON, "season"),
        ("Season", 1000, 1400, None, BANNER_SEASON, "season"),
        ("Seasonbanner", 758, 140, None, BANNER_SEASON, "seasonwide"),
    ],
)
def test_artwork_shape(name, width, height, includes_text, expected_type, expected_style) -> None:
    shape = artwork_shape(name, width, height, includes_text)
    assert shape is not None, f"{name!r} should map to a legacy banner bucket"
    assert shape.banner_type == expected_type
    assert shape.banner_type2 == expected_style


@pytest.mark.parametrize(
    "name",
    [
        "Logo",
        "Clearart",
        "Clear Logo",
        "Episode",  # episode thumbs are delivered via <filename>, not banners.xml
        "Headshot",
        "Promo",
        "",
        None,
        "SomethingUnusable",  # no substring rule and no geometry signal
    ],
)
def test_artwork_shape_drops_unusable(name) -> None:
    assert artwork_shape(name, None, None, None) is None


def test_seasonid_moves_a_poster_shaped_record_into_the_season_bucket() -> None:
    """F1: the type name cannot carry the level, so the record has to.

    Measured live on 81189: 'Poster' is id 2 (45 records, none with a seasonId) AND id 7 (154 records,
    all with one). artwork_types_to_lookup collapses both to the string 'Poster', and _NAME_SHAPES then
    sends 154 season posters into BannerType='poster' — invisible to GetBanner.cs:207's
    `Banner[BannerType='season']` select, which is the whole defect. The name here is the live one.
    """
    shape = artwork_shape("Poster", 680, 1000, None, ArtworkEvidence(season_id=30439))
    assert shape is not None
    assert (shape.banner_type, shape.banner_type2, shape.is_season) == (BANNER_SEASON, "season", True)

    # The same name without the evidence stays a series poster: nothing about 'Poster' changed.
    plain = artwork_shape("Poster", 680, 1000, None)
    assert plain is not None and plain.banner_type == BANNER_POSTER and not plain.is_season


def test_seasonid_never_moves_a_wide_record_out_of_the_series_bucket() -> None:
    """Decision (ii), measured rather than asserted: the 34 type-6 season banners stay where they are.

    'Banner' is id 1 AND id 6 upstream; all 34 id-6 records carry a seasonId and every one is 758x140.
    Moving them would put landscape strips into the plugin's season POSTER gallery (`"seasons/" +
    filename`, GetBanner.cs:491) among 680x1000 posters, where the ArtworkLimitSeasonPosters cap of 2
    (:340-354) ranks by language + RatingCount (GetBanner.cs:57-79) and we emit `<RatingCount />` empty.
    A strip could displace a real season poster. Leaving them series/graphical moves nothing out of a
    bucket the plugin reads into one it deletes.
    """
    shape = artwork_shape("Banner", 758, 140, None, ArtworkEvidence(season_id=30441))
    assert shape is not None
    assert (shape.banner_type, shape.banner_type2, shape.is_season) == (BANNER_SERIES, "graphical", False)

    # A poster-shaped record with a seasonId but unknown geometry cannot be judged landscape: it moves.
    shape = artwork_shape("Poster", None, None, None, ArtworkEvidence(season_id=30441))
    assert shape is not None and shape.banner_type == BANNER_SEASON


def test_unsupported_name_keeps_veto_power_over_a_seasonid() -> None:
    """The drop list runs BEFORE the seasonId rule, in both directions.

    A logo or clearart that happens to carry a seasonId must not be smuggled in as a season poster —
    the plugin has no bucket for it and a BannerType its SelectNodes predicates never match is noise.
    'Episode' matters specifically: live type id 7 is named 'Poster', but our OLD fixture called id 7
    'Episode', so the suite had been certifying that the exact class being fixed should be dropped.
    """
    for name in ("Logo", "Clearart", "Clear Logo", "Episode"):
        shape = artwork_shape(name, 680, 1000, None, ArtworkEvidence(season_id=30439))
        assert shape is None, f"{name!r} with a seasonId should still be dropped"


def test_seasonid_does_not_rescue_an_unknown_name_from_geometry() -> None:
    """A seasonId moves a POSTER-shaped record; it does not invent a bucket for an unrecognised name.

    Measured: with an unknown type name, 680x1000 fails `width >= 2*height` and 400x578 fails it too, so
    the geometry fallback answers None and only 758x140 survives (as series/graphical). The evidence
    rule runs on the resolved shape, so an unresolvable name stays dropped instead of becoming a season
    row with nothing to say about itself.
    """
    assert artwork_shape("SomethingUnusable", 680, 1000, None, ArtworkEvidence(season_id=30439)) is None


def test_unknown_type_falls_back_to_geometry() -> None:
    """An artwork type we have never seen should still land in a bucket the plugin reads."""
    wide = artwork_shape("CustomThing", 1920, 400, False)
    assert wide is not None and wide.banner_type == BANNER_SERIES

    tall = artwork_shape("CustomThing", 600, 1500, None)
    assert tall is not None and tall.banner_type == BANNER_POSTER


def test_relative_artwork_path() -> None:
    """Paths are concatenated onto `{mirrorpath}//banners/` (DBOnlineMirrors.cs:176 + OnlineAPI.cs:305).

    An absolute URL would double the scheme; keeping a `banners/` prefix would duplicate the
    segment and produce .../banners/banners/... which 404s.
    """
    long_url = "https://artworks.thetvdb.com/banners/v4/series/7880/posters/a.jpg"
    assert relative_artwork_path(long_url) == "v4/series/7880/posters/a.jpg"

    shorter_url = "http://artworks.thetvdb.com/banners/_cache/x/y.jpg"
    assert relative_artwork_path(shorter_url) == "_cache/x/y.jpg"

    prefixed = "banners/episodes/7880-25/images/z.jpg"
    assert relative_artwork_path(prefixed) == "episodes/7880-25/images/z.jpg"
    assert relative_artwork_path("/episodes/a/b.jpg") == "episodes/a/b.jpg"
    assert relative_artwork_path("") == ""
    assert relative_artwork_path(None) == ""


def test_relative_artwork_path_is_idempotent() -> None:
    once = relative_artwork_path("https://artworks.thetvdb.com/banners/v4/series/7880/posters/a.jpg")
    assert relative_artwork_path(once) == once


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({"id": 2, "name": "Ended"}, "Ended"),
        ({"id": 1, "name": "Continuing"}, "Continuing"),
        ({"id": 3, "name": "Canceled"}, "Canceled"),
        ("ended", "Ended"),
        (2, "Ended"),
        (99, ""),
        (None, ""),
        ({}, ""),
    ],
)
def test_status_text(raw, expected) -> None:
    # GetUpdates.cs:59 filters on Status != "Ended", so the literal word matters.
    assert status_text(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Authoritative SeriesAirsDays shape: one boolean per weekday.
        ({"monday": False, "sunday": True}, "Sun"),
        ({"thursday": True}, "Thu"),
        ({"wednesday": True, "thursday": True}, "Any"),  # v1 cannot express two days
        ({"monday": False, "tuesday": False}, ""),
        # Tolerated legacy/alternative spellings.
        (8, "Thu"),
        (1, "Mon"),
        (32, "Sat"),  # would collapse to "" under a naive 0xF mask
        (64, "Sun"),  # ...and so would this one
        (32 | 64, "Any"),
        (0, ""),
        ({"value": 64}, "Sun"),
        ("Monday", "Mon"),
        ("Sunday", "Sun"),
        ("x", ""),
        (None, ""),
    ],
)
def test_airs_day(raw, expected) -> None:
    assert airs_day(raw) == expected


def test_sort_name_strips_leading_articles() -> None:
    assert sort_name("The Wire") == "Wire"
    assert sort_name("A Series Called Fred") == "Series Called Fred"
    assert sort_name("Breaking Bad") == "Breaking Bad"
    assert sort_name("") == ""
    assert sort_name(None) == ""


def test_pipe_separated_fields() -> None:
    # Genre and Actors are in DBSeries.cs:52 FieldsRequiringSplit / split at TVSeriesPlugin.cs:2050.
    assert genres_text([{"id": 1, "name": "Drama"}, {"id": 3, "name": "Crime"}]) == "Drama|Crime"
    assert genres_text([]) == ""
    assert genres_text(None) == ""
    assert aliases_text([{"language": "eng", "name": "BB"}, {"name": "Full Service"}]) == "BB|Full Service"


def test_remote_id_lookup() -> None:
    remote_ids = [
        {"id": "tt0903747", "type": 1, "sourceName": "imdb"},
        {"id": "allv002845", "type": 2, "sourceName": "zap2it"},
    ]
    assert remote_id(remote_ids, "imdb") == "tt0903747"
    assert remote_id(remote_ids, "IMDB") == "tt0903747"
    assert remote_id(remote_ids, "trakt") == ""
    assert remote_id(None, "imdb") == ""


def test_artwork_types_to_lookup_from_fixture() -> None:
    records = load_fixture("artwork_types.json")["data"]
    lookup = artwork_types_to_lookup(records)
    assert lookup[1] == "Banner"
    assert lookup[3] == "Background"
    assert lookup[22] == "ClearArt"  # compound/multi-word names survive round-tripping


def test_artwork_type_table_carries_the_name_collision_that_causes_the_defect() -> None:
    """The fixture is pinned to what /artwork/types actually answers, collision included.

    Measured live for series 81189 (344 records): 1 Banner(23), 2 Poster(45), 3 Background(55),
    5 Icon(7), 6 Banner(34), 7 Poster(154), 22 ClearArt(17), 23 ClearLogo(9). The earlier fixture was
    fiction on 11 of 12 ids (it invented a type 5 named 'Season' and called id 7 'Episode'), and 303
    tests passed against it — trap 40 at scale: a fixture that models what we hoped for can never
    disagree with the code.

    The duplicated names are not noise to be tidied away. They ARE the mechanism: the id->name lookup at
    series.py discards a distinction upstream already made, so the collision must stay visible in a
    fixture for a test to assert against it.
    """
    records = load_fixture("artwork_types.json")["data"]
    lookup = artwork_types_to_lookup(records)

    names_by_id = {int(record["id"]): record["name"] for record in records}
    assert names_by_id == {
        1: "Banner",
        2: "Poster",
        3: "Background",
        5: "Icon",
        6: "Banner",
        7: "Poster",
        22: "ClearArt",
        23: "ClearLogo",
    }, names_by_id

    # 'Banner' and 'Poster' each answer at two levels. If a future edit renames one to make the table
    # look tidier, the fixture has stopped describing upstream and the season/series collapse becomes
    # untestable again.
    levels: dict[str, list[int]] = {}
    for type_id, name in names_by_id.items():
        levels.setdefault(name, []).append(type_id)
    assert sorted(levels["Banner"]) == [1, 6], levels
    assert sorted(levels["Poster"]) == [2, 7], levels
    assert lookup[1] == lookup[6] and lookup[2] == lookup[7], "the lookup must keep collapsing the ids"


def test_artwork_records_and_the_type_table_cannot_drift_apart() -> None:
    """Fixture honesty guard: the two fixtures describe one population, so they must agree.

    Every artwork record's `type` is documented upstream as "the ids from the /artwork/types endpoint"
    (v4-swagger.yml ArtworkBaseRecord/ArtworkExtendedRecord). Before this guard, series_extended.json
    carried type 4 and type 5 records against a table where 4 did not exist and 5 meant 'Icon' — a
    disagreement no test could see because each fixture was only ever read on its own.
    """
    type_names = artwork_types_to_lookup(load_fixture("artwork_types.json")["data"])
    data = load_fixture("series_extended.json")["data"]
    artworks = data["artworks"]
    season_ids = {season["id"] for season in data["seasons"] if isinstance(season, dict)}

    for artwork in artworks:
        assert artwork["type"] in type_names, (
            f"artwork {artwork['id']} has type {artwork['type']!r}, absent from the type table"
        )
        # seasonId is either null or a real season of THIS series (ArtworkExtendedRecord.seasonId).
        assert artwork["seasonId"] is None or artwork["seasonId"] in season_ids, artwork
        # Measured U = 0: no artwork URL for 81189 contains /v4/seasons/. A fixture that invented one
        # would be asserting a signal upstream does not send.
        assert "/v4/seasons/" not in artwork["image"], artwork["image"]

    season_bearing = [a for a in artworks if a["seasonId"] is not None]
    assert season_bearing, "the fixture must keep at least one season-bearing record"
    # The tripwire class: a POSTER-named record carrying a seasonId. Upstream really sends this (154 rows
    # on 81189); the old fixture called it 'Episode' and our own drop list discarded it.
    assert any(type_names[a["type"]] == "Poster" for a in season_bearing), season_bearing

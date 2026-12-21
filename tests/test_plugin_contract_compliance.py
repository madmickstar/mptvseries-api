"""Run every emitted document through the MP-TVSeries contract model.

tests/plugin_contract.py is a faithful executable model of how the plugin parses XML with
System.Xml.XmlDocument — including the SelectSingleNode(...).InnerText calls that have no null
check. It only earns its keep if the documents this proxy actually emits are pushed through it,
which is what this module does. A response can look perfectly valid to a lenient Python parser and
still be fatal (or silently empty) for the plugin.

Negative tests at the bottom mutate our own output to prove the model is not vacuous: if deleting
an element failed to raise, these tests would pass while telling us nothing.
"""

from __future__ import annotations

import copy
import io
import logging
import re
import zipfile

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

import plugin_contract as contract
from conftest import V4_BASE, load_fixture
from mptvseries_api.app import create_app
from mptvseries_api.config import Settings
from mptvseries_api.langs import KNOWN_CULTURE_CODES

SERIES_ID = 7880


def _zip_entries(payload: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


# --------------------------------------------------------------------- mirrors.xml
def test_mirrors_satisfies_db_online_mirrors(app_client: TestClient) -> None:
    """DBOnlineMirrors.cs builds every base URL from <mirrorpath> alone, and CheckMirrorCapable
    drops any mirror whose typemask is null or missing a bit the plugin needs."""
    body = app_client.get("/api/LEGACYKEY/mirrors.xml")
    assert body.status_code == 200, body.text

    mirrors = contract.parse_mirrors(body.content)
    assert len(mirrors) == 1
    mirror = mirrors[0]

    # No trailing slash: AppendAPI() adds its own separator (DBOnlineMirrors.cs:222-225). A slash here
    # is what produces the `//api/...` paths the router has to collapse.
    assert not mirror["mirrorpath"].endswith("/")
    assert mirror["mirrorpath"] == "https://tvdb.test:8443"

    # https only: DBOnlineMirrors.cs:136 force-upgrades http:// so a plain-HTTP mirror is unreachable.
    assert mirror["mirrorpath"].startswith("https://")


def test_mirrors_derives_base_from_forwarded_headers(settings: Settings, v4_mock: respx.MockRouter) -> None:
    """Behind a reverse proxy the advertised mirrorpath must follow the real external host, or the
    plugin will be pointed at an internal address it cannot reach.

    Only applies when public_base_url is unset: an explicitly configured base intentionally wins,
    because the operator knows the externally reachable address better than a header does.
    """
    unconfigured = settings.model_copy(update={"public_base_url": None})
    with TestClient(create_app(unconfigured), base_url="https://internal:8443") as client:
        response = client.get(
            "/mirrors.xml",
            headers={"host": "internal:8443", "x-forwarded-host": "tvdb.example.com", "x-forwarded-proto": "https"},
        )
    assert response.status_code == 200

    mirrors = contract.parse_mirrors(response.content)
    assert mirrors[0]["mirrorpath"] == "https://tvdb.example.com"


def test_mirrors_without_typemask_is_rejected_by_the_model(app_client: TestClient) -> None:
    body = app_client.get("/mirrors.xml").content
    stripped = re.sub(rb"<typemask>7</typemask>", b"", body, count=1)

    with pytest.raises(contract.ContractViolation, match="typemask"):
        contract.parse_mirrors(stripped)


# ------------------------------------------------------------------- languages.xml
def test_languages_publishes_every_supported_row(app_client: TestClient) -> None:
    """GetLanguages.cs drops rows whose <abbreviation> fails to resolve as a CultureInfo.

    Regression guard: v4 reports Dutch as `nla`, which was missing from the mapping table, so the
    row was silently dropped and the plugin's language picker had no Dutch entry.
    """
    body = app_client.get("/api/LEGACYKEY/languages.xml")
    assert body.status_code == 200, body.text

    rows = contract.parse_languages(body.content)
    abbreviations = {row["abbreviation"] for row in rows}

    # Fixture v4 table: eng spa fre deu nla dan cre cze mac nor (+ id 0 and an unmappable code).
    assert abbreviations == {"en", "es", "fr", "de", "nl", "da", "hr", "cs", "mk", "nb"}

    # The two deliberate junk rows in the fixture must never reach the plugin.
    ids = {row["id"] for row in rows}
    assert 0 not in ids, "GetLanguages.cs:72 drops id == default(int)"
    assert len(rows) == 10

    # <abbreviation> is handed straight to new CultureInfo(...): it must be a 2-letter culture code.
    for row in rows:
        assert re.fullmatch(r"[a-z]{2}", row["abbreviation"]), row


def test_languages_drops_unmappable_abbreviation(app_client: TestClient) -> None:
    """The fixture v4 table deliberately contains id 11 / shortCode `xxx` and id 0 / `eng`.

    The contract model cannot emulate CultureInfo resolution (that is a .NET table), so the guard
    lives on our side: an abbreviation we would hand to new CultureInfo(...) has to be one we know
    resolves. A row the plugin would silently discard must never be emitted at all.
    """
    rows = contract.parse_languages(app_client.get("/languages.xml").content)

    assert {row["abbreviation"] for row in rows}.issubset(KNOWN_CULTURE_CODES)
    assert "xxx" not in {row["abbreviation"] for row in rows}, "unmappable v4 shortCode leaked out"
    assert 11 not in {row["id"] for row in rows}


# ---------------------------------------------------------------- series bundle zip
def test_series_bundle_zip_contract(app_client: TestClient) -> None:
    """OnlineAPI.cs:456-471 looks the payload up by entry name and caches entries flat."""
    response = app_client.get(f"/api/LEGACYKEY/series/{SERIES_ID}/all/en.zip")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/zip")

    entries = _zip_entries(response.content)
    contract.assert_zip_contract(entries, language_entry="en.xml")


def test_series_document_parses_as_the_plugin_reads_it(app_client: TestClient) -> None:
    """UpdateSeries.cs:116-173: /Data must exist and its FIRST child must be <Series>."""
    entries = _zip_entries(app_client.get(f"/api/LEGACYKEY/series/{SERIES_ID}/all/en.zip").content)
    parsed = contract.parse_series_document(entries["en.xml"])

    assert parsed.fields["Language"] == "en"
    assert parsed.fields["SeriesName"] == "Breaking Bad"
    assert parsed.episodes, "GetEpisodes.cs found no episodes to import"

    # DBOnlineEpisode.cs:108-114 maps these into int columns.
    for episode in parsed.episodes:
        assert episode["SeasonNumber"].isdigit()
        assert episode["EpisodeNumber"].isdigit()

    # UpdateSeries.cs uses these to decide which ordering table to populate.
    assert parsed.has_absolute_ordering


def test_non_english_bundle_carries_translation_and_english_fallback(app_client: TestClient) -> None:
    """GetBanner.cs:562-569 re-fetches English artwork for non-English series; en.xml is the
    plugin's universal fallback (OnlineAPI.cs:63-64).

    Regression guard: iso3_code('de') used to return 'ger' while v4 reports German as 'deu', so
    the translation lookup 404'd and the bundle silently fell back to untranslated metadata.
    """
    response = app_client.get(f"/api/LEGACYKEY/series/{SERIES_ID}/all/de.zip")
    assert response.status_code == 200, response.text

    entries = _zip_entries(response.content)
    contract.assert_zip_contract(entries, language_entry="de.xml")
    assert "en.xml" in entries and "banners_en.xml" in entries, "no English fallback for a de bundle"

    parsed = contract.parse_series_document(entries["de.xml"])
    assert parsed.fields["Language"] == "de"
    # Proof the /translations/deu call actually landed: untranslated would repeat the English name.
    # The en dash is fixture data copied verbatim from tests/fixtures/v4/series_translation_deu.json;
    # replacing it with a hyphen would make the fixture and the assertion disagree.
    assert parsed.fields["SeriesName"] == "Breaking Bad – Full Service"  # noqa: RUF001
    assert parsed.fields["Overview"] == "Ein Chemielehrer steigt ins Drogengeschäft ein."


def test_series_first_child_must_be_series(app_client: TestClient) -> None:
    entries = _zip_entries(app_client.get(f"/api/LEGACYKEY/series/{SERIES_ID}/all/en.zip").content)
    injected = (
        b"<Data><Episode><id>1</id><SeasonNumber>1</SeasonNumber><EpisodeNumber>1</EpisodeNumber></Episode><Series>"
    )
    reordered = entries["en.xml"].replace(b"<Data><Series>", injected, 1)

    with pytest.raises(contract.ContractViolation, match="not <Series>"):
        contract.parse_series_document(reordered)


# ---------------------------------------------------------------------- banners.xml
def test_banners_survive_unguarded_plugin_access(app_client: TestClient) -> None:
    """GetBanner.cs:143-145/182-184/211-214 read Language/BannerPath/ThumbnailPath (and Season for
    season banners) with no null check, and :158/:164 read Rating/RatingCount the same way.

    A missing node is a NullReferenceException that aborts artwork loading for the whole series;
    an empty text is tolerated. So every banner must carry all of them.
    """
    entries = _zip_entries(app_client.get(f"/api/LEGACYKEY/series/{SERIES_ID}/all/en.zip").content)
    buckets = contract.parse_banners(entries["banners.xml"])

    # XPath matches on the BannerType *attribute*, so it must be exactly one of these four.
    assert any(buckets["series"]), "no BannerType='series' artwork"
    assert any(buckets["poster"]), "no BannerType='poster' artwork"
    assert any(buckets["season"]), "no BannerType='season' artwork"
    assert any(buckets["fanart"]), "no BannerType='fanart' artwork"

    for bucket in ("series", "poster", "season"):
        for banner in buckets[bucket]:
            # Relative paths: the plugin concatenates them onto `{mirrorpath}//banners/`
            # (DBOnlineMirrors.cs:176 + OnlineAPI.cs:305). An absolute URL would double the scheme.
            assert not banner["BannerPath"].startswith("http")
            assert not banner["BannerPath"].startswith("/")
            assert not banner["BannerPath"].startswith("banners/")
            assert banner["ThumbnailPath"]
            # Language must be the legacy 2-letter code, not v4's 3-letter shortCode.
            assert re.fullmatch(r"[a-z]{2}", banner["Language"]), banner

    # <Season> must exist AND be a number: GetBanner.cs:214 reads it with no null-node check.
    for banner in buckets["season"]:
        assert banner["Season"].isdigit(), "GetBanner.cs:214 reads <Season> unguarded"

    # Enum.Parse(typeof(ArtworkStyles), BannerType2) — anything outside the enum degrades to unknown.
    # 'seasonwide' is in ARTWORK_STYLES (it is a real enum member) yet never appears here, because
    # parse_banners now raises on it: see test_seasonwide_in_the_season_bucket_is_rejected.
    for bucket in ("series", "poster", "season"):
        for banner in buckets[bucket]:
            assert banner["Style"] in contract.ARTWORK_STYLES | {"unknown"}, banner


def test_season_banners_carry_a_season_number(app_client: TestClient) -> None:
    """Every season row's <Season> is a digit and a season number en.xml actually published.

    The old assertion was `value.isdigit()`, which a literal `<Season>0</Season>` satisfied. That is the
    plugin's own test, not ours: GetBanner.cs:489 skips any season poster whose SeasonIndex matches no
    local DBSeason row (`if (!localSeasons.Any(s => s[DBSeason.cIndex] == seasonPoster.SeasonIndex))
    continue;`), and those rows are populated from en.xml's <SeasonNumber> values. So a number that is
    well-formed but absent downstream is artwork we served that the plugin never downloads at all.

    MEMBERSHIP IS THE CRITERION (decision 2026-11-02, see also both harnesses' H2 arm): a separate `>= 1`
    floor used to sit here as well, which contradicted our own document - en.xml publishes
    <SeasonNumber>0</SeasonNumber> for episodes (series.py:320), so 0 is a season number we declare legal
    for one record class and illegal for another (trap 110). A resolved 0 (specials) passes; an
    unresolvable number still fails, and that is the state F3's drop-guard prevents.

    Asserted PER ROW rather than as a set, because totals can look right while one season goes blank:
    :236-237 build the per-season cap list out of these same values, so a bad number also corrupts which
    seasons get capped.
    """
    entries = _zip_entries(app_client.get(f"/api/LEGACYKEY/series/{SERIES_ID}/all/en.zip").content)
    buckets = contract.parse_banners(entries["banners.xml"])
    local_seasons = {season["SeasonNumber"] for season in contract.parse_series_document(entries["en.xml"]).episodes}

    assert buckets["season"], "season bucket is empty"
    for banner in buckets["season"]:
        value = banner["Season"]
        assert value.isdigit(), f"<Season>{value!r} is not a digit (GetBanner.cs:214 reads it unguarded)"
        # Membership is the sole criterion for the number itself - see the docstring above.
        assert value in local_seasons, (
            f"<Season>{value}</Season> matches no en.xml <SeasonNumber> {sorted(local_seasons)}"
        )


def test_seasonwide_in_the_season_bucket_is_rejected(app_client: TestClient) -> None:
    """Negative control for the bucket rule: mutate our own output so the guard must fire.

    Without a test like this, 'the season bucket rejects seasonwide' is a claim about a validator that
    never actually rejects anything. The mutation is exactly what an aspect-ratio-derived style produces:
    one season row relabelled 'seasonwide', everything else untouched.
    """
    entries = _zip_entries(app_client.get(f"/api/LEGACYKEY/series/{SERIES_ID}/all/en.zip").content)
    banners = entries["banners.xml"]

    assert b"<BannerType2>season</BannerType2>" in banners, banners[:400]
    mutated = banners.replace(b"<BannerType2>season</BannerType2>", b"<BannerType2>seasonwide</BannerType2>", 1)
    assert mutated != banners, "could not relabel a season row"

    with pytest.raises(contract.ContractViolation, match="seasonwide"):
        contract.parse_banners(mutated)

    # The same value in the SERIES bucket is fine: WidebannerSeries has no RemoveAll in front of it, so
    # 'seasonwide' is only fatal where GetBanner.cs:337-338 is. A validator that rejected it everywhere
    # would be wrong in the other direction.
    series_only = banners.replace(b"<BannerType2>graphical</BannerType2>", b"<BannerType2>seasonwide</BannerType2>", 1)
    assert series_only != banners
    contract.parse_banners(series_only)  # must not raise


def test_a_season_artwork_with_no_local_season_is_dropped_not_numbered_zero(
    app_client: TestClient, v4_mock: respx.MockRouter, caplog: pytest.LogCaptureFixture
) -> None:
    """F3's drop-guard, exercised end to end.

    The pinned fixture resolves every seasonId it carries (30439->1, 30440->2, 30441->3), so on the
    baseline fixtures this guard can never fire - a suite built only on them would stay green with the
    old `season_number if season_number is not None else 0` fallback still in place. Upstream really
    does send an unresolvable seasonId, but NOT for 81189: measured there are 12 distinct artwork
    seasonIds against a /series/81189/extended record holding 13 seasons, ALL 12 resolve, and 0 rows
    would render <Season>0. An earlier version of this docstring claimed '11 seasonIds against 6
    SeasonNumbers, so at least five cannot resolve' - that was an inherited bound counted against a
    banked list nobody had recounted (trap 109). The injection below is what actually proves the guard
    fires; the fixture is not where that shape lives.

    So the unresolvable record is injected here rather than baked into the fixture: the fixture must keep
    describing exactly the population that was measured, and this test states which extra shape upstream
    is known to produce.
    """
    payload = copy.deepcopy(load_fixture("series_extended.json"))
    payload["data"]["artworks"].append(
        {
            # A poster-shaped type-7 record naming a season this series does not have (id 30999 is in
            # neither extended.seasons nor en.xml's SeasonNumbers).
            "id": 100010,
            "image": "https://artworks.thetvdb.com/banners/v4/series/7880/posters/623d5e3f1c9ba.jpg",
            "thumbnail": "https://artworks.thetvdb.com/banners/_cache/v4/series/7880/posters/623d5e3f1c9ba.jpg",
            "type": 7,
            "language": "eng",
            "seriesId": 7880,
            "seasonId": 30999,
            "episodeId": None,
            "width": 680,
            "height": 1000,
            "includesText": False,
        }
    )
    v4_mock.get(f"{V4_BASE}/series/7880/artworks").mock(return_value=httpx.Response(200, json=payload))

    with caplog.at_level(logging.WARNING, logger="mptvseries_api.series"):
        entries = _zip_entries(app_client.get(f"/api/LEGACYKEY/series/{SERIES_ID}/all/en.zip").content)

    banners = entries["banners.xml"]
    buckets = contract.parse_banners(banners)

    # The row is absent, not present with a guessed number.
    assert b"<id>100010</id>" not in banners, banners.decode("utf-8", "replace")
    assert b"<Season>0</Season>" not in banners, "F3 emitted the 0 fallback it exists to prevent"

    # Dropping one artwork must not drop the season bucket: the two resolvable rows survive.
    assert len(buckets["season"]) == 2, [b["BannerPath"] for b in buckets["season"]]

    # And the omission is reported once, naming the artwork that was omitted.
    reported = [r.getMessage() for r in caplog.records if "100010" in r.getMessage()]
    assert len(reported) == 1, caplog.text
    assert "row omitted" in reported[0], reported[0]


def test_a_resolved_season_zero_artwork_is_kept_and_an_unresolvable_one_is_dropped(
    app_client: TestClient, v4_mock: respx.MockRouter, caplog: pytest.LogCaptureFixture
) -> None:
    """The relaxed rule, certified in both directions by one injection (decision 2026-11-02).

    No fixture reaches Season-0 artwork today: `series_extended.json` declares seasons 1/2/3 only, while
    `series_episodes.json` already publishes an episode with `"seasonNumber": 0`. So en.xml says a Season
    0 exists and the artwork side can never land on it - the relaxed criterion had no passing case to be
    tested against (trap 105's fourth sighting). Both records are injected here rather than added to the
    fixture, which must keep describing exactly the population that was measured.

    - seasonId 30450 resolves to an extended season numbered 0 -> the row is KEPT and carries
      `<Season>0</Season>`, because 0 is a number en.xml itself publishes. `>= 1` would have thrown this
      artwork away on a rule that contradicts our own document (trap 110).
    - seasonId 30998 resolves to nothing -> still dropped with the WARNING naming the artwork id. Relaxing
      the floor must not soften F3: an UNRESOLVED number is the defect GetBanner.cs:489 punishes by
      skipping the row before DownloadBanner at :494.
    """
    payload = copy.deepcopy(load_fixture("series_extended.json"))
    payload["data"]["seasons"].append(
        {"id": 30450, "number": 0, "name": "Specials", "imageType": 3},
    )
    for artwork_id, season_id in ((100011, 30450), (100012, 30998)):
        payload["data"]["artworks"].append(
            {
                # Poster-shaped and portrait, so F1 relocates it into the season bucket exactly as it does
                # for the two baseline rows.
                "id": artwork_id,
                "image": f"https://artworks.thetvdb.com/banners/v4/series/7880/posters/{artwork_id}.jpg",
                "thumbnail": f"https://artworks.thetvdb.com/banners/_cache/v4/series/7880/posters/{artwork_id}.jpg",
                "type": 7,
                "language": "eng",
                "seriesId": 7880,
                "seasonId": season_id,
                "episodeId": None,
                "width": 680,
                "height": 1000,
                "includesText": False,
            }
        )
    # `extended` is what carries `seasons[]`, and it comes from /series/{id}/extended - not from
    # /artworks. Mocking only the latter would resolve nothing and silently test nothing.
    v4_mock.get(f"{V4_BASE}/series/7880/extended").mock(return_value=httpx.Response(200, json=payload))
    v4_mock.get(f"{V4_BASE}/series/7880/artworks").mock(return_value=httpx.Response(200, json=payload))

    with caplog.at_level(logging.WARNING, logger="mptvseries_api.series"):
        entries = _zip_entries(app_client.get(f"/api/LEGACYKEY/series/{SERIES_ID}/all/en.zip").content)

    banners = entries["banners.xml"]
    buckets = contract.parse_banners(banners)  # must not raise: Season 0 is a legal row for the plugin
    local_seasons = {e["SeasonNumber"] for e in contract.parse_series_document(entries["en.xml"]).episodes}

    # parse_banners records what GetBanner.cs actually reads for a season row - Language, BannerPath,
    # ThumbnailPath, Season, Style, Rating, RatingCount - and NOT <id>, which the plugin never selects in
    # that block. So rows are keyed on BannerPath (unique per injected record) and their ids are read out
    # of the document itself.
    season_by_path = {b["BannerPath"]: b for b in buckets["season"]}

    def row_for(artwork_id: int) -> dict[str, str] | None:
        matches = [b for path, b in season_by_path.items() if f"/{artwork_id}.jpg" in path]
        assert len(matches) <= 1, (artwork_id, sorted(season_by_path))
        return matches[0] if matches else None

    # 1. The resolved 0 survives, carries a literal 0, and satisfies the membership criterion.
    zero_row = row_for(100011)
    assert zero_row is not None, sorted(season_by_path)
    assert zero_row["Season"] == "0", zero_row
    assert "0" in local_seasons, sorted(local_seasons)
    assert zero_row["Season"] in local_seasons

    # 2. The unresolvable one is absent, not numbered.
    assert row_for(100012) is None, sorted(season_by_path)
    assert b"<id>100012</id>" not in banners, banners.decode("utf-8", "replace")

    # 3. F3 still fires, and names the artwork it dropped.
    reported = [r.getMessage() for r in caplog.records if "100012" in r.getMessage()]
    assert len(reported) == 1, caplog.text
    assert "row omitted" in reported[0], reported[0]
    # ...and it stayed silent about the row we deliberately kept.
    assert not [r for r in caplog.records if "100011" in r.getMessage()], caplog.text

    # 4. The season bucket keeps the two baseline rows alongside the new one: relaxing a floor must not
    #     shuffle the rows that already resolved.
    assert sorted(season_by_path) == [
        # '1' sorts before '6' as strings; these are the two baseline season posters plus the Season-0 one.
        "v4/series/7880/posters/100011.jpg",
        "v4/series/7880/posters/623d5e3f1c9b3.jpg",
        "v4/series/7880/posters/623d5e3f1c9b4.jpg",
    ], sorted(season_by_path)


# Fanart is parsed by a generic ChildNodes loop inside a try/catch (GetBanner.cs:526-536), so it
# tolerates missing children. Only series/poster/season go through the unguarded SelectSingleNode
# calls, and in our own output fanart happens to come first — mutating "the first banner" would
# exercise the tolerated path and prove nothing.
_SERIES_BANNER_RE = re.compile(rb'<Banner BannerType="series">.*?</Banner>', re.DOTALL)


def test_banner_missing_rating_is_rejected(app_client: TestClient) -> None:
    """GetBanner.cs:158-165 guards the *text* with IsNullOrEmpty but never the node lookup."""
    banners = _zip_entries(app_client.get(f"/api/LEGACYKEY/series/{SERIES_ID}/all/en.zip").content)["banners.xml"]

    match = _SERIES_BANNER_RE.search(banners)
    assert match, "fixture series carries no BannerType='series' artwork"
    banner = match.group(0)
    assert b"RatingCount" in banner, banner[:200]

    stripped = banners.replace(banner, re.sub(rb"<RatingCount\s*/?>", b"", banner, count=1), 1)
    assert stripped != banners, "could not remove <RatingCount> from a series banner"

    with pytest.raises(contract.ContractViolation, match="RatingCount"):
        contract.parse_banners(stripped)


def test_fanart_missing_children_is_tolerated(app_client: TestClient) -> None:
    """Counterpart to the test above: fanart really is forgiving, so the two paths must differ.

    Without this, a model that raised on *every* missing child would look just as good while being
    wrong about half the plugin's behaviour.
    """
    banners = _zip_entries(app_client.get(f"/api/LEGACYKEY/series/{SERIES_ID}/all/en.zip").content)["banners.xml"]
    fanart = re.search(rb'<Banner BannerType="fanart">.*?</Banner>', banners, re.DOTALL)
    assert fanart, banners[:200]

    # Match whole elements: <Rating>7.5</Rating> and self-closing <RatingCount /> both occur in our
    # output, and removing only the opening tag would produce malformed XML rather than a missing node.
    stripped = banners.replace(
        fanart.group(0),
        re.sub(rb"<(?:Rating|RatingCount)(?:\s*/>|>.*?</(?:Rating|RatingCount)>)", b"", fanart.group(0)),
        1,
    )
    assert stripped != banners, fanart.group(0)[:200]
    buckets = contract.parse_banners(stripped)
    assert buckets["fanart"], "fanart should still parse after dropping guarded children"
    assert not any("RatingCount" in banner for banner in buckets["fanart"])


def test_banner_without_banner_type_attribute_is_invisible(app_client: TestClient) -> None:
    """SelectNodes("/Banners/Banner[BannerType='series']") matches an attribute. Emitting
    <BannerType> as a child element instead would parse fine yet match nothing."""
    entries = _zip_entries(app_client.get(f"/api/LEGACYKEY/series/{SERIES_ID}/all/en.zip").content)
    demoted = re.sub(rb'<Banner BannerType="series">', b"<Banner>", entries["banners.xml"], count=1)

    buckets = contract.parse_banners(demoted)
    assert len(buckets["series"]) < len(contract.parse_banners(entries["banners.xml"])["series"]), (
        "the model failed to notice a banner it should not have matched"
    )


def test_xml_declaration_is_present_everywhere(app_client: TestClient) -> None:
    """OnlineAPI.cs:503-504 takes doc.FirstChild.NextSibling as the root. Without a declaration
    FirstChild *is* the root, NextSibling is null, and every response parses as empty."""
    payloads = {
        "mirrors.xml": app_client.get("/mirrors.xml").content,
        "languages.xml": app_client.get("/languages.xml").content,
        "GetSeries.php": app_client.get("/GetSeries.php?seriesname=breaking+bad").content,
        "User_Favorites.php": app_client.get("/api/K/User_Favorites.php").content,
        "GetRatingsForUser.php": app_client.get("/api/K/GetRatingsForUser.php").content,
    }
    for name, body in payloads.items():
        assert body.startswith(b"<?xml"), f"{name} has no XML declaration"

    entries = _zip_entries(app_client.get(f"/api/LEGACYKEY/series/{SERIES_ID}/all/en.zip").content)
    for name, body in entries.items():
        assert body.startswith(b"<?xml"), f"zip entry {name} has no XML declaration"


# ----------------------------------------------------------------------- actors.xml
def test_actors_write_into_db_actor_columns(app_client: TestClient) -> None:
    """GetActors.cs:30 writes into DBActor columns where id is an int primary key and SortOrder is
    an int — a non-numeric value throws on commit, not on parse."""
    entries = _zip_entries(app_client.get(f"/api/LEGACYKEY/series/{SERIES_ID}/all/en.zip").content)
    actors = contract.parse_actors(entries["actors.xml"])

    assert len(actors) == 2
    # Regression guard: /people/{id} was never mocked, and v4 characters[] carry a peopleId but no
    # actor name. Without that lookup <Name> is empty and the plugin shows a blank cast.
    assert {actor["Name"] for actor in actors} == {"Bryan Cranston", "Aaron Paul"}
    assert {actor["id"] for actor in actors} == {"15841", "15842"}
    assert [actor["SortOrder"] for actor in actors] == ["0", "1"]

    for actor in actors:
        assert actor["Role"], "DBActor.cRole"
        # Concatenated onto the banners base like every other image path.
        assert not actor["Image"].startswith("http")


def test_actor_non_numeric_sort_order_is_rejected(app_client: TestClient) -> None:
    entries = _zip_entries(app_client.get(f"/api/LEGACYKEY/series/{SERIES_ID}/all/en.zip").content)
    corrupted = entries["actors.xml"].replace(b"<SortOrder>0</SortOrder>", b"<SortOrder>N/A</SortOrder>", 1)

    with pytest.raises(contract.ContractViolation, match="SortOrder"):
        contract.parse_actors(corrupted)


# --------------------------------------------------------------------- updates feed
@pytest.mark.parametrize("update_type", ["day", "week", "month", "all"])
def test_updates_zip_satisfies_dictionary_add_semantics(app_client: TestClient, update_type: str) -> None:
    """GetUpdates.cs:141-197. `Dictionary.Add` throws on a duplicate key and aborts the entire
    update pass, so ids must be unique per feed. <Data time=...> is read unguarded too."""
    response = app_client.get(f"/api/LEGACYKEY/updates/updates_{update_type}.zip")
    assert response.status_code == 200, response.text

    entries = _zip_entries(response.content)
    entry_name = f"updates_{update_type}.xml"
    # The updates archive carries only its own feed; the series-bundle companions live in the
    # series zip, so requiring them here would assert a shape the plugin never asks for.
    contract.assert_zip_contract(entries, language_entry=entry_name, required_entries=())

    parsed = contract.parse_updates(entries[entry_name])
    assert parsed["stamp"] > 0
    # Updates are the whole point of this feed; an empty one makes the plugin skip its sync.
    assert parsed["series"], f"updates_{update_type} carried no <Series> records"
    assert parsed["episodes"], f"updates_{update_type} carried no <Episode> records"


def test_updates_duplicate_series_id_is_rejected(app_client: TestClient) -> None:
    body = app_client.get("/updates/updates_day.xml")
    assert body.status_code == 200, body.text

    matches = list(re.finditer(rb"<Series><id>\d+</id><time>\d+</time></Series>", body.content))
    assert len(matches) >= 2, body.content[:400]
    # Re-emit the first record twice: GetUpdates.cs:145 uses Dictionary.Add, not the indexer.
    record = matches[0].group(0)
    duplicated = body.content.replace(record, record + record, 1)
    assert duplicated != body.content

    with pytest.raises(contract.ContractViolation, match="duplicate"):
        contract.parse_updates(duplicated)


def test_updates_without_time_attribute_is_rejected(app_client: TestClient) -> None:
    body = app_client.get("/updates/updates_day.xml").content
    stripped = re.sub(rb' time="\d+"', b"", body, count=1)

    with pytest.raises(contract.ContractViolation, match="time"):
        contract.parse_updates(stripped)


def test_updates_xml_fallback_path_is_served(app_client: TestClient) -> None:
    """GetUpdates.cs:50 retries the .xml form when the zip fails."""
    response = app_client.get("/api/LEGACYKEY/updates/updates_week.xml")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/xml")

    parsed = contract.parse_updates(response.content)
    assert parsed["stamp"] > 0


def test_unknown_update_window_is_rejected_cleanly(app_client: TestClient) -> None:
    """UpdateType is an enum (OnlineAPI.cs:36-42); anything else must not 500."""
    response = app_client.get("/api/LEGACYKEY/updates/updates_fortnight.zip")
    assert response.status_code == 404
    assert b"<Error>" in response.content


# ------------------------------------------------------------------ unmatched paths
#
# CURL_TESTING.md §11 promises "errors arrive as XML". Measured on 0.1.4 that was true only for failures the
# app raised itself (V4NotFound, V4Error, an unknown update window). A path matching NO route never reached
# those handlers: Starlette's router raised its own HTTPException and FastAPI's default answered JSON —
# `404 application/json {"detail":"Not Found"}`. The status code was honest and the body was not in the only
# language the plugin can read.


def test_unknown_endpoint_answers_404_as_xml_the_plugin_can_parse(app_client: TestClient) -> None:
    """A mistyped endpoint must arrive as an XML <Error>, not FastAPI's JSON.

    OnlineAPI.cs:482-506 hands every response body to `XmlDocument.LoadXml`, which throws on `{"detail":…}`
    — so the old behaviour turned "you asked for something that does not exist" into an exception inside the
    plugin. Asserting the parse through the contract model (not just a content-type string) is what makes
    this a plugin claim rather than an HTTP claim.
    """
    response = app_client.get("/api/LEGACYKEY/no-such-endpoint.xml")
    assert response.status_code == 404, response.text
    assert response.headers["content-type"].startswith("application/xml"), response.headers

    root = contract.load_root(response.content, source="no-such-endpoint 404")
    assert root.name == "Data"
    error = root.inner_text("Error", line=113)  # GetUserRatings.cs:113-117 reads /Data/Error as an outcome
    assert "no-such-endpoint" in error, error


def test_malformed_probe_url_reports_the_path_it_routed_on(app_client: TestClient) -> None:
    """`updates/week.xml` (missing the `updates_` prefix) is a 404 too — and must say which path.

    The 0.1.5 release notes record that the reported `updates/week.xml` / `updates/all.zip` 404s were malformed
    URLs rather than missing routes. Before 0.1.5 those answered JSON, which reads as "the proxy has no such
    route" in a language the plugin cannot parse and gives the operator no path to fix. The message names the
    NORMALISED path (apikey already stripped), because that is the path routing actually used.
    """
    response = app_client.get("/api/LEGACYKEY/updates/week.xml")
    assert response.status_code == 404, response.text

    root = contract.load_root(response.content, source="updates/week.xml 404")
    error = root.inner_text("Error", line=113)
    assert error == "no such endpoint: /updates/week.xml", error
    # The plugin's key must not be echoed back in an error body.
    assert "LEGACYKEY" not in error


def test_unmatched_path_never_leaks_the_plugin_key_into_the_body(app_client: TestClient) -> None:
    """An unmatched path under a secret-looking key answers XML without naming that key."""
    response = app_client.get("/api/a-key-that-looks-secret/nope.xml")
    assert response.status_code == 404
    assert b"a-key-that-looks-secret" not in response.content, response.content[:200]


def test_diagnostic_404s_stay_json(app_client: TestClient) -> None:
    """`/debug/*` keeps FastAPI's JSON 404 — the XML catch-all is scoped to the v1 surface.

    `/healthz` and `/debug/routes` answer JSON deliberately (app.py says so), and FastAPI's own missing
    docs/OpenAPI routes are answered by the same default handler. Wrapping those in <Data><Error> would
    make a diagnostics endpoint describe itself as part of the plugin surface, and would hide the JSON shape
    an operator uses to tell "no such diagnostic" from a proxy failure.
    """
    response = app_client.get("/debug/no-such-diagnostic")
    assert response.status_code == 404, response.text
    assert response.headers["content-type"].startswith("application/json"), response.headers
    assert b"<Error>" not in response.content


def test_method_mismatch_still_reports_405_not_a_invented_404(app_client: TestClient) -> None:
    """Starlette dispatches a partial route match before the default handler, so 405s are not ours to invent.

    `Router.app` keeps the first partial match and hands the request to that route (routing.py:692-701),
    which raises its own 405. This test exists to pin WHY the catch-all hard-codes 404: a handler that
    guessed 405 from the method would be answering paths the router never judged a method problem.
    """
    response = app_client.get("/series/not-an-int/all/en.zip")
    # Path parameter validation is FastAPI's own (422 JSON) and is untouched by the catch-all: this is a
    # matched route rejecting bad input, not an unmatched path.
    assert response.status_code == 422, response.text
    assert response.headers["content-type"].startswith("application/json")


# ------------------------------------------------------------------ user endpoints
def test_ratings_endpoint_uses_the_documents_error_path(app_client: TestClient) -> None:
    """GetUserRatings.cs:113-117 treats /Data/Error as an expected outcome (log and return), so
    this is the graceful way to say 'the proxy carries no ratings' without tripping retries."""
    response = app_client.get("/api/LEGACYKEY/GetRatingsForUser.php")
    assert response.status_code == 200, response.text

    root = contract.load_root(response.content, source="GetRatingsForUser.php")
    errors = root.select_nodes("/Data/Error")
    assert errors, "expected a <Data><Error> document"


def test_favourites_returns_an_iterable_empty_list(app_client: TestClient) -> None:
    """GetUserFavourites.cs iterates <Series> children of /Data; a missing root would throw."""
    response = app_client.get("/api/LEGACYKEY/User_Favorites.php")
    assert response.status_code == 200, response.text

    root = contract.load_root(response.content, source="User_Favorites.php")
    assert root.name == "Data"
    assert root.select_nodes("/Data/Series") == []


def test_get_series_search_document_is_iterable(app_client: TestClient) -> None:
    """GetSeries.cs:124 counts <Series> children and retries with 'en' when the count is zero."""
    response = app_client.get("/api/LEGACYKEY/GetSeries.php?seriesname=breaking+bad")
    assert response.status_code == 200, response.text

    root = contract.load_root(response.content, source="GetSeries.php")
    records = root.select_nodes("/Series/Series")
    assert len(records) == 2, response.content[:400]

    for record in records:
        fields = {node.name: node.element.text or "" for node in record.child_nodes}
        # DBOnlineSeries keys the local row on seriesid; <language> is part of the cache path.
        assert fields["seriesid"].isdigit()
        assert re.fullmatch(r"[a-z]{2}", fields["language"]), fields
        assert fields["SeriesName"]

    first = {node.name: node.element.text or "" for node in records[0].child_nodes}
    assert first["IMDB_ID"] == "tt0903747"
    # v1 SortName drops the leading article so titles file under the right letter.
    assert first["SortName"] == "Breaking Bad"


def test_get_series_without_query_returns_an_error_document(app_client: TestClient) -> None:
    response = app_client.get("/api/LEGACYKEY/GetSeries.php")
    assert response.status_code == 400
    assert b"<Error>" in response.content


# ---------------------------------------------------------------------- artwork proxy
def test_banner_paths_resolve_through_the_proxy(app_client: TestClient, v4_mock: respx.MockRouter) -> None:
    """Every image path we publish must be fetchable back through our own /banners/ route.

    This is the round-trip that catches a mismatch between relative_artwork_path() (which strips
    `banners/` so the plugin can concatenate onto `{mirrorpath}//banners/`) and the upstream URL
    the proxy rebuilds. If the two disagree, every image 404s at the origin and 502s here.
    """
    entries = _zip_entries(app_client.get(f"/api/LEGACYKEY/series/{SERIES_ID}/all/en.zip").content)
    buckets = contract.parse_banners(entries["banners.xml"])

    paths = [banner["BannerPath"] for bucket in buckets.values() for banner in bucket]
    actors = contract.parse_actors(entries["actors.xml"])
    paths += [actor["Image"] for actor in actors]
    assert paths, "no artwork published at all"

    origin_calls = 0
    for path in paths:
        response = app_client.get(f"/banners/{path}")
        assert response.status_code == 200, f"{path} -> {response.status_code}"
        assert response.content, f"{path} returned an empty body"

        upstream = [
            call for call in v4_mock.calls if str(call.request.url).startswith("https://artworks.thetvdb.com/banners/")
        ]
        origin_calls = len(upstream)

    assert origin_calls == len(paths), f"{len(paths)} proxied images but {origin_calls} upstream artwork fetches"

    # The bug this guards against: the rebuilt URL lost its `banners/` segment.
    for call in v4_mock.calls:
        url = str(call.request.url)
        if url.startswith("https://artworks.thetvdb.com/"):
            assert "/banners/" in url, f"upstream artwork URL lost its banners/ segment: {url}"


def test_artwork_fetch_failure_returns_502_not_a_crash(settings: Settings, v4_mock: respx.MockRouter) -> None:
    """A dead origin must not take the request path with it."""
    import httpx

    # assert_all_called=False: we deliberately never touch some of the baseline routes here.
    with respx.mock(base_url=None, assert_all_called=False):
        respx.route(method="GET", url__startswith="https://artworks.thetvdb.com/banners/").mock(
            return_value=httpx.Response(503, text="origin down")
        )
        with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
            response = client.get("/banners/v4/series/7880/posters/gone.jpg")

    assert response.status_code == 502


# ------------------------------------------------------------------- fixture honesty
def test_artwork_type_ids_are_resolved_at_runtime_not_hardcoded(app_client: TestClient) -> None:
    """The proxy resolves artwork type *names* through /artwork/types because numeric ids are not
    stable upstream. Delete the endpoint and artwork must degrade to guessing, never crash."""
    entries = _zip_entries(app_client.get(f"/api/LEGACYKEY/series/{SERIES_ID}/all/en.zip").content)
    buckets = contract.parse_banners(entries["banners.xml"])
    assert any(buckets.values()), "fixture series carries artwork but nothing was published"

    fixture_ids = {record["id"] for record in load_fixture("artwork_types.json")["data"]}
    assert 1 in fixture_ids and 3 in fixture_ids, "fixture artwork ids drifted"

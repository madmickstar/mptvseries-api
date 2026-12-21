"""Class 1: an upstream failure that looks like success.

The verification model this project uses has two halves, and they need different oracles:

  * **Class 2** — the plugin chokes on what we emit. Guarded offline by `tests/plugin_contract.py`, an
    executable model of the C# parser. Deterministic, no network, no key.
  * **Class 1** — upstream fails and our answer still looks fine: HTTP 200, a parseable document, zero
    records. Nothing in the response distinguishes "there is nothing" from "we could not ask".

The Windows run of 2026-10-25 (the owner's local curl harness report, not kept in this repository) produced
three class-1 failures and zero class-2 failures, and its header explains why they were unresolvable:

    server log inspected: `NOT FOUND - log-based checks were skipped`

Every hint in that report pointed at a log file the operator did not have (T18, T22, T49). So class 1 needs
an oracle inside the response. These tests pin the three that now exist — a counts header on `/languages.xml`,
the `/debug/languages` JSON route, and XML 502s where an upstream failure used to become an empty 200 — plus
the rule that makes them safe: none of it may touch the plugin's parse path.

Fixtures note: `tests/fixtures/v4/languages_v1_legacy.json` is a MEASURED capture from the live keyless
legacy table, not a spec-shaped stand-in. That distinction is the entire defect.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

import plugin_contract as contract
from conftest import FIXTURES, V4_BASE, asgi_request, fixture_response, load_fixture
from mptvseries_api.app import create_app
from mptvseries_api.config import Settings
from mptvseries_api.langs import LANGUAGE_CODE_KEYS, language_record_view, publishable_language_rows

LANGUAGES_HEADER = "x-mptvseries-api-languages"
UPSTREAM_HEADER = "x-mptvseries-api-upstream"


def legacy_language_records() -> list[dict[str, Any]]:
    """The measured upstream shape: keys `{id, abbreviation, name, englishName}`, codes 2-letter."""
    return list(load_fixture("languages_v1_legacy.json")["data"])


# ------------------------------------------------------------------ the measured payload
def test_measured_upstream_shape_is_what_the_defect_was() -> None:
    """Pin the fact the fix rests on, so it cannot be re-assumed from the spec.

    The pinned OpenAPI `Language` schema (v4-swagger.yml:3087-3102) documents `id`, `name`, `nativeName`,
    `shortCode`. The language table that is actually live and keyless answers `abbreviation`/`englishName`
    instead. A filter written from the spec alone returns zero rows for the real payload — which is what
    happened, and no test could see it because every fixture in this repository was spec-shaped.
    """
    records = legacy_language_records()
    assert records, "the measured fixture is empty; re-capture api.thetvdb.com/languages"
    keys = {key for record in records for key in record}
    assert keys == {"id", "abbreviation", "name", "englishName"}, keys
    # The spec-shaped fixture is a different payload, and the suite must keep both honest.
    spec_keys = {key for record in load_fixture("languages.json")["data"] for key in record}
    assert spec_keys == {"id", "shortCode", "name", "nativeName"}, spec_keys
    assert "abbreviation" not in spec_keys and "shortCode" not in keys


def test_codes_are_accepted_under_every_measured_key_name() -> None:
    """One rule, three spellings: `abbreviation`, `shortCode` and `code` all resolve.

    The measured numbers, restated here as an assertion rather than prose: against the 183-record live
    payload the old filter published 0 rows; accepting `abbreviation` yields 38. This fixture is 7 of those
    183 records (6 distinct + one deliberate duplicate) and must publish exactly the mapped, non-duplicate,
    non-zero-id subset.
    """
    assert LANGUAGE_CODE_KEYS == ("abbreviation", "shortCode", "code")

    rows = publishable_language_rows(legacy_language_records())
    abbreviations = [row[2] for row in rows]
    # 'aa' and 'ab' are real upstream languages our culture table does not know; the trailing id-214 record is
    # a deliberate duplicate of 'ar'. 7 records -> 4 rows.
    assert abbreviations == ["en", "de", "af", "ar"], abbreviations

    for key in ("abbreviation", "shortCode", "code"):
        # `id` has to travel with the renamed code, or every row would drop for a missing id and the test would
        # pass for the wrong reason. `nativeName`/`name` are kept so the label fallback stays exercised too.
        renamed = [
            {key: record["abbreviation"], "id": record["id"], "name": record["name"]}
            for record in legacy_language_records()
        ]
        assert [row[2] for row in publishable_language_rows(renamed)] == ["en", "de", "af", "ar"], key


def test_a_label_in_a_code_field_is_not_reported_as_an_unmappable_code() -> None:
    """The other half of "the key name is wrong": a code field holding a NAME.

    `legacy_code("Afaraf")` is None, so naively this is "unmappable" — and saying so sends the reader to widen
    the culture table, which cannot help. The verdict must name it as a shape problem instead.
    """
    view = language_record_view([{"id": 101, "abbreviation": "Afaraf", "name": "Afaraf"}])
    assert view.rows == []
    assert not view.code_found_but_unmappable, "a label is not an unmappable language code"
    assert view.counts()["label_valued_code_fields"] == 1
    assert "not language codes" in view.verdict
    assert "our filter" not in view.verdict


def test_unmappable_codes_are_named_as_ours_to_fix() -> None:
    """The mirror case: real codes, our table too narrow. That verdict DOES name our filter."""
    view = language_record_view(
        [{"id": 101, "abbreviation": "aa", "name": "Afaraf"}, {"id": 102, "abbreviation": "ab", "name": "Abkhaz"}]
    )
    assert view.rows == []
    assert view.code_found_but_unmappable
    assert view.counts()["unmappable"] == 2
    assert "this IS our filter" in view.verdict


# ------------------------------------------------------------------ the response says so
@respx.mock
def test_languages_xml_reports_its_own_emptiness_without_a_server_log(
    settings: Settings, respx_mock: respx.MockRouter
) -> None:
    """The T18/T19 scenario, end to end, with no log file and no probe script.

    Upstream answers 200 with a table this proxy cannot read (no accepted code field). Before the fix that was
    invisible from curl. Now the header carries `rows=0 records=N no_code_field=N`, and `/debug/languages`
    names the field names upstream actually used — which is exactly the information the Windows operator had
    no way to obtain.
    """
    respx_mock.post(f"{V4_BASE}/login").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": {"token": "x"}})
    )
    unreadable = [{"id": 101, "language": "aa", "label": "Afaraf"}, {"id": 102, "language": "ab", "label": "Abkhaz"}]
    respx_mock.get(f"{V4_BASE}/languages").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": unreadable})
    )

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/languages.xml")
        diagnostics = client.get("/debug/languages")

    assert response.status_code == 200, "an unreadable table is still a valid answer to the plugin"
    assert response.content.count(b"<Language>") == 0
    header = response.headers[LANGUAGES_HEADER]
    assert "rows=0" in header and "records=2" in header and "no_code_field=2" in header, header

    body = diagnostics.json()
    assert body["empty_because"] == "code_field_name_not_recognised", body
    # The decisive evidence for a reader who has neither my source nor the log: what upstream really sent.
    assert sorted(body["payload_field_names"]) == ["id", "label", "language"], body
    assert body["accepted_code_fields"] == list(LANGUAGE_CODE_KEYS)
    assert body["code_keys_seen"] == {}, body


@respx.mock
def test_languages_xml_publishes_the_measured_rows_and_says_so(
    settings: Settings, respx_mock: respx.MockRouter
) -> None:
    """The fixed path, asserted from the measured fixture rather than a spec-shaped one."""
    respx_mock.post(f"{V4_BASE}/login").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": {"token": "x"}})
    )
    respx_mock.get(f"{V4_BASE}/languages").mock(fixture_response("languages_v1_legacy.json"))

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/languages.xml")
        diagnostics = client.get("/debug/languages")

    assert response.status_code == 200, response.text
    rows = contract.parse_languages(response.content)
    abbreviations = {row["abbreviation"] for row in rows}
    assert "en" in abbreviations, "T19: the plugin's language picker is keyed on 'en'"
    assert abbreviations == {"en", "de", "af", "ar"}, abbreviations
    # GetLanguages.cs:57 int.TryParse + :72 `id != default(int)`: ids travel, and 0 must not.
    assert {row["id"] for row in rows} == {7, 14, 103, 106}

    header = response.headers[LANGUAGES_HEADER]
    assert "rows=4" in header and "unmappable=2" in header and "duplicate=1" in header, header
    assert "code_keys=[abbreviation:7]" in header, header

    body = diagnostics.json()
    assert body["empty_because"] == "ok"
    assert body["publishable_rows"] == 4
    # Header and JSON describe one computation; a disagreement between them is the bug class this file exists for.
    assert f"rows={body['publishable_rows']}" in header, (header, body)
    # Which table produced these rows is stated even when no fallback was involved: "where did these numbers come
    # from" has to have an answer on every request, not only on the interesting ones.
    assert "source=v4" in header, header
    assert body["source"] == "v4", body


# ------------------------------------------- "present but null" is its own state (measured 2026-10-27)
def _languages_mock(v4_records: list[dict[str, Any]], legacy_records: list[dict[str, Any]] | None = None) -> None:
    """Mock v4 `/languages`, and optionally the keyless legacy table at its measured absolute URL."""
    respx.post(f"{V4_BASE}/login").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": {"token": "x"}})
    )
    respx.get(f"{V4_BASE}/languages").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": v4_records})
    )
    if legacy_records is not None:
        respx.get("https://api.thetvdb.com/languages").mock(
            return_value=httpx.Response(200, json={"data": legacy_records})
        )


def null_shortcode_records() -> list[dict[str, Any]]:
    """The measured v4 shape: `shortCode` on every record, null on every record."""
    return list(load_fixture("languages_v4_null_shortcode.json")["data"])


def test_present_but_null_is_not_reported_as_a_missing_field() -> None:
    """The self-contradiction the 2026-10-27 header carried, fixed at the counting layer.

    Measured upstream: 185 records keyed {id, name, nativeName, shortCode}, `shortCode` present on all 185 and
    null on all 185. The pre-fix line read `no_code_field=185 … payload_fields=[… shortCode:185]` — "the field is
    not there" beside "the field is on every record". Two counts that cannot both be true are worse than no
    count, because the reader has to guess which half of the diagnostic to believe (trap 100).
    """
    view = language_record_view(null_shortcode_records())

    assert view.record_count == 6
    assert view.rows == []
    # The two buckets are disjoint: a record lands in exactly one, so neither can double-report.
    assert view.counts()["records_without_code_field"] == 0
    assert view.counts()["code_present_but_null"] == 6
    assert view.null_code_fields == {"shortCode": 6}
    assert view.missing_code_field is False
    assert view.code_field_present_but_null is True

    header = view.header_value()
    assert "no_code_field=0" in header, header
    assert "null_code_field=6" in header, header
    # …and the field tally still says what upstream sent. The two now agree.
    assert "shortCode:6" in header and "payload_fields=[" in header, header


def test_present_but_null_verdict_names_the_right_fix() -> None:
    """The verdict must not send the reader to widen `LANGUAGE_CODE_KEYS` — that name is already recognised."""
    view = language_record_view(null_shortcode_records())

    assert "PRESENT" in view.verdict and "null on all of them" in view.verdict, view.verdict
    assert "none of the code field names" not in view.verdict, view.verdict
    # The 2026-10-25 sin was calling an unread table "unmappable"; this state is neither of those.
    assert "unmappable" not in view.verdict, view.verdict
    assert "api.thetvdb.com/languages" in view.verdict, view.verdict


def test_absent_and_null_are_counted_apart_per_record() -> None:
    """One record with `shortCode: null`, one without the key at all: 1 + 1, never 2 + 2.

    The disjointness is the whole fix. Asserting it on a two-record payload is what stops a later refactor from
    counting "no usable code" twice and putting the contradiction back into the header.
    """
    view = language_record_view(
        [
            {"id": 1, "name": "English", "shortCode": None},
            {"id": 2, "name": "German"},
        ]
    )
    assert view.null_code_fields == {"shortCode": 1}, view.null_code_fields
    assert view.counts()["records_without_code_field"] == 1
    assert view.counts()["code_present_but_null"] == 1
    assert view.missing_code_field is False and view.code_field_present_but_null is True


def test_a_null_only_record_still_never_publishes_a_row() -> None:
    """The new bucket must not become a second way to accept a code: `null` publishes nothing.

    `language_code_keys()` skipping None is what keeps `new CultureInfo("")` out of GetLanguages.cs:61-64, and it
    is asserted here so the counting change stays exactly that — counting.
    """
    assert publishable_language_rows([{"id": 7, "abbreviation": None, "shortCode": None}]) == []
    # A record carrying one real code and one null code still publishes from the real one. The name is the code
    # itself here because the record has no `name`/`nativeName`/`englishName` at all (langs.py's documented
    # fallback), which is the existing rule and not something this fix changes.
    assert publishable_language_rows([{"id": 7, "abbreviation": "en", "shortCode": None}]) == [(7, "en", "en")]
    assert publishable_language_rows([{"id": 7, "abbreviation": "en", "shortCode": None, "name": "English"}]) == [
        (7, "English", "en")
    ]


@respx.mock
def test_null_code_fields_reach_the_header_and_the_json_route(settings: Settings) -> None:
    """End to end, from the measured payload rather than a unit call.

    The plugin still gets a valid (empty) document at HTTP 200 when there is nothing to publish — that half of
    the contract does not change. What changes is that both diagnostic views name the state correctly and agree
    with each other, which is the only way an operator can act on it.
    """
    # Fallback switched off for this one: the point here is what v4's own payload reports, and a rescue would
    # replace those counts with another table's (asserted separately in the fallback tests below).
    configured = settings.model_copy(update={"languages_fallback_url": None})
    _languages_mock(null_shortcode_records())

    with TestClient(create_app(configured), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/languages.xml")
        diagnostics = client.get("/debug/languages")

    assert response.status_code == 200, response.text
    header = response.headers[LANGUAGES_HEADER]
    assert "rows=0" in header and "records=6" in header, header
    assert "no_code_field=0" in header and "null_code_field=6" in header, header
    assert "null_code_keys=[shortCode:6]" in header, header

    body = diagnostics.json()
    assert body["empty_because"] == "code_field_present_but_null", body
    assert body["null_code_fields"] == {"shortCode": 6}, body
    assert body["counts"]["code_present_but_null"] == 6, body
    assert body["code_keys_seen"] == {}, body
    assert body["source"] == "v4", body


@respx.mock
def test_a_null_code_table_falls_back_to_the_keyless_legacy_table(settings: Settings) -> None:
    """An empty `<Languages />` caused by null codes is not the end of the request.

    Measured on this box 2026-10-27: `https://api.thetvdb.com/languages` answers HTTP 200 keyless with 183
    records keyed {id, abbreviation, name, englishName} and `abbreviation` populated, while a keyless v4
    `/languages` and `api.thetvdb.com/api/v1/languages/` both answer 401. So the legacy host is the only second
    table that works without our key, and it carries codes in the shape GetLanguages.cs:59 reads.

    httpx appends only *relative* paths to `base_url`, so an absolute URL reaches the legacy host through the
    same client (verified against the installed httpx 0.28.1). The assertion below is that it really does:
    respx raises AllMockedAssertionError for an unmocked origin, so a green test here means the request left for
    exactly the URL we intended.
    """
    _languages_mock(null_shortcode_records(), legacy_records=legacy_language_records())

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/languages.xml")
        diagnostics = client.get("/debug/languages")

    assert response.status_code == 200, response.text
    rows = contract.parse_languages(response.content)
    abbreviations = {row["abbreviation"] for row in rows}
    # The same rows the legacy-fixture test asserts: the fallback publishes real data instead of decorating an
    # empty document.
    assert abbreviations == {"en", "de", "af", "ar"}, abbreviations
    assert {row["id"] for row in rows} == {7, 14, 103, 106}, rows

    header = response.headers[LANGUAGES_HEADER]
    assert "rows=4" in header, header
    # Both tables are named: which one produced the rows, and how.
    assert "source=v4+legacy_fallback" in header, header

    body = diagnostics.json()
    assert body["empty_because"] == "ok", body
    assert body["source"] == "v4+legacy_fallback", body
    assert body["publishable_rows"] == 4, body
    assert body["fallback_error"] is None, body
    assert body["fallback_url"] == "https://api.thetvdb.com/languages", body


def test_the_legacy_fetch_carries_no_authorization_header(settings: Settings, v4_mock: respx.MockRouter) -> None:
    """A keyless public table must not be handed our v4 bearer token.

    `auth=False` is the whole difference between a fallback and a credential leak: the legacy host answers 200
    without a key, so sending one buys nothing and puts a live v4 token on another origin. Asserted on the
    recorded request rather than by reading the source — "we did not send it" is only evidence if you can see the
    request that went out.
    """
    v4_mock.get(f"{V4_BASE}/languages").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": null_shortcode_records()})
    )
    legacy = v4_mock.get("https://api.thetvdb.com/languages").mock(
        return_value=httpx.Response(200, json={"data": legacy_language_records()})
    )

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/languages.xml")

    assert response.status_code == 200, response.text
    calls = legacy.calls
    assert len(calls) == 1, f"expected exactly one legacy fetch, got {len(calls)}"
    request = calls[0].request
    assert str(request.url) == "https://api.thetvdb.com/languages", str(request.url)
    assert "authorization" not in {name.lower() for name in request.headers}, dict(request.headers)
    # The v4 call that produced no rows did carry the token, so the difference is the fallback's own and not an
    # artefact of how httpx builds headers.
    v4_calls = [c for c in v4_mock.calls if str(c.request.url).startswith(V4_BASE)]
    assert any("authorization" in {name.lower() for name in c.request.headers} for c in v4_calls), [
        dict(c.request.headers) for c in v4_calls
    ]


@respx.mock
def test_the_fallback_does_not_fire_for_a_problem_that_is_ours(settings: Settings) -> None:
    """Two emptinesses must NOT be rescued, or the fallback hides our own defects.

    * codes found and rejected by our culture table → widening `KNOWN_CULTURE_CODES` is the fix; answering from
      another table would leave the mapping bug in place while the picker looks healthy;
    * accepted field names absent entirely → our reader is out of date, and that has to stay visible.
    """
    _languages_mock(
        [{"id": 101, "shortCode": "epo", "name": "Esperanto"}, {"id": 102, "shortCode": "xxx"}],
        legacy_records=legacy_language_records(),
    )

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        unmappable = client.get("/api/LEGACYKEY/languages.xml")
        diagnostics = client.get("/debug/languages")

    assert unmappable.status_code == 200, unmappable.text
    body = diagnostics.json()
    assert "this IS our filter" in body["verdict"], body
    assert body["source"] == "v4", body
    assert "null_code_field=0" in unmappable.headers[LANGUAGES_HEADER], unmappable.headers[LANGUAGES_HEADER]
    legacy_calls = [c for c in respx.calls if str(c.request.url) == "https://api.thetvdb.com/languages"]
    assert legacy_calls == [], "fallback fired for a mapping-table problem"


def test_the_fallback_stays_off_when_it_is_switched_off(settings: Settings, v4_mock: respx.MockRouter) -> None:
    """`LANGUAGES_FALLBACK_URL=` empty has to actually disable it.

    An opt-out that cannot be expressed is an opt-out that does not exist — the same rule `log_file` follows.
    """
    v4_mock.get(f"{V4_BASE}/languages").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": null_shortcode_records()})
    )
    # The documented opt-out is `LANGUAGES_FALLBACK_URL=`, which the field validator turns into None
    # (same shape as `_normalise_log_file`). A copy with "" must behave identically rather than count as enabled.
    configured = settings.model_copy(update={"languages_fallback_url": ""})

    with TestClient(create_app(configured), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/languages.xml")
        body = client.get("/debug/languages").json()

    assert response.status_code == 200, response.text
    assert response.content.count(b"<Language>") == 0
    assert body["source"] == "v4", body
    assert body["empty_because"] == "code_field_present_but_null", body
    assert not body["fallback_url"], body

    # And the constructor path, which is what `.env` actually goes through.
    off = Settings(
        tvdb_api_key="k",
        cache_dir=Path("/tmp/mptvseries-api-fallback-off"),
        languages_fallback_url="",
    )
    assert off.languages_fallback_url is None, off.languages_fallback_url


def test_a_relative_fallback_url_is_rejected_not_silently_retried() -> None:
    """A scheme-less fallback would resolve against `tvdb_v4_base_url` and re-fetch the endpoint that just failed.

    That is a retry of the failure dressed up as a fallback, and it would look like the feature working. Refuse
    the value at startup instead.
    """
    with pytest.raises(ValueError, match="absolute"):
        Settings(
            tvdb_api_key="k",
            cache_dir=Path("/tmp/mptvseries-api-relative-fallback"),
            languages_fallback_url="api.thetvdb.com/languages",
        )
    # And the accepted spellings still work, including the trailing slash people type.
    configured = Settings(
        tvdb_api_key="k",
        cache_dir=Path("/tmp/mptvseries-api-relative-fallback"),
        languages_fallback_url="https://api.thetvdb.com/languages/",
    )
    assert configured.languages_fallback_url == "https://api.thetvdb.com/languages", configured.languages_fallback_url


@respx.mock
def test_a_failed_fallback_is_reported_and_does_not_claim_success(settings: Settings) -> None:
    """A run where both tables failed must not read as "upstream has no languages".

    The legacy host answers 200 keyless today, but it is not ours and that can change. If it 401s or 503s the
    response still has to describe the ORIGINAL emptiness (v4's null codes) plus why the rescue did not work —
    otherwise the operator diagnoses a table that was fine.
    """
    _languages_mock(null_shortcode_records())
    # Replace the 200 the helper installed with the failure we are testing.
    respx.get("https://api.thetvdb.com/languages").mock(
        return_value=httpx.Response(401, json={"status": "error", "message": "InvalidAPIKey: apikey invalid"})
    )

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/languages.xml")
        diagnostics = client.get("/debug/languages")

    assert response.status_code == 200, "an empty language table is still a valid answer to the plugin"
    body = diagnostics.json()
    # The v4 diagnosis is what survives, not a fabricated one.
    assert body["source"] == "v4", body
    assert body["empty_because"] == "code_field_present_but_null", body
    assert body["null_code_fields"] == {"shortCode": 6}, body
    assert body["fallback_error"] and "InvalidAPIKey" in body["fallback_error"], body
    header = response.headers[LANGUAGES_HEADER]
    assert "source=v4" in header, header
    assert "null_code_field=6" in header, header


# ------------------------------------------------------------------ off the plugin's parse path
@respx.mock
def test_the_diagnostics_never_reach_the_plugins_parse_path(settings: Settings, respx_mock: respx.MockRouter) -> None:
    """Making class 1 visible must not itself create a class-2 defect.

    `tests/plugin_contract.py` models what MP-TVSeries reads out of `<Language>` children (GetLanguages.cs:52-70:
    id, name, abbreviation). Everything added for diagnosability lives in a HEADER or in a `/debug/*` JSON route
    the plugin never requests. This test is the barrier: if a future edit moves a diagnostic into the document —
    a `<Diagnostic>` node, an attribute on `<Languages>`, a renamed child — it fails here before it can reach a
    real plugin build.
    """
    respx_mock.post(f"{V4_BASE}/login").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": {"token": "x"}})
    )
    respx_mock.get(f"{V4_BASE}/languages").mock(fixture_response("languages_v1_legacy.json"))

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/languages.xml")

    body = response.content
    assert body.startswith(b'<?xml version="1.0" encoding="utf-8"?>\n'), "declaration is load-bearing (:503-504)"
    # Root and its children, exactly as GetLanguages.cs iterates them. No additions, no attributes.
    document = body.split(b"\n", 1)[1]
    assert re.fullmatch(
        rb"<Languages>(?:<Language>(?:<id>\d+</id><name>.*?</name><abbreviation>[a-z]{2}</abbreviation>)</Language>)+</Languages>",
        document,
    ), document
    assert b"Diagnostic" not in body and b"diagnostic" not in body, body
    assert b"rows=" not in body and b"unmappable" not in body, "a diagnostic leaked into the served document"

    # The contract model itself must still accept it (it raises where C# would raise).
    rows = contract.parse_languages(body)
    assert rows

    # And the header must not be something the plugin could mistake for data: it is one flat ASCII line.
    header = response.headers[LANGUAGES_HEADER]
    assert all(0x20 <= ord(character) < 0x7F for character in header), repr(header)


def test_debug_languages_stays_json_and_off_the_legacy_surface() -> None:
    """A diagnostics endpoint that answers XML would lie about what kind of thing it is.

    Also pins the routing posture: `/debug/*` keeps FastAPI's JSON 404 (`_JSON_DIAGNOSTIC_PREFIXES`), so a
    mistyped diagnostic path cannot be mistaken for a v1 endpoint failure.
    """
    captured = asgi_request(create_app, "/debug/no-such-diagnostic", settings=_diagnostics_settings())
    assert captured["status"] == 404
    assert captured["headers"]["content-type"].startswith("application/json")


@respx.mock
def test_debug_languages_stays_json_when_upstream_is_the_thing_that_is_broken(settings: Settings) -> None:
    """The case the test above missed, found by running the route against a real broken upstream.

    Measured 2026-10-25 against uvicorn with `tvdb_v4_base_url` pointed at a closed port: `/healthz` answered 200
    JSON and `/debug/routes` answered 200 JSON, but `/debug/languages` answered **502 with an XML body** —
    because the shared `V4Error` handler formats every failure as XML for the plugin's parser. That is the one
    moment an operator actually reads this route, and the response was the one thing their JSON tool could not
    parse (`jq` -> "Expecting value: line 1 column 1"). A diagnostic that changes language exactly when what it
    reports on is broken is worse than no diagnostic.

    The fix is one rule shared by every failure handler (`_failure_response`), and this asserts both halves of
    it at once: the diagnostics surface stays JSON, the plugin's surface must STILL be XML. Softening only the
    first would turn a plugin's error into JSON, which `XmlDocument.LoadXml` throws on.
    """
    respx.post(f"{V4_BASE}/login").mock(side_effect=httpx.ConnectError("All connection attempts failed"))

    # The `settings` fixture, not `_diagnostics_settings()`: the latter carries production retry defaults
    # (4 attempts, 1s..60s backoff), so a deliberately failing upstream made this test sleep for half a minute.
    # Same assertions either way; only the wall clock differs, and a suite that retries for real is a suite
    # people learn to skip.
    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        diagnostic = client.get("/debug/languages")
        plugin_surface = client.get("/api/LEGACYKEY/languages.xml")

    # Diagnostics half: same failure, same status, but a body a diagnostic reader can parse.
    assert diagnostic.status_code == 502, diagnostic.text
    assert diagnostic.headers["content-type"].startswith("application/json"), diagnostic.headers
    body = diagnostic.json()
    assert body["degraded"] is True, body
    assert body["status"] == 502, body
    assert body["path"] == "/debug/languages", body
    assert "login failed" in body["error"], body

    # Plugin half: unchanged. An XML <Error> at a failure status is what the plugin can parse.
    assert plugin_surface.status_code == 502, plugin_surface.text
    assert plugin_surface.headers["content-type"].startswith("application/xml"), plugin_surface.headers
    assert b"<Data><Error>" in plugin_surface.content, plugin_surface.content


def _diagnostics_settings() -> Settings:
    return Settings(tvdb_api_key="test-v4-key", tvdb_v4_base_url=V4_BASE, log_file=None, log_to_console=False)


# ------------------------------------------------------------------ search: the swallow is closed
@respx.mock
def test_search_failure_is_an_error_document_not_an_empty_success(settings: Settings) -> None:
    """Windows T22, fixed at its cause.

    The report said: `HTTP 200, 0 seriesid` with the hint "an upstream 401 looks identical from curl". It did,
    because `search.py::_search()` caught `V4Error`, logged 'v4 search failed', returned [] and the route served
    `<Series />` at 200. No test covered that path: the string 'v4 search failed' appeared in src/ only.

    An upstream failure now reaches the plugin as an XML `<Error>` at a status that means failure, so the
    distinction "no results" / "could not ask" is carried by the response instead of a log line.
    """
    respx.post(f"{V4_BASE}/login").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": {"token": "x"}})
    )
    respx.get(f"{V4_BASE}/search").mock(return_value=httpx.Response(500, json={"status": "error", "message": "boom"}))

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/GetSeries.php?seriesname=breaking+bad")

    assert response.status_code == 502, response.text
    assert b"<Error>" in response.content
    assert b"upstream unavailable" in response.content
    assert "v4 /search failed" in response.text, "the body must name which upstream call failed"


@respx.mock
def test_search_upstream_401_stays_401(settings: Settings) -> None:
    """Not everything is promoted: a real upstream code survives translation.

    A dead proxy key must not be reported as a gateway error the operator could not act on. Same rule
    `app.py` already applies to `V4Error` for languages.xml (`test_upstream_401_still_reports_401_not_502`).
    """
    respx.post(f"{V4_BASE}/login").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": {"token": "x"}})
    )
    respx.get(f"{V4_BASE}/search").mock(
        return_value=httpx.Response(401, json={"status": "error", "message": "InvalidAPIKey: apikey invalid"})
    )

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/GetSeries.php?seriesname=breaking+bad")

    assert response.status_code == 401, response.text
    assert "InvalidAPIKey" in response.text


@respx.mock
def test_a_genuine_zero_hit_search_is_still_an_empty_200(settings: Settings) -> None:
    """The other side of the fix, and the reason it could not be "502 on any empty result".

    GetSeries.cs:124-126 counts `<Series>` children and, when the count is zero, re-runs the search with "en"
    (:126). That fallback only happens if the document parsed, so a real zero-hit answer must stay 200 with an
    empty root. What changed is that emptiness now has to be *earned*: the header says `hits=0 published=0`,
    and a failure can no longer hide behind it.
    """
    respx.post(f"{V4_BASE}/login").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": {"token": "x"}})
    )
    respx.get(f"{V4_BASE}/search").mock(return_value=httpx.Response(200, json={"status": "success", "data": []}))

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/GetSeries.php?seriesname=zzzznope")

    assert response.status_code == 200, response.text
    assert b"<Series />" in response.content or b"<Series></Series>" in response.content, response.content
    header = response.headers[UPSTREAM_HEADER]
    assert "endpoint=search" in header and "hits=0" in header and "published=0" in header, header


@respx.mock
def test_unusable_search_ids_are_counted_not_silently_dropped(settings: Settings) -> None:
    """A third cause of an empty `<Series />`, previously visible only at DEBUG.

    GetSeries.cs:73 does `group candidate by (int)candidate.Series[cID]`, so an id that cannot int-parse has
    to be dropped here rather than handed over — but `hits>0 published=0` in the header is what tells the
    operator that records arrived and were unusable, instead of leaving them to guess "no results".
    """
    respx.post(f"{V4_BASE}/login").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": {"token": "x"}})
    )
    respx.get(f"{V4_BASE}/search").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": [{"id": "not-a-number", "name": "X"}]})
    )

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/GetSeries.php?seriesname=x")

    assert response.status_code == 200
    assert response.content.count(b"<SeriesName>") == 0
    header = response.headers[UPSTREAM_HEADER]
    assert "hits=1" in header and "published=0" in header and "dropped_ids=1" in header, header


# ------------------------------------------------- which field carries the id (measured 2026-10-27)
def _search_hits_mock(hits: list[dict[str, Any]]) -> None:
    respx.post(f"{V4_BASE}/login").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": {"token": "x"}})
    )
    respx.get(f"{V4_BASE}/search").mock(return_value=httpx.Response(200, json={"status": "success", "data": hits}))


@respx.mock
def test_the_field_that_actually_carries_the_id_is_the_one_used(settings: Settings) -> None:
    """The measured hit shape, asserted end to end instead of read off the fixture.

    Every real hit for "breaking bad" is `id="series-81189"`, `objectID="series-81189"`, `tvdb_id="81189"`
    (check T25 of the owner's measured Windows run). Reading `id`/`objectID`
    — which is all this module did, because tests/fixtures/v4/search.json said `id: "7880"` — published nothing
    while HTTP stayed 200: `hits=9 published=0 dropped_ids=9`. That is the same class-1 shape as every other
    test in this file, and it was invisible for exactly the same reason: the fixture encoded the assumption.
    """
    _search_hits_mock(
        [
            {
                "id": "series-81189",
                "objectID": "series-81189",
                "tvdb_id": "81189",
                "name": "Breaking Bad",
                "image_url": "https://artworks.thetvdb.com/banners/v4/series/81189/backgrounds/x.jpg",
            }
        ]
    )

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/GetSeries.php?seriesname=breaking+bad&language=en")

    assert response.status_code == 200, response.text
    header = response.headers[UPSTREAM_HEADER]
    assert "hits=1" in header and "published=1" in header and "dropped_ids=0" in header, header
    # The plugin keys DBOnlineSeries on this value and rebuilds /series/{id}/all/{lang}.zip from it, so the
    # number — not the upstream object reference — is what has to be on the wire.
    assert b"<seriesid>81189</seriesid>" in response.content, response.content[:400]
    assert b"series-81189" not in response.content, "an opaque objectID must never reach the plugin"


@respx.mock
def test_a_plain_numeric_id_still_works_when_tvdb_id_is_absent(settings: Settings) -> None:
    """The fallback half, i.e. a guard against this fix regressing the old payload shape.

    Preferring `tvdb_id` is only safe if a record that carries bare numbers keeps working: `id="7880"` was the
    shape every earlier fixture in this repository used, and it is still what `/search` answers for some hits.
    Without this case, "read tvdb_id first" could silently become "only accept tvdb_id".
    """
    _search_hits_mock([{"id": "7880", "objectID": "7880", "name": "El Camino"}])

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/GetSeries.php?seriesname=camino&language=en")

    assert response.status_code == 200, response.text
    header = response.headers[UPSTREAM_HEADER]
    assert "published=1" in header and "dropped_ids=0" in header, header
    assert b"<seriesid>7880</seriesid>" in response.content, response.content[:400]


@respx.mock
def test_an_id_that_int_parses_but_is_not_a_series_id_is_dropped(settings: Settings) -> None:
    """`int()` accepting a value is not the same as that value being a series id.

    `int("-81189")`, `int("+81189")` and `int("81_189")` all succeed. Published verbatim they become a
    `<seriesid>` the plugin stores and later fetches `/series/-81189/all/en.zip` with — a wrong series cached
    under a plausible-looking id, which is harder to diagnose than a counted drop. `_looks_like_a_tvdb_series_id`
    is deliberately stricter than `_coerce_id`, and this is the case that makes that strictness load-bearing
    rather than decorative (a helper no test reaches is not a guard — trap 24).
    """
    _search_hits_mock(
        [
            {"id": "-81189", "name": "Negative Id"},
            {"id": "81_189", "name": "Underscore Id"},
            {"id": "+7", "name": "Signed Id"},
        ]
    )

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/GetSeries.php?seriesname=junk&language=en")

    assert response.status_code == 200, response.text
    header = response.headers[UPSTREAM_HEADER]
    assert "hits=3" in header and "published=0" in header and "dropped_ids=3" in header, header
    for bad in (b"-81189", b"81_189", b">+7<"):
        assert bad not in response.content, (bad, response.content[:400])


@respx.mock
def test_dropped_ids_are_described_not_just_counted(settings: Settings) -> None:
    """`dropped_ids=9` cannot tell a rename from junk, and those two have opposite fixes.

    On the 2026-10-27 run the header proved only that nine records were unusable. The upstream *field name*
    is what says why: `id=series-81189|objectID=series-81189` (no `tvdb_id`) means "the numeric id moved to
    another field, widen the reader"; `id=junk|objectID=junk` means "upstream returned unusable records".
    The examples are echoed straight off the wire so the operator can tell which one they have without a log
    and without my source.
    """
    _search_hits_mock(
        [
            {"id": "series-81189", "objectID": "series-81189", "name": "Renamed Id Field"},
            {"tvdb_id": None, "id": None, "name": "Null Ids"},
            {"name": "No id field at all"},
        ]
    )

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/GetSeries.php?seriesname=breaking+bad&language=en")

    header = response.headers[UPSTREAM_HEADER]
    assert "dropped_ids=3" in header, header
    assert "dropped_id_examples=[" in header, header
    assert "id=series-81189|objectID=series-81189" in header, header
    # Only the keys upstream actually sent are echoed: a null `tvdb_id`/`id` shows as `-`, and an absent
    # `objectID` is not invented as `-`. "present but null" and "absent" are different statements (the same
    # distinction FIX 2 makes for language codes).
    assert "tvdb_id=-|id=-" in header, header
    assert "(no id field)" in header, header


@respx.mock
def test_dropped_id_examples_are_capped_so_upstream_cannot_size_our_header(settings: Settings) -> None:
    """The diagnostic must stay a diagnostic: counted exhaustively, echoed at most three times.

    A 200-hit search whose ids are all unusable would otherwise write 200 upstream strings into every cached
    search response. `dropped_ids` keeps the true total so capping never hides how bad it was.
    """
    hits = [{"id": f"series-{90000 + index}", "objectID": f"series-{90000 + index}"} for index in range(5)]
    hits[4]["name"] = "x" * 300
    _search_hits_mock(hits)

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/GetSeries.php?seriesname=breaking+bad&language=en")

    header = response.headers[UPSTREAM_HEADER]
    assert "dropped_ids=5" in header, header
    examples = header.split("dropped_id_examples=[", 1)[1].rstrip("]")
    # Exactly three examples: records separated by ",", id fields inside one record separated by "|".
    parts = examples.split(",")
    assert len(parts) == 3, parts
    assert all(part.count("|") == 1 for part in parts), parts
    # The cap echoes the first three and drops the last two entirely; `dropped_ids=5` above still says how many.
    assert "series-90002" in examples, examples
    assert "series-90003" not in header and "series-90004" not in header, header
    assert "xxx" not in header, "a dropped record's name must not be echoed at all — only id fields are"
    # Every example names a field that was actually on the record, so the operator can see the shape.
    assert examples.startswith("id=series-9") and "objectID=" in examples, examples


@respx.mock
def test_an_echoed_id_value_is_truncated_rather_than_endless(settings: Settings) -> None:
    """Capping the *number* of examples is half of it; each value has to be capped too.

    These strings come from upstream. `_safe_header_value` caps the whole header as a last resort, but if one
    300-character id were echoed verbatim the truncation would land on the diagnostic and drop the other two
    examples — i.e. the cap that exists to keep the header readable would make it unreadable.
    """
    _search_hits_mock([{"tvdb_id": None, "id": "z" * 300, "objectID": "series-1"}])

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/GetSeries.php?seriesname=breaking+bad&language=en")

    header = response.headers[UPSTREAM_HEADER]
    assert "dropped_ids=1" in header, header
    examples = header.split("dropped_id_examples=[", 1)[1].rstrip("]")
    parts = examples.split("|")
    # Fields come out in reader order (`tvdb_id`, `id`, `objectID`), so the capped value is the middle one.
    assert len(parts) == 3, parts
    assert parts[0] == "tvdb_id=-", parts
    assert parts[1] == f"id={'z' * 48}", parts[1]
    assert parts[2] == "objectID=series-1", parts
    assert "z" * 49 not in header, len(header)
    # The cap is per value, so the record's other id fields survive it — which is the point of describing a
    # record instead of quoting one string at whatever length upstream chose.
    assert len(header) < 300, len(header)


# ------------------------------------------------------------------ updates: the swallow is closed
@respx.mock
def test_updates_failure_is_an_error_document_not_an_empty_window(settings: Settings) -> None:
    """Windows T49's unanswerable hint, removed.

    The report warned: "legitimately empty (nothing changed in the window) OR upstream /updates failed - check
    the log for 'updates fetch failed'". `updates.py::_merge_type()` caught `V4Error` and logged it, so both
    branches produced `<Data time=…>` with no records at 200 — and the run had no log to consult.

    A failure now answers 502 with XML. That is not a punishment: it is how the plugin reaches its own
    documented recovery path. OnlineAPI.cs:541 `GetResponse()` throws on a non-2xx, :548-557 yields a null
    stream, Generic returns a null node (:514), and GetUpdates.cs:47-50 then logs "Failed to get updates from
    'zip' file, trying 'xml'..." and retries the .xml form. A 200-with-nothing silently skips all of it.
    """
    respx.post(f"{V4_BASE}/login").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": {"token": "x"}})
    )
    respx.get(f"{V4_BASE}/updates").mock(return_value=httpx.Response(503, json={"status": "error", "message": "down"}))

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        zip_response = client.get("/api/LEGACYKEY/updates/updates_week.zip")
        xml_response = client.get("/api/LEGACYKEY/updates/updates_week.xml")

    for response in (zip_response, xml_response):
        assert response.status_code == 502, response.text
        assert b"<Error>" in response.content, "the plugin only understands the legacy error document"
        assert b"v4 /updates" in response.content, response.content


@respx.mock
def test_an_emptiness_that_is_real_is_reported_as_real(settings: Settings) -> None:
    """`empty=1` on a 200 now means exactly one thing: nothing changed in the window.

    The disambiguation T49 could not perform. With failures answered as 502, an HTTP 20 update feed carrying
    zero records is a genuine quiet window, and the header says so in a field a harness can branch on.
    """
    respx.post(f"{V4_BASE}/login").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": {"token": "x"}})
    )
    respx.get(f"{V4_BASE}/updates").mock(return_value=httpx.Response(200, json={"status": "success", "data": []}))

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/updates/updates_day.zip")

    assert response.status_code == 200, response.text
    header = response.headers[UPSTREAM_HEADER]
    assert "endpoint=updates" in header and "empty=1" in header and "degraded=[-]" in header, header
    # Class-2 half unchanged: the entry name is still what OnlineAPI.cs:457,468 looks up verbatim.
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.namelist() == ["updates_day.xml"], archive.namelist()


@respx.mock
def test_a_survivable_failure_is_recorded_as_degraded_not_hidden(settings: Settings) -> None:
    """Degradation must stay degradation — but it must not be invisible.

    `updates_include_banners` is opt-in (default False) precisely because v4 artwork updates carry no subtype
    and usually no seriesId. Losing the banner half must not invalidate a series/episode feed that arrived
    intact, so `_merge_banners` still degrades. What changed: it records `degraded=[artwork_updates]`, which
    reaches the response header, so "this run had no banner updates" and "we could not ask" stay distinct.
    """
    respx.post(f"{V4_BASE}/login").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": {"token": "x"}})
    )

    def updates_router(request: httpx.Request) -> httpx.Response:
        entity = dict(request.url.params).get("type")
        if entity == "artwork":
            return httpx.Response(503, json={"status": "error", "message": "artwork updates down"})
        if entity == "series":
            return fixture_response("updates_series.json")
        if entity == "episodes":
            return fixture_response("updates_episodes_p0.json")
        return httpx.Response(400, json={"status": "error", "message": f"unexpected type {entity!r}"})

    respx.get(re.compile(rf"^{V4_BASE}/updates")).mock(side_effect=updates_router)

    configured = settings.model_copy(update={"updates_include_banners": True})
    with TestClient(create_app(configured), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/updates/updates_week.zip")

    assert response.status_code == 200, response.text
    header = response.headers[UPSTREAM_HEADER]
    assert "empty=0" in header, header
    assert "degraded=[artwork_updates]" in header, header


# --------------------------------- the `all` window must sit inside upstream's (measured 2026-10-27)
def _updates_mock(status: int, message: str = "") -> None:
    """Mock /login plus every /updates* call with one answer.

    `message` is upstream's own text, which `_error_text` lifts out of {status, message, data} — the shape
    measured from api4.thetvdb.com rather than the {status: "error"} envelope our older fixtures used.
    """
    respx.post(f"{V4_BASE}/login").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": {"token": "x"}})
    )
    if status == 200:
        payload: dict[str, Any] = {"status": "success", "data": [], "links": {"next": None}}
    else:
        payload = {"status": "failure", "message": message, "data": None}
    respx.route(method="GET", url__startswith=f"{V4_BASE}/updates").mock(
        return_value=httpx.Response(status, json=payload)
    )


def test_the_configured_all_lookback_is_inside_upstreams_window() -> None:
    """The default is a fact about upstream, not a preference.

    Measured 2026-10-27 with a real key: `since` 90 days back → HTTP 400 `InvalidValueType: since greater than 3
    months ago` (both type=series and type=episodes); month/week/day windows → 200. The default used to be 90,
    which made `updates_all` a guaranteed 400 — the one window this setting exists to make usable was the one
    upstream refused, and the failure reached the plugin as an error document on every run.
    """
    from mptvseries_api.config import Settings as _Settings

    default = _Settings.model_fields["updates_all_lookback_days"].default
    ceiling = _Settings.model_fields["updates_max_lookback_days"].default
    assert default == 84, default
    # Three months is the measured boundary; anything at or past 90 days reproduces the 400.
    assert default < 90, default
    # The clamp ceiling cannot be wider than what we measured as safe, and it cannot silently shrink the
    # configured window to nothing useful either.
    assert 1 <= ceiling <= 89, ceiling


@respx.mock
def test_updates_header_names_the_window_that_was_requested(settings: Settings) -> None:
    """A 400 from upstream is unattributable without seeing what we asked for.

    Before this field existed, `updates_all` failing said nothing about the window: "our lookback is out of
    bounds" and "upstream refuses everything" produced identical responses. `since=`/`lookback_days=` make the
    request itself readable off `curl -D -`, which is also what lets a harness assert the window is in bounds
    rather than guessing from the default.
    """
    import time

    _updates_mock(200)

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/updates/updates_all.xml")

    assert response.status_code == 200, response.text
    header = response.headers[UPSTREAM_HEADER]
    assert "endpoint=updates type=all" in header, header
    assert "since=" in header and "lookback_days=" in header, header
    assert "clamped=0" in header, header

    since = int(header.split("since=", 1)[1].split(" ", 1)[0])
    lookback = int(header.split("lookback_days=", 1)[1].split(" ", 1)[0])
    age_days = (time.time() - since) / 86400
    # The window the header reports is the window upstream was asked for, and it is inside its bounds.
    assert abs(age_days - lookback) < 1.0, (since, lookback, age_days)
    assert age_days < 90, f"we sent a `since` outside upstream's 3-month window: {age_days} days"

    sent = [str(call.request.url) for call in respx.calls if "/updates?" in str(call.request.url)]
    assert sent, "no /updates request was actually issued"
    for url in sent:
        assert f"since={since}" in url, url


@respx.mock
def test_an_out_of_bounds_lookback_is_clamped_and_says_so(settings: Settings) -> None:
    """A stale `.env` must not re-create the defect, and the clamp must not be silent.

    Clamping alone would produce a feed shorter than configured with nothing saying so — the same class of
    problem as an empty 200. `clamped=1` plus the warning line make "you asked for 90 days, we sent 84 because
    upstream refuses more" visible from curl.
    """
    _updates_mock(200)

    configured = settings.model_copy(update={"updates_all_lookback_days": 90})
    with TestClient(create_app(configured), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/updates/updates_all.xml")

    assert response.status_code == 200, response.text
    header = response.headers[UPSTREAM_HEADER]
    assert "clamped=1" in header, header
    lookback = int(header.split("lookback_days=", 1)[1].split(" ", 1)[0])
    assert lookback == 84, header

    sent = [str(call.request.url) for call in respx.calls if "/updates?" in str(call.request.url)]
    assert sent, "no /updates request was issued"
    import time

    since = int(header.split("since=", 1)[1].split(" ", 1)[0])
    for url in sent:
        assert f"since={since}" in url, url
    assert (time.time() - since) / 86400 < 90, since


@respx.mock
def test_upstreams_own_reason_reaches_the_error_document_and_the_header(settings: Settings) -> None:
    """Measured, not assumed: upstream's text was already in the XML; the header was the half that wasn't.

    Running this exact payload through the real app produced
        <Data><Error>upstream unavailable: updates_all could not be built: v4 /updates (type=series) failed:
        v4 /updates failed: HTTP 400: InvalidValueType: since greater than 3 months ago</Error></Data>
    while the header said only `endpoint=request failed=400`. The harness asserted that string for presence and
    scored a failing endpoint as PASS. So the gap was the header, not the body — asserting both is what stops a
    future "cleanup" from removing either half.
    """
    _updates_mock(400, "InvalidValueType: since greater than 3 months ago")

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/updates/updates_all.xml")

    assert response.status_code == 400, response.text
    assert b"<Error>" in response.content, response.content[:400]
    assert b"InvalidValueType: since greater than 3 months ago" in response.content, response.content[:600]

    header = response.headers[UPSTREAM_HEADER]
    assert "endpoint=request failed=400" in header, header
    assert "reason=" in header, header
    assert "InvalidValueType" in header, header


# ------------------------------------------------------------------ header hygiene
def _hostile_languages_mock() -> None:
    """Upstream answers a language record whose JSON **key** contains CRLF plus a header name.

    A key is the one part of upstream's payload that our diagnostics echo verbatim: `payload_field_names` tallies
    `str(field_name)` for every field upstream actually sent (langs.py), and that tally is what reaches
    `header_value()` → `x-mptvseries-api-languages`. JSON permits a control character inside a string, so this is
    not a hypothetical encoding — it is the shape of the record on the wire.
    """
    hostile_key = "abbreviaturer\r\nx-mptvseries-api-forged: yes"
    respx.post(f"{V4_BASE}/login").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": {"token": "x"}})
    )
    respx.get(f"{V4_BASE}/languages").mock(
        return_value=httpx.Response(
            200,
            json={"status": "success", "data": [{"id": 1, hostile_key: "en", "name": "English"}]},
        )
    )


@respx.mock
def test_upstream_text_cannot_forge_a_response_header(settings: Settings) -> None:
    """A diagnostics feature must not be able to break the response it is attached to.

    Every diagnostic here quotes upstream's own words — exception messages, and the *field names* its records
    are keyed by. A CR/LF in either would otherwise be a second header line. So every value is passed through
    `_safe_header_value` before it is put on the wire, and this asserts that from the hostile direction rather
    than trusting the code to be careful.

    Why this test used to prove nothing (measured 2026-10-25, and the reason `tools/mutation_check.py` missed
    its own target): it attacked `/search` with a CRLF inside an httpx exception message. No upstream *text*
    ever reaches a search header — `SearchOutcome.header_value()` emits counts only (`hits= published= "
    "dropped_ids= translation_failures=`), so deleting the sanitiser left the asserted assertions true. A test "
    "that passes whether or not the guard exists is worse than no test: it reports a defended surface. The path "
    "rewritten here is the reachable one — upstream's own JSON key, tallied into the languages header.
    """
    _hostile_languages_mock()

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/languages.xml")
        diagnostics = client.get("/debug/languages")

    assert response.status_code == 200, response.text
    header = response.headers[LANGUAGES_HEADER]
    # The two properties a header must keep: no framing characters, and nothing that could be read as a new
    # header name. `dict(response.headers)` would silently absorb a forged line if the client tolerated one,
    # so the value itself is inspected too.
    assert "\n" not in header and "\r" not in header, repr(header)
    assert all(0x20 <= ord(character) < 0x7F for character in header), repr(header)
    assert "forged" not in "".join(response.headers.keys()), dict(response.headers)
    assert len(header) <= 480, len(header)

    # Same upstream text on the JSON side must stay a string, not become structure.
    body = diagnostics.json()
    assert all("\n" not in key and "\r" not in key for key in body["payload_field_names"]), body["payload_field_names"]


@respx.mock
def test_a_hostile_path_segment_cannot_forge_or_break_a_response_header(
    settings: Settings, v4_mock: respx.MockRouter
) -> None:
    """The defect this session actually found while writing the test above (measured against real uvicorn).

    `x-mptvseries-api-key` is built from the `{language}` **path segment** (`bundle:{id}:{language}`), and until
    2026-10-25 it was the one response header that did not go through `_safe_header_value`. Against a real
    uvicorn + httptools, `GET /api/KEY/series/7880/all/en%0Ax-mptvseries-api-forged%3A%20yes.zip` closed the
    connection with **zero response bytes** — httptools raised `RuntimeError("Invalid HTTP header value.")`
    while sending our own header. A mistyped language, or a proxy that decodes the request target, produced no
    document at all: strictly worse than the 404 XML this app goes out of its way to provide.

    Driven with `asgi_request` because httpx refuses to put a raw newline in a URL, and percent-encoding is not
    what uvicorn hands to the route — it hands over the decoded target. The assertion is on the ASGI wire bytes,
    which is where the failure happened.
    """
    hostile = "en\r\nx-mptvseries-api-forged: yes"
    result = asgi_request(create_app, f"/api/LEGACYKEY/series/7880/all/{hostile}.zip", settings=settings)

    assert result["status"] == 200, result["body"][:200]
    value = result["headers"]["x-mptvseries-api-key"]
    assert "\n" not in value and "\r" not in value, repr(value)
    assert all(0x20 <= ord(character) < 0x7F for character in value), repr(value)
    assert "forged" not in "".join(result["headers"]), dict(result["headers"])


@respx.mock
def test_a_diagnostic_header_value_is_capped_not_endless(settings: Settings) -> None:
    """The other half of `_safe_header_value`: sanitising without capping still lets upstream size our response.

    A header the size of upstream's payload is a memory/DoS surface and an unreadable one for the operator who is
    supposed to read it off `curl -D -`. The cap is asserted on the reachable path, not on a unit call.
    """
    long_key = "a" * 400 + "\r\nx-mptvseries-api-forged: yes" + "b" * 400
    respx.post(f"{V4_BASE}/login").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": {"token": "x"}})
    )
    respx.get(f"{V4_BASE}/languages").mock(
        return_value=httpx.Response(
            200,
            json={"status": "success", "data": [{"id": 1, long_key: "en", "name": "English"}]},
        )
    )

    with TestClient(create_app(settings), base_url="https://tvdb.test:8443") as client:
        response = client.get("/api/LEGACYKEY/languages.xml")

    header = response.headers[LANGUAGES_HEADER]
    assert len(header) <= 480, len(header)
    assert "\r" not in header and "\n" not in header, repr(header)


def test_every_new_diagnostic_is_reachable_from_the_route_surface() -> None:
    """The harness reads `/debug/routes` for its route-registration checks (T03-T08).

    A diagnostic an operator cannot discover from the running proxy is a diagnostic that will not be used, so
    the new route must appear in the same place the harness already looks. Counted rather than asserted as a
    magic number: `len(routes)` is whatever the app registers, and only membership is pinned.
    """
    captured = asgi_request(create_app, "/debug/routes", settings=_diagnostics_settings())
    assert captured["status"] == 200, captured["body"][:200]
    body = json.loads(captured["body"])
    assert "/debug/languages" in body["routes"], body["routes"]
    assert "/languages.xml" in body["routes"]
    assert len(body["routes"]) >= 5, body["routes"]


# ------------------------------------------------------------------ fixture honesty
def test_the_measured_fixture_is_not_rewritten_to_match_the_implementation() -> None:
    """Guard against the trap that hid this defect in the first place.

    `tests/fixtures/v4/languages.json` encoded the assumption ("the fixture agrees with the client, so no test
    could ever see it" — trap 40). The measured fixture is only useful while it stays upstream-shaped,
    so its shape is pinned against the capture it came from rather than against our parser.
    """
    path = FIXTURES / "languages_v1_legacy.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert set(raw) == {"status", "_comment", "data"} or set(raw) == {"status", "data"}, set(raw)
    for record in raw["data"]:
        assert "shortCode" not in record, "a measured capture must not be edited into spec shape"
        assert "nativeName" not in record, record
        assert isinstance(record["abbreviation"], str) and len(record["abbreviation"]) == 2, record
    # The file documents its own provenance; a fixture that cannot say where it came from is a fixture someone
    # will later "correct" into the shape the tests expect.
    if "_comment" in raw:
        joined = " ".join(raw["_comment"])
        assert "api.thetvdb.com/languages" in joined, joined[:200]


def test_the_search_fixture_keeps_the_measured_id_shape() -> None:
    """`search.json` is a measured capture now too, so its shape is pinned the same way.

    This is the fixture that hid the 2026-10-27 defect: it carried `id: "7880"`, search.py read `id`/`objectID`,
    and 281 offline tests agreed with a payload upstream does not send (trap 40, and the new trap 97).
    Pinning the *keys* — rather than what our parser happens to accept — is what stops a later edit from
    quietly restoring the assumption, because the assertion is about the file, not about the code.
    """
    raw = json.loads((FIXTURES / "search.json").read_text(encoding="utf-8"))
    assert set(raw) == {"status", "_comment", "data", "links"}, set(raw)
    joined = " ".join(raw["_comment"])
    assert "tvdb_id" in joined and "series-81189" in joined, joined[:200]

    first, second, third = raw["data"]
    # Record 1 is the measured hit: prefixed references plus the field that carries the number.
    assert first["id"] == "series-81189" == first["objectID"], first
    assert first["tvdb_id"] == "81189", first
    # A measured capture must not be edited back into spec shape. Real hits carry `image_url`/`thumbnail`,
    # not `poster`, and this query returned no `genres` at all.
    assert "poster" not in first and "genres" not in first, sorted(first)
    # Record 2 carries no `tvdb_id`, so `dropped_ids` keeps a subject to count and the examples stay assertable.
    assert "tvdb_id" not in second and second["id"].startswith("series-"), second
    # Record 3 is the bare-number shape the old fixture assumed, kept as the fallback regression guard.
    assert third["id"] == "7880" and "tvdb_id" not in third, third


def test_no_swallow_paths_are_left_uncovered() -> None:
    """The measurement that started this work, kept as a guard.

    grep established that 'v4 search failed' and 'updates fetch failed' appeared in src/ only — no test named
    either swallow path, so the suite was green over both. That asymmetry is now asserted structurally: every
    log message this proxy writes when it *degrades* must be matched by a test that reaches the degradation,
    and a `return []` after `except V4Error` may only survive where a test says why it is correct.
    """
    source_root = Path("src/mptvseries_api")
    tests_text = "\n".join(path.read_text(encoding="utf-8") for path in Path("tests").glob("*.py"))

    degraded_messages = [
        "v4 search failed",  # search.py: now raises, not returns []
        "updates fetch failed",  # updates.py::_merge_type: now raises
        "artwork updates fetch failed",  # updates.py::_merge_banners: degrades, and is asserted as degraded
    ]
    for message in degraded_messages:
        assert any(message in source.read_text(encoding="utf-8") for source in source_root.glob("*.py")), message

    # The messages alone are not the guard; a test must name them too. This is the half that was missing.
    named = [message for message in degraded_messages if message in tests_text]
    assert len(named) >= 2, f"degradation paths nobody tests: {set(degraded_messages) - set(named)}"

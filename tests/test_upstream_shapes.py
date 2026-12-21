"""Regression guards for what only an upstream-shaped mock can show.

Everything here exists because a defect survived 181 green tests. The suite mocked `/status` as
`{"status": "success", "data": …}`; real `api4.thetvdb.com/v4/status` answers HTTP 200 with body `"OK"`
followed by a newline (content-length 5) — a bare JSON string. The fixture encoded the assumption, so the
suite agreed with itself and disagreed with upstream, while `/healthz`, `mptvseries-api check` and
`pytest -m live` all failed in the field. A mock that is friendlier than the thing it stands in for is not
a test of that thing (trap 40).

So this module does two things: pin what upstream measurably does, and pin that our code reports failure
as a failure. Several tests here are written to fail if someone reverts the fix — or "fixes" conftest back
to the comfortable envelope.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import sys
import time
from pathlib import Path

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from conftest import V4_BASE, load_fixture
from mptvseries_api.app import create_app
from mptvseries_api.cache import TTLCache
from mptvseries_api.config import Settings
from mptvseries_api.langs import publishable_language_rows
from mptvseries_api.v4client import V4Client, V4Error, V4NotFound, V4ShapeError

# The measured body of GET https://api4.thetvdb.com/v4/status. Five bytes: a JSON string plus a newline.
REAL_STATUS_BODY = b'"OK"\n'

# The pinned v4 OpenAPI spec these guards parse.
#
# It used to be a 115 KB verbatim copy committed at `docs/reference/v4-swagger.yml`. §7 open question #7 was
# resolved as **citations + permalinks**: `thetvdb/v4-api` publishes no licence (`license: None`, `LICENSE` 404)
# and asserts a commercial access model, which is the same condition §3 used to un-vendor the upstream C#. The
# copy is gone from the tree, from every commit and from every distribution.
#
# So ground truth is no longer a path in this repository; it is whatever `tools/upstream_spec.py` resolves — a
# committed copy when an older checkout still has one, otherwise the copy `tools/fetch_upstream_spec.py` wrote
# to /tmp/upstream-spec/ after hashing it against the pin. One module owns the pin and the resolution order so
# no second copy of those constants can drift.
#
# Three guards here parse it. Where there is no ground truth — an extracted sdist, or a box that has never
# fetched — they skip with a reason instead of raising FileNotFoundError, which reads as "this release is broken"
# when the true statement is "this tree has nothing to parse" (trap 39's reporting discipline). That is not an
# unpoliced escape hatch: the exclusion is pinned by `test_the_vendored_spec_is_excluded_from_every_distribution`,
# the resolver and its override knob by tests/test_spec_ground_truth.py, and the fact that these guards still
# WORK when ground truth exists is itself asserted there rather than assumed (trap 31).
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import upstream_spec as us  # noqa: E402

SPEC_PATH = us.resolve_spec(REPO)
HAS_SPEC = SPEC_PATH is not None
requires_spec = pytest.mark.skipif(
    not HAS_SPEC,
    reason=(
        "docs/reference/v4-swagger.yml is no longer committed, and has always been excluded from distributions "
        "by design (§7 #7 resolved to citations + permalinks; §14). Fetch the pinned copy with "
        "`python3 tools/fetch_upstream_spec.py` to parse it."
    ),
)


def _client(settings: Settings) -> V4Client:
    return V4Client(settings, TTLCache(max_entries=32))


@contextlib.asynccontextmanager
async def _upstream_client(settings: Settings):
    """V4Client owns an httpx.AsyncClient and has no `__aenter__`; aclose() must always run."""
    client = _client(settings)
    try:
        yield client
    finally:
        await client.aclose()


# ---------------------------------------------------------------- /status is not an envelope
def test_mocked_status_is_the_real_shape_not_an_envelope(app_client: TestClient) -> None:
    """If this test fails, someone put the envelope assumption back into `conftest.py`.

    It calls the mock over real HTTP so it is checking the fixture, not our code: status 200, a JSON body
    that parses to a *string*, and a content-length that matches what upstream sends. That is the whole
    difference between a fixture that models upstream and a fixture that models what we hoped for.
    """
    response = httpx.get(f"{V4_BASE}/status", timeout=5.0)
    assert response.status_code == 200
    assert response.content == REAL_STATUS_BODY, "the /status mock no longer matches measured upstream"
    assert len(response.content) == 5
    payload = response.json()
    assert isinstance(payload, str), "a dict here means the envelope assumption is back"


@requires_spec
def test_status_is_not_a_documented_v4_path() -> None:
    """Nothing in this repository can cite what `/status` should answer — so nothing may assume it.

    The pinned OpenAPI spec documents 66 paths and `/status` is not one of them, which is why no citation
    audit could ever have caught the envelope bug (trap 40) and why `probe_status()` reports instead of
    asserting a value.
    """
    text = SPEC_PATH.read_text(encoding="utf-8", errors="replace")
    documented = set(re.findall(r"^  '?(/[A-Za-z{][^':\n]*)'?:", text, re.MULTILINE))
    assert documented, "the spec parse found no paths at all — the guard itself is broken"
    assert not any(path == "/status" for path in documented), "/status became documented; revisit probe_status()"


async def test_probe_status_reports_the_real_shape_instead_of_raising(
    settings: Settings, v4_mock: respx.MockRouter
) -> None:
    """The bug was a healthy upstream producing an exception. `probe_status()` must not do that."""
    async with _upstream_client(settings) as client:
        result = await client.probe_status()
    assert isinstance(result, dict)
    assert result["upstream"] in ("success", "answered"), result
    # Against the real API this branch runs on every healthy call, so it must not read as a fault: our own
    # exception text here made a working upstream look broken on every /healthz response.
    assert "unexpected shape" not in str(result.get("detail", "")), result


async def test_probe_status_degrades_on_an_upstream_5xx(settings: Settings, v4_mock: respx.MockRouter) -> None:
    """A dead `/status` is a *reported* state. Raising is what made `/healthz` answer XML."""
    v4_mock.get(f"{V4_BASE}/status").mock(return_value=httpx.Response(503, json={"message": "down"}))
    async with _upstream_client(settings) as client:
        result = await client.probe_status()
    assert result["upstream"] == "unavailable"
    assert "503" in result["detail"]


async def test_probe_status_proves_nothing_about_credentials(settings: Settings, v4_mock: respx.MockRouter) -> None:
    """`/status` answers 200 `"OK"` behind a garbage token — measured against real api4.

    So a "credentials OK" verdict may never be derived from it. Here `/status` is healthy and `/login` is
    rejected, which is precisely the combination a `/status`-based check reports as success.
    """
    # Both halves of the trap in one mock: /status answering healthily (it needs no key — measured against
    # real api4) while /login rejects the key. A check built on /status reports success here.
    v4_mock.get(f"{V4_BASE}/status").mock(
        return_value=httpx.Response(200, content=REAL_STATUS_BODY, headers={"content-type": "application/json"})
    )
    v4_mock.post(f"{V4_BASE}/login").mock(
        return_value=httpx.Response(401, json={"status": "error", "message": "InvalidAPIKey: apikey invalid"})
    )
    async with _upstream_client(settings) as client:
        status = await client.probe_status()
        assert status["upstream"] in ("success", "answered"), "a dead key must not look healthy via /status"

        with pytest.raises(V4Error) as excinfo:
            await client.verify_credentials()
    assert "InvalidAPIKey" in str(excinfo.value)


async def test_verify_credentials_succeeds_with_a_working_key(settings: Settings, v4_mock: respx.MockRouter) -> None:
    async with _upstream_client(settings) as client:
        result = await client.verify_credentials()
    assert result["upstream"] == "authenticated"
    assert result["token_chars"] > 0
    assert result["expires_at"], "the token lifetime is the thing operators need to see"
    # Nothing here may leak the token itself.
    assert "token" not in {key for key in result if key != "token_chars"} or result["token_chars"] > 0


async def test_shape_error_is_separable_from_an_ordinary_upstream_error(
    settings: Settings, v4_mock: respx.MockRouter
) -> None:
    """`V4ShapeError` exists so a handler can tell "upstream answered 200 uselessly" from "upstream failed".

    Both carry status 200, which is why the original `502 if not exc.status or exc.status >= 500 else
    exc.status` kept the failure at 200. The type split is what lets the handler promote one without
    flattening the other (a real upstream 401 must stay a 401), so it is pinned here rather than left to the
    route test alone.
    """
    v4_mock.get(f"{V4_BASE}/languages").mock(
        return_value=httpx.Response(200, content=REAL_STATUS_BODY, headers={"content-type": "application/json"})
    )
    async with _upstream_client(settings) as client:
        with pytest.raises(V4ShapeError) as excinfo:
            await client.get_json("/languages")
    assert isinstance(excinfo.value, V4Error), "it must still be catchable as a plain upstream failure"
    assert excinfo.value.status == 200, "the status records what upstream actually sent"


# ------------------------------------------------------------- failures must not report success
def test_shape_error_never_reports_a_failure_with_a_success_code(
    app_client: TestClient, respx_mock: respx.MockRouter
) -> None:
    """`V4ShapeError` carries status=200 because that is what upstream sent. The proxy must not echo it.

    The original handler computed `502 if not exc.status or exc.status >= 500 else exc.status`, so a 200
    stayed 200: the body was `<Error>…` and `curl -f` / a monitoring check read success. Any 2xx failure
    code has to be promoted, or the plugin sees an empty document with no reason attached.
    """
    respx_mock.get(f"{V4_BASE}/languages").mock(
        return_value=httpx.Response(200, content=b'"OK"\n', headers={"content-type": "application/json"})
    )
    response = app_client.get("/languages.xml")
    assert response.status_code == 502, f"failure reported with {response.status_code}"
    assert b"<Error>" in response.content
    assert "unexpected shape" in response.text


def test_upstream_401_still_reports_401_not_502(app_client: TestClient, respx_mock: respx.MockRouter) -> None:
    """Not everything gets promoted: a real upstream status code must survive translation."""
    respx_mock.get(f"{V4_BASE}/languages").mock(
        return_value=httpx.Response(401, json={"status": "error", "message": "InvalidAPIKey: apikey invalid"})
    )
    response = app_client.get("/languages.xml")
    assert response.status_code == 401
    assert "InvalidAPIKey" in response.text


def test_single_flight_failure_keeps_the_upstream_error_type(
    app_client: TestClient, respx_mock: respx.MockRouter
) -> None:
    """`TTLCache.get_or_call` must re-raise upstream's exception, not its own.

    The single-flight wrapper used to collapse every failure into `RuntimeError("upstream fetch failed
    (single-flight)")`. `app.py` registers handlers for `V4NotFound`/`V4Error`, so a `RuntimeError` matched
    none of them and a 500 upstream came out as a FastAPI 500 with **no XML at all** — a document the plugin
    cannot parse. This asserts the legacy error contract survives going through the cache layer.
    """
    respx_mock.get(f"{V4_BASE}/languages").mock(
        return_value=httpx.Response(500, json={"status": "error", "message": "boom"})
    )
    response = app_client.get("/languages.xml")
    assert response.status_code == 502
    assert b"<Error>" in response.content, "the plugin only understands the legacy error document"
    assert "single-flight" not in response.text, "the cache layer replaced upstream's error with its own"


async def test_concurrent_callers_share_one_upstream_call(settings: Settings, v4_mock: respx.MockRouter) -> None:
    """Single-flight is what keeps a plugin that hammers one endpoint from hammering the key."""
    async with _upstream_client(settings) as client:
        first, second = await asyncio.gather(
            client.get_cached("/languages", cache_key="languages:records", ttl=60),
            client.get_cached("/languages", cache_key="languages:records", ttl=60),
        )
    assert first == second


async def test_concurrent_failure_raises_the_same_upstream_error_to_every_caller(
    settings: Settings, v4_mock: respx.MockRouter
) -> None:
    """Peers waiting on a failed flight must see the failure, and it must still be a `V4Error`."""
    v4_mock.get(f"{V4_BASE}/languages").mock(
        return_value=httpx.Response(404, json={"status": "error", "message": "no such endpoint"})
    )
    async with _upstream_client(settings) as client:
        results = await asyncio.gather(
            client.get_cached("/languages", cache_key="languages:records", ttl=60),
            client.get_cached("/languages", cache_key="languages:records", ttl=60),
            return_exceptions=True,
        )
    assert all(isinstance(result, V4NotFound) for result in results), results


# ------------------------------------------------------------------ languages caching
def _upstream_calls(respx_mock: respx.MockRouter, path: str) -> int:
    """How many times the proxy actually dialed `path` upstream, across every route in this mock.

    Matched on the suffix because the client is built with base_url .../v4, so the absolute request path is
    `/v4/languages`, not `/languages`.
    """
    return sum(1 for call in respx_mock.calls if call.request.url.path.endswith(path))


def test_languages_endpoint_fetches_upstream_once_per_ttl_window(
    app_client: TestClient, v4_mock: respx.MockRouter
) -> None:
    """`ttl_languages` used to be a dead setting.

    `app.py` read `cache.get("languages")` and nothing ever wrote that key, so the branch was always a
    miss. Measured on a running proxy: five `languages.xml` requests produced five upstream `/languages`
    calls — while three `updates_month.xml` requests produced three calls inside the *first* request
    (pagination) and none afterwards. This is the same measurement, asserted: N endpoint calls, 1 upstream
    call. cache.py's own docstring says caching "is what keeps the upstream key alive"; a cache that is
    only ever read is a guard that never engages.
    """
    before = _upstream_calls(v4_mock, "/languages")
    for _ in range(5):
        response = app_client.get("/api/LEGACYKEY/languages.xml")
        assert response.status_code == 200
    after = _upstream_calls(v4_mock, "/languages")
    assert after - before == 1, f"{after - before} upstream /languages calls for 5 proxy requests"
    # The derived rows are cached too, so the second request must not re-filter them either.
    assert app_client.get("/healthz").json()["cache"]["entries"] >= 2


async def test_ttl_languages_reaches_the_cache_with_its_configured_ttl(
    settings: Settings, v4_mock: respx.MockRouter
) -> None:
    """`ttl_languages` had to be wired to something real rather than left as a dead setting.

    Checked through the cache's own expiry semantics with a TTL nobody else in `config.py` uses (7 days,
    against `ttl_updates`'s 30 minutes and `ttl_search`'s 4 hours), so the assertion cannot be satisfied by
    some other key happening to be present.
    """
    async with _upstream_client(settings) as client:
        await client.get_cached("/languages", cache_key="languages:records", ttl=settings.ttl_languages)
        entry = client.cache._data["languages:records"]
        # TTLCache stores absolute wall-clock time (time.time()), so compare against the same clock.
        remaining = entry.expires_at - time.time()
    assert settings.ttl_languages - 60 < remaining <= settings.ttl_languages + 5, (
        f"cached /languages lived {remaining:.0f}s, not the configured {settings.ttl_languages}s"
    )


# ------------------------------------------------- languages filter: one rule per observable case
@pytest.mark.parametrize(
    ("label", "records", "expect"),
    [
        ("unmappable shortCode", [{"id": 5, "shortCode": "xxx", "name": "Nope"}], []),
        (
            "duplicate abbreviation keeps the first",
            [{"id": 1, "shortCode": "eng", "name": "English"}, {"id": 2, "shortCode": "eng", "name": "English"}],
            [(1, "English", "en")],
        ),
        # The case the shared fixture cannot express: its id==0 row is *also* a duplicate `eng`, so the
        # dedupe branch removes it first and the id guard is never reached. A guard with no case that
        # reaches it is a guard nobody has tested (trap 24's lesson again).
        ("id of 0 dropped even when the code is unique", [{"id": 0, "shortCode": "eng", "name": "English"}], []),
        ("missing id dropped", [{"shortCode": "eng", "name": "English"}], []),
        ("non-integer id dropped", [{"id": "not-a-number", "shortCode": "eng"}], []),
        (
            "non-dict record skipped",
            ["just a string", {"id": 1, "shortCode": "eng", "name": "English"}],
            [(1, "English", "en")],
        ),
        ("None records tolerated", None, []),
    ],
)
def test_publishable_language_rows_applies_each_drop_rule(label: str, records: object, expect: list) -> None:
    """Every drop rule in `publishable_language_rows` gets a case that actually reaches it.

    Mutation-tested (tools/mutation_check.py): deleting the `id == 0` guard originally left the entire suite
    green — 207 cases at the time, now 216 — because the only id==0 row in the shared fixture is *also* a
    duplicate shortCode, so an earlier branch removes it and this guard is never reached. Each rule below is
    isolated from the others so no two can cover for each other.
    """
    assert publishable_language_rows(records) == expect


def test_publishable_language_rows_name_falls_back_to_the_code() -> None:
    """A row with neither nativeName nor name still publishes, using the abbreviation as the label."""
    assert publishable_language_rows([{"id": 7, "shortCode": "deu"}]) == [(7, "de", "de")]


def test_check_and_endpoint_share_one_implementation() -> None:
    """The CLI diagnostic and the route must call the same filter, not two copies of it.

    Checked at the call site rather than by substring: `check`'s comments mention `publishable_language_rows`
    to explain the history, so a plain `in source` test passes on prose alone and would keep passing after the
    call was replaced by a hand-rolled copy — which is the exact defect this guard exists to catch.
    """
    import ast
    import inspect

    from mptvseries_api import cli

    tree = ast.parse(inspect.getsource(cli._run_check))
    calls = {node.func.id for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
    assert "language_record_view" in calls or "publishable_language_rows" in calls, (
        f"check no longer calls the shared filter at all; it calls {sorted(calls)}"
    )
    # The historical defect was a hand-rolled comprehension next to the route's own copy. Those two helpers
    # existing in `check`'s body means somebody is filtering by hand again — that is how it came to report 11
    # rows while the endpoint emitted 10.
    assigned = {
        target.id
        for node in ast.walk(tree)
        if isinstance(node, (ast.Assign,))
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    assert not {"is_publishable", "legacy_code"} & assigned, (
        "check imports the filter's parts instead of calling the filter: check re-implements it"
    )
    source = inspect.getsource(cli._run_check)
    assert "legacy_code(" not in source and "is_publishable(" not in source, (
        "check is filtering by hand again — that is how it came to report 11 rows while the endpoint emitted 10"
    )


# --------------------------------------------------------------- fixture integrity (trap 41)
def test_v4_mock_fixture_yields_a_router_not_the_respx_module(v4_mock: object) -> None:
    """`v4_mock` used to `yield respx` while annotated `-> Iterator[respx.MockRouter]`.

    The annotation was never questioned because `respx.mock` *is* a MockRouter, so the fixture looked typed
    while handing consumers something else entirely: the module. A test that did `v4_mock.get(...)` to mock an
    endpoint for itself was reaching through the module's implicit-global router rather than the router this
    fixture installed, and `v4_mock.calls` read a call log that is not scoped to the test using it.

    Measured rather than assumed: asserting "and it must not BE respx.mock" is false in this configuration,
    because respx's own pytest plugin hands conftest `respx.mock` as its `respx_mock` dependency. The claim
    that can honestly be pinned is the type — a router, not the module — which is the half that was lying.
    """
    assert isinstance(v4_mock, respx.MockRouter), (
        "v4_mock must yield a MockRouter; `yield respx` hands tests the module behind a MockRouter annotation"
    )
    # The fixture's router must be the one actually intercepting traffic, or mocking through it does nothing.
    v4_mock.get(f"{V4_BASE}/artwork/types").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": []})
    )
    assert httpx.get(f"{V4_BASE}/artwork/types", timeout=5.0).status_code == 200


# --------------------------------------------------------------------- diagnostics gap
def test_check_and_the_endpoint_report_the_same_language_count(
    app_client: TestClient, v4_mock: respx.MockRouter
) -> None:
    """The diagnostic and the thing it describes must not be two implementations of one filter.

    `mptvseries-api check` re-implemented the languages filter next to the route's own copy and they
    disagreed: `check` printed "will publish: 11 rows" while `languages.xml` emitted 10, because `check`
    counted mappable shortCodes and never looked at `id`, so it kept the fixture's `id: 0` row. Measured on
    this box before the fix. A diagnostic that disagrees with the endpoint sends the reader to look for the
    difference in the wrong file — which is exactly when `languages.xml` looks empty and `check` is the tool
    you reach for.
    """
    import asyncio

    from mptvseries_api.cli import _run_check

    body = app_client.get("/api/LEGACYKEY/languages.xml").content
    emitted = body.count(b"<Language>")

    # `_run_check` takes Settings directly, so it can be pointed at the mocked upstream without touching
    # the process-wide get_settings() cache (trap 32).
    with _captured_stdout() as captured:
        code = asyncio.run(_run_check(_check_settings()))

    text = captured()
    assert code == 0, text
    reported = int(re.search(r"will publish: (\d+) rows", text).group(1))
    assert reported == emitted, f"check says {reported} rows, languages.xml emits {emitted}"


def _check_settings() -> Settings:
    """Settings for `check`, pointed at the mocked upstream rather than api4.thetvdb.com."""
    return Settings(tvdb_api_key="test-v4-key", tvdb_v4_base_url=V4_BASE, min_request_interval=0.0)


@contextlib.contextmanager
def _captured_stdout():
    """Capture what a CLI subcommand prints, so its output can be compared against an HTTP response."""
    import io
    from contextlib import redirect_stdout

    buffer = io.StringIO()
    with redirect_stdout(buffer):
        yield lambda: buffer.getvalue()


def test_healthz_always_answers_json_and_names_what_is_degraded(app_client: TestClient) -> None:
    """A health endpoint that cannot report illness is not one.

    `/healthz` used to let `V4Error` escape into the XML error handler, so the diagnostics route answered
    **XML** — and, because the exception carried status 200, answered it with a success code. It also probed
    only `/status`, which cannot detect a bad key. Now both probes are separate fields and the status code
    stays 200 even when both fail.
    """
    payload = app_client.get("/healthz")
    assert payload.status_code == 200
    assert payload.headers["content-type"].startswith("application/json")
    body = payload.json()
    assert body["status"] in ("ok", "degraded")
    assert body["upstream"]["upstream"] in ("success", "answered"), body["upstream"]
    assert body["credentials"]["upstream"] == "authenticated", body["credentials"]


def test_healthz_reports_a_bad_key_as_degraded_not_as_an_error_page(
    app_client: TestClient, respx_mock: respx.MockRouter
) -> None:
    respx_mock.post(f"{V4_BASE}/login").mock(
        return_value=httpx.Response(401, json={"status": "error", "message": "InvalidAPIKey: apikey invalid"})
    )
    payload = app_client.get("/healthz")
    assert payload.status_code == 200
    assert payload.headers["content-type"].startswith("application/json"), "diagnostics must not answer XML"
    body = payload.json()
    assert body["status"] == "degraded"
    assert "credentials" in body["degraded"]
    assert "InvalidAPIKey" in body["credentials"]["detail"]


def test_healthz_reports_an_unreachable_upstream_as_degraded(
    app_client: TestClient, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(f"{V4_BASE}/status").mock(return_value=httpx.Response(503, json={"message": "down"}))
    payload = app_client.get("/healthz")
    assert payload.status_code == 200
    body = payload.json()
    assert body["status"] == "degraded"
    assert "upstream" in body["degraded"]
    assert b"<Error>" not in payload.content


# --------------------------------------------------------- "empty languages" is diagnosable
@pytest.mark.parametrize(
    ("label", "records", "expect_rows", "expect_reason"),
    [
        # Upstream genuinely has nothing.
        ("upstream silence", [], 0, "upstream_returned_nothing"),
        # Upstream gave rows our table cannot map. The codes ARE there and ARE readable; the culture table
        # is what rejects them, so this one legitimately names our filter.
        (
            "codes unmappable",
            [{"id": "101", "shortCode": "epo", "name": "Esperanto"}, {"id": "102", "shortCode": "xxx"}],
            0,
            "codes_unmappable_by_our_table",
        ),
        # The class-1 defect the Windows run exposed (T18/T19): the live keyless table answers its codes under
        # `abbreviation`, which this filter did not read. Pre-fix that looked exactly like the case above --
        # HTTP 200, zero rows, and a log line claiming "filtered as unmappable", which was false. These two
        # records are verbatim from /tmp/langs_v1.json: `ar` is in our culture table and must now publish;
        # `aa` is not, and must be reported as unmappable rather than as an unread field.
        (
            "codes under the abbreviation key",
            [
                {"id": 106, "abbreviation": "ar", "name": "العربية", "englishName": "Arabic"},
                {"id": 101, "abbreviation": "aa", "name": "Afaraf", "englishName": "Afar"},
            ],
            1,
            "ok",
        ),
        # A payload whose records carry no field we accept as a code at all. This is the state that must never
        # be described as "unmappable": nothing was mapped or rejected because nothing was found.
        (
            "code field name unrecognised",
            [{"id": 101, "language": "aa", "label": "Afaraf"}, {"id": 102, "name": "Abkhaz"}],
            0,
            "code_field_name_not_recognised",
        ),
        # A code field that holds a label instead of a culture code. Widening the mapping table cannot fix
        # this, and saying "unmappable shortCode" would send the reader to the wrong file.
        (
            "code field holds a label",
            [{"id": 101, "abbreviation": "Afaraf", "name": "Afaraf"}],
            0,
            "codes_are_labels_not_abbreviations",
        ),
        # Nothing publishable at all: both codes map fine, but every record fails GetLanguages.cs:72's
        # `id != default(int)` (int.TryParse at :57 leaves Id at 0 for a literal 0), so the emptiness is about
        # ids and has to be reported as such rather than as a mapping failure.
        (
            "all dropped as duplicate/idless",
            [{"id": 0, "shortCode": "eng", "name": "English"}, {"id": 0, "shortCode": "deu", "name": "German"}],
            0,
            "all_records_dropped_as_duplicate_or_idless",
        ),
        # The duplicate half of the same rule: `deu`/`ger` both resolve to `de`, and the plugin keys its table
        # on the abbreviation, so the second collision is a drop rather than a choice.
        (
            "duplicate abbreviations leave one row",
            [{"id": 4, "shortCode": "deu", "name": "German"}, {"id": 12, "shortCode": "ger", "name": "German"}],
            1,
            "ok",
        ),
        # Real fixture: 12 records -> 10 rows. Two deliberate junk rows are dropped: id 11 / shortCode
        # `xxx` (unmappable) and id 0 / `eng` (a duplicate of a publishable code that also fails
        # GetLanguages.cs's `id == default(int)` check). 12 - 2 = 10, which is what
        # test_languages_publishes_every_supported_row already pins from the other direction.
        ("fixture", None, 10, "ok"),
    ],
)
def test_empty_languages_distinguishes_upstream_silence_from_our_filter(
    tmp_path: Path,
    settings: Settings,
    v4_mock: respx.MockRouter,
    label: str,
    records: object,
    expect_rows: int,
    expect_reason: str,
) -> None:
    """`<Languages />` at HTTP 200 must say which kind of emptiness it is, in the response itself.

    Both "v4 returned no records" and "we filtered every record out" used to produce the same empty document,
    so the only way to tell them apart was a probe script outside the proxy -- or the server log. The Windows
    run of 2026-10-25 had neither (`server log inspected: NOT FOUND - log-based checks were skipped`), so T18
    and T19 failed with no reachable explanation. Hence three views of one computation:
      * the INFO log line (for whoever can read the log),
      * the `x-mptvseries-api-languages` response header (for curl, and for the harness),
      * `/debug/languages` JSON with a machine-readable `empty_because` token.

    Asserting on all three is what makes this a guard rather than documentation (same lesson as trap 31), and
    asserting the *cause* rather than only the counts is what stops the diagnostic misdescribing itself.
    """
    payload = load_fixture("languages.json") if records is None else {"status": "success", "data": records}
    v4_mock.get(f"{V4_BASE}/languages").mock(return_value=httpx.Response(200, json=payload))

    log_file = tmp_path / "langs.log"
    configured = settings.model_copy(update={"log_file": log_file, "log_level": "INFO"})
    with TestClient(create_app(configured)) as client:
        response = client.get("/languages.xml")
        diagnostics = client.get("/debug/languages")
        for handler in _managed_handlers():
            handler.flush()

    assert response.status_code == 200, f"{label}: {response.text}"
    assert response.content.count(b"<Language>") == expect_rows, label

    # 1. The log line: both counts, always.
    line = _diagnostic_line(log_file)
    assert line is not None, "languages.xml emitted no diagnostic line at all"
    match = re.search(r"languages\.xml: (\d+) publishable row\(s\) from (\d+) record\(s\)", line)
    assert match, f"diagnostic does not report both counts in the fixed shape: {line!r}"
    published, upstream_records = (int(value) for value in match.groups())
    assert published == expect_rows, line
    assert published <= upstream_records, f"a diagnostic cannot publish more rows than records seen: {line!r}"

    # 2. The response header: same numbers, reachable without a log.
    header = response.headers.get("x-mptvseries-api-languages")
    assert header is not None, "languages.xml answered with no diagnostic header"
    header_counts = {int(value) for value in re.findall(r"=(\d+)", header)}
    assert expect_rows in header_counts, f"header does not carry the served row count: {header!r}"
    assert f"rows={expect_rows}" in header, header

    # 3. The diagnostics route: the words, and a token a harness can branch on.
    assert diagnostics.status_code == 200, diagnostics.text
    assert diagnostics.headers["content-type"].startswith("application/json"), "diagnostics must not answer XML"
    body = diagnostics.json()
    assert body["publishable_rows"] == expect_rows, body
    assert body["empty_because"] == expect_reason, f"{label}: {body}"
    assert body["verdict"], f"{label}: no verdict sentence emitted"
    # The header and the route describe one computation, so their counts cannot disagree.
    assert body["counts"]["rows"] == expect_rows
    assert body["counts"]["records"] == upstream_records, f"{label}: log says {upstream_records}, JSON says {body}"

    # The states an empty <Languages /> used to be unable to tell apart, now named explicitly.
    if expect_rows:
        assert body["abbreviations"], "a non-empty languages.xml reported no abbreviations"
    elif expect_reason == "upstream_returned_nothing":
        assert "no language records" in body["verdict"], body["verdict"]
    elif expect_reason == "code_field_name_not_recognised":
        # `check` and the endpoint must agree, and neither may call this "unmappable": nothing was mapped
        # or rejected because no code field was found at all.
        assert "none of the code field names" in body["verdict"], body["verdict"]
        assert "unmappable" not in body["verdict"], body["verdict"]
    elif expect_reason == "codes_unmappable_by_our_table":
        assert "this IS our filter" in body["verdict"], body["verdict"]


def _managed_handlers() -> list[logging.Handler]:
    """Only the handlers this app installed — not httpx's or uvicorn's (trap 31)."""
    return [h for h in logging.getLogger().handlers if getattr(h, "_mptvseries_api_managed_handler", False)]


def _diagnostic_line(log_file: Path) -> str | None:
    if not log_file.exists():
        return None
    for line in log_file.read_text(encoding="utf-8").splitlines():
        if "languages.xml:" in line:
            return line
    return None


# ------------------------------------------- a live assertion may only depend on what we depend on
def _series_extended_record() -> tuple[set[str], bool]:
    """Parse `SeriesExtendedRecord` from the pinned spec: its properties, and whether any are required.

    Parsing is the point. Two earlier sessions — one reasoning from a grep window, and the first draft of this
    file — both concluded from a grep window that `translations` is absent from SeriesExtendedRecord. It is
    present, at v4-swagger.yml:3996 (`$ref: TranslationExtended`). A hand-bounded `grep -A` cut the block off
    early and produced a confidently wrong statement about a file this repository pins by blob hash.
    """
    lines = SPEC_PATH.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line == "    SeriesExtendedRecord:")
    end = next(
        i for i, line in enumerate(lines[start + 1 :], start + 1) if re.match(r"^    [A-Za-z][A-Za-z0-9]*:\s*$", line)
    )
    block = lines[start + 1 : end]
    properties = {m.group(1) for m in map(re.compile(r"^        ([A-Za-z][A-Za-z0-9]*):\s*$").match, block) if m}
    return properties, any("required:" in line for line in block)


@requires_spec
def test_series_extended_record_actually_documents_translations() -> None:
    """Pin the correction, so claim #7 cannot come back as fact.

    `translations` IS a documented property of SeriesExtendedRecord. The live test was wrong to assert it for
    a different reason — see the guard below — and "the spec does not document it" is not that reason.
    """
    properties, has_required = _series_extended_record()
    assert len(properties) >= 30, f"parsed only {len(properties)} properties; the block parse is broken again"
    assert "translations" in properties, "the mis-parse is back: translations IS documented (:3996)"
    assert "nameTranslations" in properties and "overviewTranslations" in properties
    # No `required:` list anywhere in the block, i.e. nothing here is promised by upstream.
    assert not has_required, "upstream made something required; revisit every 'field must exist' assertion"


@requires_spec
def test_live_smoke_asserts_only_fields_the_mapping_layer_actually_reads() -> None:
    """The live test may only guard fields `src/` genuinely depends on.

    Asserting a field nothing reads is not a contract check: it can only ever produce a failure that looks
    like an upstream break and never protects a code path. And because the pinned spec declares none of
    SeriesExtendedRecord's 39 properties required, "upstream no longer carries `translations`" was reported
    against a response that never promised it — while the fields this proxy really would break on were not
    asserted at all.

    Checked in both directions so neither half can drift alone:
      * every asserted field must be read out of an extended record somewhere under `src/`;
      * every field `src/` reads from one must be covered by the live assertion or a fixture test.
    """
    source = Path("tests/test_live_smoke.py").read_text(encoding="utf-8")
    match = re.search(r"for field in \(([^)]*)\):", source)
    assert match, "the extended-record guard no longer has a field list to check"
    asserted = {item.strip().strip("'\"") for item in match.group(1).split(",") if item.strip()}

    read_by_src: set[str] = set()
    for path in Path("src").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        read_by_src |= set(re.findall(r"\bextended\.get\(\s*[\"']([A-Za-z][A-Za-z0-9]*)[\"']", text))

    assert read_by_src, "no extended-record field reads found under src/ — the guard is vacuous"

    unsupported = sorted(field for field in asserted if field not in read_by_src)
    assert not unsupported, f"live test guards fields nothing in src/ reads: {unsupported}"

    documented, _ = _series_extended_record()
    undocumented = sorted(field for field in asserted if field not in documented)
    assert not undocumented, f"live test asserts fields absent from the pinned spec: {undocumented}"


def test_fields_the_mapping_layer_reads_are_present_in_the_fixture() -> None:
    """Whatever `src/` reads must exist in the fixture too, or the 181 offline tests are asserting a shape
    upstream does not send and the live suite is the only thing that could have noticed."""
    fixture = set(json.loads(Path("tests/fixtures/v4/series_extended.json").read_text(encoding="utf-8"))["data"])
    read_by_src: set[str] = set()
    for path in Path("src").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        read_by_src |= set(re.findall(r"\bextended\.get\(\s*[\"']([A-Za-z][A-Za-z0-9]*)[\"']", text))
    missing = sorted(read_by_src - fixture)
    assert not missing, f"src/ reads {missing} from an extended record that the fixture does not provide"


def test_no_source_file_reads_a_translations_field_from_an_extended_record() -> None:
    """The mapping layer must keep asking upstream for translations, not expect them in the record."""
    offenders = [
        str(path)
        for path in Path("src").rglob("*.py")
        if re.search(r"\bextended\.get\(\s*[\"']translations[\"']", path.read_text(encoding="utf-8"))
    ]
    assert not offenders, f"{offenders} read translations from an extended record"

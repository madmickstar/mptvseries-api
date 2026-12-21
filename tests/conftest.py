"""Shared fixtures: a fully mocked TheTVDB v4 upstream.

Fixtures under tests/fixtures/v4/ are hand-written stand-ins for real v4 payloads (field names and
shapes taken from the pinned v4 OpenAPI spec, thetvdb/v4-api@05a6f47819c1 docs/swagger.yml; see
tools/upstream_spec.py for the permalink and tools/fetch_upstream_spec.py to fetch it). They are synthetic
on purpose: artwork type IDs in
particular are NOT stable upstream values, which is exactly why the proxy resolves artwork *type
names* through /artwork/types at runtime rather than baking in a numeric table.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from mptvseries_api.app import create_app
from mptvseries_api.cache import TTLCache
from mptvseries_api.config import Settings
from mptvseries_api.series import SeriesBuilder
from mptvseries_api.updates import UpdatesBuilder
from mptvseries_api.v4client import V4Client

V4_BASE = "https://api4.thetvdb.com/v4"
ARTWORK_ORIGIN = "https://artworks.thetvdb.com"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "v4"


def load_fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def fixture_response(name: str, status: int = 200) -> httpx.Response:
    """respx only accepts httpx.Response, so every fixture goes through here."""
    return httpx.Response(status, json=load_fixture(name))


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Deterministic settings with no artificial waits, so retry tests stay fast."""
    return Settings(
        tvdb_api_key="test-v4-key",
        tvdb_v4_base_url=V4_BASE,
        cache_dir=tmp_path / "cache",
        public_base_url="https://tvdb.test:8443",
        min_request_interval=0.0,
        retry_max_attempts=3,
        backoff_initial=0.01,
        backoff_max=0.05,
        request_timeout=5.0,
        # Logs go under this test's tmp_path, never the repo default `logs/`. Without this every
        # `create_app()` call in the suite would create runtime log files in the repository working
        # tree — a self-inflicted "unfinished work" signal in `git status` (traps 21/28).
        log_file=tmp_path / "logs" / "test.log",
        log_to_console=False,
    )


@pytest.fixture(autouse=True)
def _no_leaked_log_handlers() -> Iterator[None]:
    """Drop this test's log handlers when it finishes.

    `configure_logging` is idempotent per process, but a handler left attached after its owner's
    tmp_path is gone keeps receiving later tests' records and emits into a deleted directory —
    which surfaces as spurious `--- Logging error ---` noise blamed on the code under test.
    """
    yield
    import logging

    for handler in list(logging.getLogger().handlers):
        if getattr(handler, "_mptvseries_api_managed_handler", False):
            logging.getLogger().removeHandler(handler)
            handler.close()


@pytest.fixture
def token() -> str:
    """Unsigned JWT with a real `exp` claim ~30 days out, so expiry logic is exercised."""
    import base64
    import time

    def encode(part: dict[str, Any]) -> str:
        raw = base64.urlsafe_b64encode(json.dumps(part).encode()).decode()
        return raw.rstrip("=")

    payload = encode({"exp": int(time.time()) + 30 * 24 * 3600, "sub": "test"})
    return f"{encode({'alg': 'HS256', 'typ': 'JWT'})}.{payload}.sig"


@pytest.fixture
def v4_mock(respx_mock: respx.MockRouter, token: str) -> Iterator[respx.MockRouter]:
    """Baseline upstream covering every endpoint the MVP touches."""

    def ok(payload: Any, status: int = 200) -> httpx.Response:
        return httpx.Response(status, json=payload)

    respx.post(f"{V4_BASE}/login").mock(return_value=ok({"status": "success", "data": {"token": token}}))
    # /status is mocked as upstream ACTUALLY answers it, not as the envelope the rest of this client
    # assumes. Measured against api4.thetvdb.com: HTTP 200, content-type application/json; charset=UTF-8,
    # content-length **5**, body `"OK"` followed by a newline — a bare JSON string, not {status, data}.
    # Mocking it as an envelope is what let the whole suite agree with itself and disagree with upstream:
    # the fixture encoded the assumption, so no test could ever see it (trap 40). The bytes are
    # spelled out rather than built with json= so the content-length matches too.
    respx.get(f"{V4_BASE}/status").mock(
        return_value=httpx.Response(200, content=b'"OK"\n', headers={"content-type": "application/json; charset=UTF-8"})
    )
    respx.get(f"{V4_BASE}/languages").mock(return_value=fixture_response("languages.json"))
    respx.get(f"{V4_BASE}/artwork/types").mock(return_value=fixture_response("artwork_types.json"))

    extended = load_fixture("series_extended.json")
    respx.get(f"{V4_BASE}/series/7880/extended").mock(return_value=ok(extended))
    # /series/{id}/artworks answers a SeriesExtendedRecord per the OpenAPI ($ref at :2051).
    respx.get(f"{V4_BASE}/series/7880/artworks").mock(return_value=ok(extended))
    respx.get(f"{V4_BASE}/series/7880/translations/deu").mock(
        return_value=fixture_response("series_translation_deu.json")
    )
    respx.get(f"{V4_BASE}/series/7880/episodes/default/eng").mock(return_value=fixture_response("series_episodes.json"))
    respx.get(f"{V4_BASE}/series/7880/episodes/default/deu").mock(return_value=fixture_response("series_episodes.json"))

    respx.get(f"{V4_BASE}/search").mock(return_value=fixture_response("search.json"))

    # v4 `characters[]` carry a peopleId but no actor name, so SeriesBuilder.warm_people() has to
    # fetch /people/{id} to fill <Actor><Name>. The fixture series deliberately includes one
    # character with personName and one without (the real upstream shape), so this endpoint is on
    # the hot path for every series bundle — leaving it unmocked makes respx abort the whole build.
    respx.get(f"{V4_BASE}/people/22163").mock(return_value=fixture_response("people_22163.json"))
    respx.get(f"{V4_BASE}/people/42283").mock(return_value=fixture_response("people_42283.json"))
    # Anything else must fail as a 404 rather than escaping the mock, so an unexpected fan-out
    # shows up as a caught V4NotFound instead of an AllMockedAssertionError.
    respx.get(re.compile(rf"^{V4_BASE}/people/\d+")).mock(
        return_value=httpx.Response(404, json={"status": "error", "message": "People not found"})
    )
    respx.route(method="GET", url__startswith=f"{V4_BASE}/updates").mock(side_effect=_updates_router)
    respx.route(method="GET", url__startswith=f"{ARTWORK_ORIGIN}/banners/").mock(
        return_value=httpx.Response(200, content=b"\xff\xd8\xff\xe0fakejpeg", headers={"content-type": "image/jpeg"})
    )

    # Yield the router this fixture is built on, not the `respx` module. `yield respx` type-checked as
    # `respx.MockRouter` only because nobody looked: consumers got the global mock, so a test that "mocked
    # an endpoint for itself" was actually mutating shared state for whatever ran next, and `.calls` read
    # the global call log rather than this fixture's. respx installs its transport on import, which is also
    # why `yield respx` appeared to work at all.
    yield respx_mock


def _updates_router(request: httpx.Request) -> httpx.Response:
    params = dict(request.url.params)
    entity = params.get("type")
    page = int(params.get("page", 0))
    if entity == "series":
        return fixture_response("updates_series.json")
    if entity == "episodes":
        name = "updates_episodes_p0.json" if page == 0 else "updates_episodes_p1.json"
        return fixture_response(name)
    if entity == "artwork":
        return fixture_response("updates_artwork.json")
    return httpx.Response(400, json={"status": "error", "message": f"unexpected type {entity!r}"})


@pytest.fixture
async def v4_client(settings: Settings) -> Iterator[V4Client]:
    client = V4Client(settings, TTLCache(max_entries=256))
    try:
        yield client
    finally:
        await client.aclose()


@pytest.fixture
async def series_builder(v4_client: V4Client, settings: Settings) -> SeriesBuilder:
    return SeriesBuilder(v4_client, settings)


@pytest.fixture
async def updates_builder(v4_client: V4Client, settings: Settings) -> UpdatesBuilder:
    return UpdatesBuilder(v4_client, settings)


def asgi_request(app_factory: Any, path: str, *, settings: Settings) -> dict[str, Any]:
    """Drive the ASGI app with a literal path, bypassing httpx URL parsing.

    TestClient cannot express `//api/...` at all: httpx treats a leading `//` as protocol-relative
    and rewrites it to host="api". MP-TVSeries uses .NET HttpWebRequest, which sends the doubled
    slash verbatim (DBOnlineMirrors.cs:172-176 + AppendAPI), so the faithful test drives the ASGI
    app directly with the raw scope path.
    """
    import asyncio

    app = app_factory(settings)
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "https",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", b"tvdb.test:8443")],
        "client": ("10.0.0.1", 51234),
        "server": ("tvdb.test", 8443),
    }

    # `receive` must terminate. StreamingResponse races a `listen_for_disconnect` task against the
    # body task (starlette/responses.py:245), and that task loops until it sees `http.disconnect`.
    # Returning `http.request` forever spins at 100% CPU — which only streaming routes (the artwork
    # proxy) hit, since plain Response objects never call receive().
    messages = [{"type": "http.request", "body": b"", "more_body": False}, {"type": "http.disconnect"}]

    async def receive() -> dict[str, Any]:
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    captured: dict[str, Any] = {"status": None, "headers": {}, "body": b""}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            captured["status"] = message["status"]
            captured["headers"] = {key.decode(): value.decode() for key, value in message.get("headers", [])}
        elif message["type"] == "http.response.body":
            captured["body"] += message.get("body", b"")

    async def drive() -> None:
        # Uvicorn/TestClient run the lifespan automatically; a raw ASGI call does not, and the
        # routes need app.state.proxy (the client, caches and builders) to exist.
        async with app.router.lifespan_context(app):
            await app(scope, receive, send)

    asyncio.run(drive())
    return captured


@pytest.fixture
def app_client(settings: Settings, v4_mock: respx.MockRouter) -> Iterator[TestClient]:
    """TestClient runs the ASGI lifespan, so app.state.proxy exists exactly as under uvicorn.

    Depends on v4_mock explicitly: the lifespan creates the upstream httpx.AsyncClient, and respx can
    only intercept transports created after it is installed. Without the dependency pytest may build
    the client first and the calls escape the mock.
    """
    app = create_app(settings)
    with TestClient(app, base_url="https://tvdb.test:8443") as client:
        yield client

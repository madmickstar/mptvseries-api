"""URL anatomy tests.

MP-TVSeries never asks for a clean path. ZipInterface/Banners are built as `mirrorpath + "/"` and
then AppendAPI adds another slash (DBOnlineMirrors.cs:172-176, 222-225), so the proxy really does receive
`//api/{key}/series/7880/all/en.zip`. If routing cannot absorb that, every zip endpoint 404s and the
plugin logs one unhelpful line.

This module also owns the apikey *masking* assertions: the same middleware that eats the doubled slash is
what removes the legacy key segment, and it is the only place that ever prints a path containing it.
"""

from __future__ import annotations

import json

import pytest
import respx

from mptvseries_api.app import _MASKED_KEY_MARK, _mask_key_segment, _normalise_path


# Triples, not pairs: `_normalise_path` returns `(path, key_segment)`, and the second element is what
# makes the apikey maskable. A test that only checked the path would let `_split_key` stop reporting the
# segment it removed while every routing assertion stayed green — which is precisely how the masking defect
# hid (the rewrite worked; only the log line was wrong).
@pytest.mark.parametrize(
    ("incoming", "expected", "removed_key"),
    [
        # Interface: {mirrorpath}/api/{key}/  + Format.Xml appends ".xml" (OnlineAPI.cs:437-438)
        ("/api/LEGACYKEY/mirrors.xml", "/mirrors.xml", "LEGACYKEY"),
        ("/api/LEGACYKEY/languages.xml", "/languages.xml", "LEGACYKEY"),
        # InterfaceWithoutKey: no apikey segment at all (OnlineAPI.cs:130,136,142, Format.NoExtension)
        ("/api/GetSeries.php", "/GetSeries.php", None),
        ("/api/GetRatingsForUser.php", "/GetRatingsForUser.php", None),
        ("/api/LEGACYKEY/User_Rating.php", "/User_Rating.php", "LEGACYKEY"),
        ("/api/LEGACYKEY/User_Favorites.php", "/User_Favorites.php", "LEGACYKEY"),
        # ZipInterface: {mirrorpath}//api/{key}/  (note the doubled slash)
        ("//api/LEGACYKEY/series/7880/all/en.zip", "/series/7880/all/en.zip", "LEGACYKEY"),
        ("//api/LEGACYKEY/updates/updates_day.zip", "/updates/updates_day.zip", "LEGACYKEY"),
        ("/api/LEGACYKEY//series/7880/all/de.zip", "/series/7880/all/de.zip", "LEGACYKEY"),
        # Banner base is {mirrorpath}//banners/ (DBOnlineMirrors.cs:176)
        # Banner URLs carry no `/api` prefix at all, so there is never a key segment to report.
        ("//banners/episodes/7880-25/images/abc.jpg", "/banners/episodes/7880-25/images/abc.jpg", None),
        ("/banners/v4/series/7880/posters/623d.jpg", "/banners/v4/series/7880/posters/623d.jpg", None),
        # .xml fallback the plugin retries with (GetUpdates.cs:50)
        ("/api/LEGACYKEY/updates/updates_week.xml", "/updates/updates_week.xml", "LEGACYKEY"),
        # A genuine endpoint must never be eaten as if it were a key.
        ("/api/mirrors.xml", "/mirrors.xml", None),
        ("/api/series/7880/all/en.zip", "/series/7880/all/en.zip", None),
        # A *key* that is literally named "languages". Resolved structurally rather than by name:
        # if the segment following a known endpoint is itself an endpoint, the first segment cannot
        # be the endpoint (nothing sane would follow it), so it must be the key. This is safe because
        # languages.xml is always requested through Interface, which already embeds the key
        # (OnlineAPI.cs:114 -> Generic(sUrl, Format.Xml) -> appendAPIKey=true).
        ("/api/languages/mirrors.xml", "/mirrors.xml", "languages"),
        ("/api/languages/languages.xml", "/languages.xml", "languages"),
        ("/api/languages/GetSeries.php", "/GetSeries.php", "languages"),
        ("/api/KEY/updates/updates_day.zip", "/updates/updates_day.zip", "KEY"),
        # `7880` is not an endpoint, so `series` cannot be a key — the path must survive intact.
        ("/api/series/7880/all/de.zip", "/series/7880/all/de.zip", None),
        # Already-clean paths (curl smoke tests, health probes) pass through untouched.
        ("/mirrors.xml", "/mirrors.xml", None),
        ("/healthz", "/healthz", None),
        ("/debug/routes", "/debug/routes", None),
        # Degenerate inputs must not produce empty or malformed paths.
        # A bare key with nothing behind it still counts as removed: it is the segment that has to be
        # masked on the way to `/`, so a probe like `GET /api/whatever-key-123` cannot leak either.
        ("/api", "/", None),
        ("/api/", "/", None),
        ("/api/KEY", "/", "KEY"),
        ("", "/", None),
    ],
)
def test_normalise_path(incoming: str, expected: str, removed_key: str | None) -> None:
    assert _normalise_path(incoming) == (expected, removed_key)


def test_double_slash_end_to_end(settings, v4_mock) -> None:
    """The literal URL the plugin sends has to work, not a tidied version of it.

    Driven through the ASGI scope because httpx (and therefore TestClient) rewrites `//api/...` into
    host="api" — it cannot express the doubled slash that .NET sends verbatim.
    """
    from conftest import asgi_request
    from mptvseries_api.app import create_app

    result = asgi_request(create_app, "//api/LEGACYPLUGINKEY/series/7880/all/en.zip", settings=settings)

    assert result["status"] == 200, result["body"][:400]
    assert result["headers"]["content-type"].startswith("application/zip")


def test_banner_double_slash_end_to_end(settings, v4_mock) -> None:
    """`//banners/...` is how DBOnlineMirrors.cs:176 builds the artwork base."""
    from conftest import asgi_request
    from mptvseries_api.app import create_app

    result = asgi_request(create_app, "//banners/v4/series/7880/posters/623d5e3f1c9a2.jpg", settings=settings)

    assert result["status"] == 200
    assert result["headers"]["content-type"] == "image/jpeg"
    # Streamed through from the artwork origin rather than redirected to it.
    assert result["body"]


def test_plugin_key_is_never_forwarded(app_client, v4_mock) -> None:
    """A locked-in choice: the proxy owns its v4 credentials; the plugin's key is accepted and ignored.

    Uses languages.xml rather than mirrors.xml because mirrors.xml is synthesised locally and would
    never prove that an upstream call happened.
    """
    response = app_client.get("/api/a-key-that-looks-secret/languages.xml")
    assert response.status_code == 200, response.text

    login_calls = [call for call in v4_mock.calls if call.request.url.path.endswith("/login")]
    assert login_calls, "proxy should have logged into v4"

    body = json.loads(login_calls[0].request.content)
    assert body["apikey"] == "test-v4-key"
    assert "a-key-that-looks-secret" not in json.dumps(body)


# ---------------------------------------------------------- apikey masking in what gets logged
#
# README/`app.py`'s module docstring and CURL_TESTING.md §4 all claim the plugin's legacy key is logged
# masked. Measured against a real uvicorn 0.52.4 + mock v4, that was false twice over: our own DEBUG line
# printed the raw incoming path, and uvicorn's access line printed it too — because `CollapseSlashes` copied
# the scope, so uvicorn kept logging the object it built (h11_impl.py:205-220 → :482-487). These tests pin
# both halves of the fix.

PLUGIN_KEY = "whatever-key-123"


def test_mask_key_segment_masks_the_named_segment_only() -> None:
    """`_mask_key_segment` replaces one whole slash-delimited segment, not a substring.

    A key is operator-supplied text (`_KEY_SEGMENT_RE` allows `.` and `-`), so a bare substring replacement
    could mask part of some *other* segment that happens to contain it while leaving the real key visible —
    a leak that reads as a pass because "something was masked".
    """
    assert _mask_key_segment(f"/api/{PLUGIN_KEY}/mirrors.xml", PLUGIN_KEY) == f"/api/{_MASKED_KEY_MARK}/mirrors.xml"
    # The doubled-slash form the plugin actually sends for zip/banner URLs.
    assert _mask_key_segment(f"//api/{PLUGIN_KEY}/series/7880/all/en.zip", PLUGIN_KEY) == (
        f"//api/{_MASKED_KEY_MARK}/series/7880/all/en.zip"
    )
    # Key at the very end of the path: the lookahead has to accept end-of-string, not only a slash.
    assert _mask_key_segment(f"/api/{PLUGIN_KEY}", PLUGIN_KEY) == f"/api/{_MASKED_KEY_MARK}"
    # A key that is a substring of another segment must not be masked in that other segment.
    assert _mask_key_segment("/api/key/series/key-99/all/en.zip", "key") == (
        f"/api/{_MASKED_KEY_MARK}/series/key-99/all/en.zip"
    )
    # Regex metacharacters in a key are matched literally, not compiled.
    assert _mask_key_segment("/api/a.b+c/mirrors.xml", "a.b+c") == f"/api/{_MASKED_KEY_MARK}/mirrors.xml"
    # Nothing removed → nothing to mask.
    assert _mask_key_segment("/mirrors.xml", None) == "/mirrors.xml"


def test_normalisation_log_line_never_names_the_plugin_key(
    caplog: pytest.LogCaptureFixture, settings, v4_mock: respx.MockRouter
) -> None:
    """The DEBUG line that reports a rewrite must name the MASKED incoming path.

    Logging `original` verbatim is what leaked the key into our own log file. The rewrite is only safe to
    log once the removed segment has been replaced by the marker, and the rewritten path alone is not
    interesting: it cannot show `//api/...` or the key segment at all.

    `v4_mock` is a hard dependency, not decoration (trap 47's family): this test was first written without
    it and reached api4.thetvdb.com for real, answering 401 `InvalidAPIKey`. The masking assertion still
    "passed" on the log line while the request had left the machine — which is how a hermetic suite stops
    being one. A route that touches upstream needs the mock installed before the app builds its client.
    """
    import logging

    from conftest import asgi_request
    from mptvseries_api.app import create_app

    with caplog.at_level(logging.DEBUG, logger="mptvseries_api.app"):
        result = asgi_request(create_app, f"//api/{PLUGIN_KEY}/series/7880/all/en.zip", settings=settings)

    assert result["status"] == 200, result["body"][:400]
    normalisation = [r.getMessage() for r in caplog.records if "path normalised" in r.getMessage()]
    assert normalisation, f"expected a rewrite to be reported; records: {[r.getMessage() for r in caplog.records]}"
    line = normalisation[0]
    assert PLUGIN_KEY not in line, f"the raw plugin key reached the log: {line!r}"
    assert _MASKED_KEY_MARK in line, f"expected the marker to name what was removed: {line!r}"


def test_rewrite_is_visible_in_the_scope_object_uvicorn_logs() -> None:
    """The middleware must rewrite the scope it was handed, not a copy of it.

    This is the half of the leak that no response-side assertion can see. uvicorn builds its own scope dict
    (uvicorn/protocols/http/h11_impl.py:205-220), passes THAT object down the ASGI chain, and logs
    `get_path_with_query_string(self.scope)` (:482-487) — i.e. it prints whatever the object it created
    says, not what the app routed on. `CollapseSlashes` used to do `scope = dict(scope)` before mutating,
    so routing saw the new path while the access line kept printing the raw one, plugin key included.

    Driven here exactly as uvicorn drives it: one dict in, asserted on that same object afterwards.
    """
    import asyncio

    from mptvseries_api.app import CollapseSlashes

    seen: dict[str, object] = {}

    async def inner(scope: dict[str, object], receive: object, send: object) -> None:
        seen["path"] = scope["path"]

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "https",
        "path": f"//api/{PLUGIN_KEY}/series/7880/all/en.zip",
        "raw_path": f"//api/{PLUGIN_KEY}/series/7880/all/en.zip".encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", b"tvdb.test:8443")],
        "client": ("10.0.0.1", 51234),
        "server": ("tvdb.test", 8443),
    }

    async def receive() -> dict[str, object]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, object]) -> None:
        return None

    asyncio.run(CollapseSlashes(inner)(scope, receive, send))

    # What the router routed on.
    assert seen["path"] == "/series/7880/all/en.zip"
    # And what uvicorn's access line would print from the object it still holds: the SAME dict, rewritten.
    assert scope["path"] == "/series/7880/all/en.zip", (
        "the middleware rewrote a copy; uvicorn keeps logging the object it built, which still says "
        f"{scope['path']!r} — that is how the plugin's apikey appeared verbatim in every access line"
    )
    assert PLUGIN_KEY not in scope["path"]
    # raw_path stays consistent with path rather than keeping the wire form.
    assert scope["raw_path"] == b"/series/7880/all/en.zip"

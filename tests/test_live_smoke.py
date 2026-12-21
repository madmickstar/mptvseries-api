"""Opt-in smoke test against the real TheTVDB v4 API.

Declared in pyproject.toml as `live` and deselected by CI (`pytest -m "not live"`), because it needs
network access and a genuine key:

    TVDB_API_KEY=*** pytest -m live

It asserts nothing about *content* — upstream data changes. It checks the request shapes we build:
that /login works, that our ISO-639-3 abbreviations are accepted by `/series/{id}/translations/{lang}`,
and that a real payload survives the MP-TVSeries contract model. That is what a fixture cannot prove.
"""

from __future__ import annotations

import os

import pytest

from mptvseries_api.cache import TTLCache
from mptvseries_api.config import Settings
from mptvseries_api.langs import iso3_code
from mptvseries_api.v4client import V4Client, V4Error

pytestmark = [pytest.mark.live]

SERIES_ID = 7880  # Breaking Bad — stable for over a decade.

# Codes MP-TVSeries asks for (languages.xml <abbreviation>) that must survive the round trip to v4.
TRANSLATION_LANGS = ("en", "de", "fr")


def _settings() -> Settings:
    key = os.environ.get("TVDB_API_KEY") or os.environ.get("TVDB_API_KEY")
    if not key:
        pytest.skip("live tests need TVDB_API_KEY (or TVDB_API_KEY) in the environment")
    return Settings(tvdb_api_key=key, min_request_interval=0.2)


async def test_live_login_proves_the_key() -> None:
    """POST /login — the only v4 call that can prove the key works.

    This used to be `assert (await client.health())["upstream"] == "success"`, and it failed against a
    healthy upstream: real `/status` answers HTTP 200 with body `"OK"` (content-length 5), a bare JSON
    string, not `{status, data}`. Two separate mistakes in one assertion — an envelope assumption about an
    endpoint that is not in the pinned spec, and reading credential proof out of an endpoint that answers
    200 `"OK"` behind a garbage bearer token. Credentials are proven through `/login`, which is documented
    (v4-swagger.yml:17-50) and rejects a bad key with upstream's own reason.
    """
    client = V4Client(_settings(), TTLCache(max_entries=8))
    try:
        auth = await client.verify_credentials()
        assert auth["upstream"] == "authenticated"
        assert auth["token_chars"] > 0
    finally:
        await client.aclose()


async def test_live_status_probe_survives_upstreams_real_shape() -> None:
    """`/status` must be probed, not assumed.

    Guards the defect directly: `probe_status()` has to return a dict describing whatever upstream
    actually sent instead of raising. Asserting a specific value here would assert an undocumented shape,
    so it asserts the two things that are true whichever way `/status` answers — it does not raise, and it
    reports what it saw.
    """
    client = V4Client(_settings(), TTLCache(max_entries=8))
    try:
        status = await client.probe_status()
        assert isinstance(status, dict), "/status probe must report, not raise"
        assert status.get("upstream") in ("success", "answered", "unavailable"), status
    finally:
        await client.aclose()


async def test_live_translation_segments_resolve() -> None:
    """A 2-letter plugin code must map to a v4 segment that answers 200.

    Regression guard for traps 6/7: `de` has to reach /translations/deu, not /translations/ger
    (404), and a language whose v4 shortCode is missing from our table must fail loudly here rather
    than degrade to untranslated English at runtime.
    """
    client = V4Client(_settings(), TTLCache(max_entries=8))
    try:
        for legacy in TRANSLATION_LANGS:
            iso3 = iso3_code(legacy)
            assert iso3, f"{legacy} has no ISO-639-3 mapping"
            payload = await client.get_json(f"/series/{SERIES_ID}/translations/{iso3}")
            data = payload.get("data") or []
            assert data, f"/translations/{iso3} returned no translations for {legacy}"
    finally:
        await client.aclose()


async def test_live_extended_record_has_fields_we_emit() -> None:
    """Field names the mapping layer depends on must still exist in a real SeriesExtendedRecord."""
    client = V4Client(_settings(), TTLCache(max_entries=8))
    try:
        payload = await client.get_json(f"/series/{SERIES_ID}/extended")
        series = payload.get("data") or {}
        # Only fields `SeriesBuilder` actually reads out of the extended record. Deliberately not
        # `translations`: it *is* documented (v4-swagger.yml:3996, `$ref: TranslationExtended`) — but the
        # pinned spec declares no `required:` list anywhere in SeriesExtendedRecord, so none of its 39
        # properties is promised, and nothing under `src/` ever reads `extended["translations"]`. Our names
        # and overviews come from `/series/{id}/translations/{lang}` (series.py:102). Asserting an optional,
        # unused field reports "v4 no longer carries it" against a response that never promised it — which is
        # exactly how this test failed while telling the truth about nothing. See tests/test_upstream_shapes.py.
        for field in ("id", "name", "slug", "status", "genres", "firstAired", "lastUpdated", "remoteIds"):
            assert field in series, f"v4 SeriesExtendedRecord no longer carries {field!r}"
    except V4Error as exc:  # pragma: no cover - upstream outage, not a contract break
        pytest.skip(f"live upstream unavailable: {exc}")
    finally:
        await client.aclose()

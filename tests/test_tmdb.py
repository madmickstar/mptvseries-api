import httpx
import pytest
from fastapi.testclient import TestClient

from mptvseries_api import tmdb
from mptvseries_api.app import create_app
from mptvseries_api.cache import TTLCache
from mptvseries_api.config import Settings
from mptvseries_api.fanart import FanartClient

EPISODE = {"id": 5, "season_number": 1, "episode_number": 1, "name": "Pilot", "still_path": "/s.jpg"}


def handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path.endswith("/find/121361"):
        return httpx.Response(200, json={"tv_results": [{"id": 1399}]})
    if "/find/" in path:
        return httpx.Response(200, json={"tv_results": []})
    if path.endswith("/images"):
        return httpx.Response(200, json={"posters": [{"file_path": "/p.jpg", "width": 500, "height": 750}]})
    if path.endswith("/search/tv"):
        return httpx.Response(200, json={"results": [{"id": 77, "name": "No Link"}]})
    if path.endswith("/external_ids"):
        return httpx.Response(200, json={"tvdb_id": None})
    return httpx.Response(
        200,
        json={
            "name": "Show",
            "status": "Returning Series",
            "poster_path": "/p.jpg",
            "seasons": [{"id": 9, "season_number": 1, "poster_path": "/sp.jpg"}],
            "season/1": {"episodes": [EPISODE]},
        },
    )


@pytest.fixture
def client(tmp_path):
    settings = Settings(metadata_provider="tmdb", tmdb_token="x", cache_dir=tmp_path, log_file=None, _env_file=None)
    with TestClient(create_app(settings)) as test_client:
        upstream = test_client.app.state.proxy.series.tmdb
        upstream.http = httpx.AsyncClient(
            base_url="https://api.themoviedb.org/3", transport=httpx.MockTransport(handler)
        )
        yield test_client


def test_bundle_keeps_tvdb_series_id(client):
    builder = client.app.state.proxy.series
    bundle = client.portal.call(builder.build_bundle, 121361, "en")
    assert b"<id>121361</id>" in bundle.series_xml
    assert b"<Status>Continuing</Status>" in bundle.series_xml
    assert b"<poster>tmdb/poster/w500/p.jpg</poster>" in bundle.series_xml
    assert str(tmdb.SYNTHETIC_OFFSET + 5).encode() in bundle.series_xml
    assert b"<Season>1</Season>" in bundle.banners_xml
    assert builder.tmdb.ids == {121361: 1399}


def test_unknown_series_is_404(client):
    assert client.get("/api/k/series/1/all/en.zip").status_code == 404


def test_search_uses_synthetic_id_without_tvdb_link(client):
    body = client.get("/api/GetSeries.php?seriesname=x").text
    assert f"<seriesid>{tmdb.SYNTHETIC_OFFSET + 77}</seriesid>" in body


def test_languages_and_credits(client):
    assert "<abbreviation>en</abbreviation>" in client.get("/api/k/languages.xml").text
    assert tmdb.NOTICE in client.get("/about").text


def test_bad_image_path_is_rejected(client):
    assert client.get("/banners/tmdb/poster/w500/..%2Fx.jpg").status_code == 404


BANNER = {"id": "4242", "url": "https://assets.fanart.tv/fanart/tv/1/tvbanner/a.jpg", "lang": "en", "likes": "3"}


def _with_fanart(client, response):
    builder = client.app.state.proxy.series
    builder.fanart = FanartClient(builder.settings, TTLCache())
    builder.fanart.http = httpx.AsyncClient(
        base_url="https://webservice.fanart.tv/v3.2", transport=httpx.MockTransport(lambda _: response)
    )
    return client.portal.call(builder.build_bundle, 121361, "en")


def test_fanart_banner_is_added(client):
    bundle = _with_fanart(client, httpx.Response(200, json={"tvbanner": [BANNER]}))
    path = b"fanart/series/fanart/tv/1/tvbanner/a.jpg"
    assert b"<banner>" + path in bundle.series_xml
    assert b"<BannerPath>" + path in bundle.banners_xml
    assert b"<BannerType2>graphical</BannerType2>" in bundle.banners_xml


def test_fanart_failure_keeps_the_bundle(client):
    bundle = _with_fanart(client, httpx.Response(500))
    assert b"<poster>" in bundle.series_xml
    assert b"<banner>" not in bundle.series_xml

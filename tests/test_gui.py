"""The settings GUI: access control, secret handling and .env writing."""

from pathlib import Path

import pytest
import respx
from fastapi.testclient import TestClient

from mptvseries_api.app import create_app, reload_settings
from mptvseries_api.config import Settings


def client(tmp_path: Path, password: str | None) -> TestClient:
    settings = Settings(tvdb_api_key="k", gui_password=password, cache_dir=tmp_path, log_file="")
    return TestClient(create_app(settings))


def test_remote_client_needs_password(tmp_path: Path) -> None:
    assert client(tmp_path, None).get("/gui/config").status_code == 403
    assert client(tmp_path, "pw").get("/gui/config").status_code == 401
    assert client(tmp_path, "pw").get("/", auth=("any", "pw")).status_code == 200


def test_gui_is_the_default_page(tmp_path: Path) -> None:
    with client(tmp_path, "pw") as api:  # /about needs the app started
        assert "Save changes" in api.get("/", auth=("u", "pw")).text
        moved = api.get("/gui", auth=("u", "pw"), follow_redirects=False)
        assert moved.headers["location"] == "/"
        assert api.get("/about").status_code == 200  # the credits page stays public


def test_page_assets_are_served(tmp_path: Path) -> None:
    api = client(tmp_path, "pw")
    for asset in ("favicon.svg", "banner.svg"):
        response = api.get(f"/gui/{asset}", auth=("u", "pw"))
        assert response.headers["content-type"] == "image/svg+xml"


def test_save_keeps_comments_and_hides_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    for name in ("TVDB_API_KEY", "PORT", "LOG_FILE"):
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / ".env"
    env.write_text("# keep me\nTVDB_API_KEY=secret-value\n# PORT=8443\n")
    api = client(tmp_path, "pw")
    auth = ("u", "pw")
    assert "secret-value" not in api.get("/gui/config", auth=auth).text
    assert api.post("/gui/config", json={"port": "9000"}, auth=auth).status_code == 403
    headers = {"X-GUI": "1"}
    bad = api.post("/gui/config", json={"port": "nope"}, auth=auth, headers=headers)
    assert bad.status_code == 422
    good = api.post("/gui/config", json={"port": "9000", "tvdb_api_key": ""}, auth=auth, headers=headers)
    assert good.status_code == 200
    assert env.read_text() == "# keep me\nTVDB_API_KEY=secret-value\nPORT=9000\n"


@pytest.fixture
def env_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    for name in ("METADATA_PROVIDER", "TVDB_API_KEY", "TMDB_TOKEN", "FANART_API_KEY", "GUI_PASSWORD", "PORT"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / ".env").write_text("TVDB_API_KEY=k\nTMDB_TOKEN=t\nGUI_PASSWORD=pw\nLOG_FILE=\n")
    return tmp_path


AUTH = ("u", "pw")
HEADERS = {"X-GUI": "1"}


def test_saving_switches_provider_without_a_restart(env_dir: Path) -> None:
    app = create_app(Settings())
    with TestClient(app) as api:
        old = app.state.proxy
        saved = api.post("/gui/config", json={"metadata_provider": "tmdb"}, auth=AUTH, headers=HEADERS)
        assert saved.json()["message"] == "Saved and applied."
        assert app.state.proxy.tmdb is not None
        assert old.retired and old.client._client.is_closed
        assert api.get("/healthz").json()["provider"] == "tmdb"


def test_reload_reads_a_hand_edit_and_keeps_old_settings_if_invalid(env_dir: Path) -> None:
    env = env_dir / ".env"
    app = create_app(Settings())
    with TestClient(app) as api:
        env.write_text(env.read_text() + "PORT=9000\n")
        done = api.post("/gui/reload", auth=AUTH, headers=HEADERS)
        assert "apply PORT" in done.json()["message"]
        before = app.state.proxy
        env.write_text(env.read_text() + "METADATA_PROVIDER=tmdb\nTMDB_TOKEN=\n")
        assert api.post("/gui/reload", auth=AUTH, headers=HEADERS).status_code == 422
        assert app.state.proxy is before
        assert api.post("/gui/reload", auth=AUTH).status_code == 403


def test_bad_log_level_is_not_saved(env_dir: Path) -> None:
    api = TestClient(create_app(Settings()))
    bad = api.post("/gui/config", json={"log_level": "LOUD"}, auth=AUTH, headers=HEADERS)
    assert bad.status_code == 422
    assert "LOUD" not in (env_dir / ".env").read_text()


async def test_replaced_state_stays_open_until_its_request_ends(env_dir: Path) -> None:
    app = create_app(Settings())
    async with app.router.lifespan_context(app):
        old = app.state.proxy
        old.active = 1
        await reload_settings(app)
        assert old.retired and not old.client._client.is_closed


@respx.mock
def test_status_reports_each_tmdb_service(env_dir: Path) -> None:
    respx.get("https://api.themoviedb.org/3/authentication").respond(401)
    respx.get("https://webservice.fanart.tv/v3.2/tv/121361").respond(200, json={})
    api = TestClient(create_app(Settings(metadata_provider="tmdb", fanart_api_key="f")))
    providers = api.get("/gui/status", auth=AUTH).json()["providers"]
    assert [(p["name"], p["state"]) for p in providers] == [("TMDb", "failed"), ("fanart.tv", "ok")]


@respx.mock
def test_status_reports_a_rejected_tvdb_key(env_dir: Path) -> None:
    respx.post("https://api4.thetvdb.com/v4/login").respond(401, json={"message": "InvalidAPIKey"})
    api = TestClient(create_app(Settings(backoff_initial=0)))
    provider = api.get("/gui/status", auth=AUTH).json()["providers"][0]
    assert provider["state"] == "failed"
    assert "InvalidAPIKey" in provider["detail"]


def test_provider_logos_ship_with_the_package(tmp_path: Path) -> None:
    api = client(tmp_path, "pw")
    for name in ("tvdb", "tmdb", "fanart"):
        assert api.get(f"/gui/logo/{name}", auth=("u", "pw")).headers["content-type"] == "image/svg+xml"


def test_logging_settings_are_drop_downs(env_dir: Path) -> None:
    env = env_dir / ".env"
    env.write_text(env.read_text() + "LOG_LEVEL=debug\nLOG_MAX_BYTES=20000000\n")
    pages = TestClient(create_app(Settings())).get("/gui/config", auth=AUTH).json()["pages"]
    fields = {f["name"]: f for f in pages["General"]["Logging"]}
    assert fields["log_level"]["value"] == "DEBUG"
    assert fields["log_level"]["options"] == ["CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"]
    sizes = fields["log_max_bytes"]
    assert dict(zip(sizes["options"], sizes["labels"], strict=True))["5242880"] == "5 MB"
    assert sizes["labels"][-1] == "20,000,000 bytes"
    assert list(pages) == ["Home", "Server", "Providers", "General"]

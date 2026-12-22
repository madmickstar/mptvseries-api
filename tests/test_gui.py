"""The settings GUI: access control, secret handling and .env writing."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mptvseries_api.app import create_app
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

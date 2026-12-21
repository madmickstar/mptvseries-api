"""`serve` picks up ./certs when no certificate is configured."""

from pathlib import Path

import pytest
import uvicorn

from mptvseries_api import cli
from mptvseries_api.config import get_settings


@pytest.mark.parametrize(
    ("files", "expected"),
    [(("cert.pem", "key.pem"), True), (("cert.pem",), False), ((), False)],
)
def test_default_certs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: tuple[str, ...], expected: bool) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TVDB_API_KEY", "k")
    monkeypatch.setenv("LOG_FILE", "")
    monkeypatch.delenv("SSL_CERTFILE", raising=False)
    monkeypatch.delenv("SSL_KEYFILE", raising=False)
    (tmp_path / "certs").mkdir()
    for name in files:
        (tmp_path / "certs" / name).write_text("x")
    seen: dict[str, object] = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: seen.update(kwargs))
    get_settings.cache_clear()
    try:
        assert cli.main(["serve"]) == 0
    finally:
        get_settings.cache_clear()
    assert bool(seen["ssl_certfile"]) is expected
    assert bool(seen["ssl_keyfile"]) is expected

"""``GET /metrics`` (T-33): off by default, optional bearer token, no cookies, no caching."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bomagent_api.app import Settings, create_app
from bomagent_common import metrics

TOKEN = "scrape-token-for-tests"


def _client(**kw) -> TestClient:
    return TestClient(create_app(Settings(environment="test", auth_mode="local", **kw)))


def test_metrics_disabled_404():
    with _client() as client:
        assert client.get("/metrics").status_code == 404
        assert (
            client.get("/metrics", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 404
        )


def test_metrics_enabled_without_a_token_serves_prometheus_text():
    metrics.record_run("completed", "A", duration_s=1.0)
    with _client(metrics_enabled=True) as client:
        resp = client.get("/metrics")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain; version=0.0.4")
    assert "# TYPE bomagent_runs_total counter" in resp.text
    assert "set-cookie" not in resp.headers
    assert "no-store" in resp.headers["cache-control"]


def test_metrics_token_required():
    with _client(metrics_enabled=True, metrics_token=TOKEN) as client:
        missing = client.get("/metrics")
        wrong = client.get("/metrics", headers={"Authorization": "Bearer nope"})
        basic = client.get("/metrics", headers={"Authorization": f"Basic {TOKEN}"})
        ok = client.get("/metrics", headers={"Authorization": f"Bearer {TOKEN}"})
    for denied in (missing, wrong, basic):
        assert denied.status_code == 401
        assert denied.headers["www-authenticate"].startswith("Bearer")
        assert TOKEN not in denied.text
        assert "bomagent_" not in denied.text
    assert ok.status_code == 200


def test_metrics_token_can_come_from_a_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    f = tmp_path / "token"
    f.write_text(TOKEN + "\n")
    monkeypatch.setenv("BOMAGENT_METRICS_TOKEN_FILE", str(f))
    settings = Settings(environment="test", auth_mode="local", metrics_enabled=True)
    assert settings.metrics_token == TOKEN
    assert TOKEN not in repr(settings)


def test_metrics_is_not_in_the_openapi_document():
    with _client(metrics_enabled=True) as client:
        assert "/metrics" not in client.get("/openapi.json").json()["paths"]


@pytest.mark.parametrize("empty", ["", "  \n"])
def test_an_empty_token_fails_closed_at_settings_load(empty: str, tmp_path: Path):
    with pytest.raises(ValueError, match="BOMAGENT_METRICS_TOKEN"):
        Settings(environment="test", auth_mode="local", metrics_enabled=True, metrics_token=empty)
    with pytest.raises(ValueError, match="BOMAGENT_METRICS_TOKEN"):
        create_app(
            Settings(
                environment="test", auth_mode="local", metrics_enabled=True, metrics_token=empty
            )
        )
    # disabled: nothing is served, so an empty value is harmless
    Settings(environment="test", auth_mode="local", metrics_token=empty)


def test_an_empty_token_file_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    f = tmp_path / "token"
    f.write_text("\n")
    monkeypatch.setenv("BOMAGENT_METRICS_TOKEN_FILE", str(f))
    with pytest.raises(ValueError, match="BOMAGENT_METRICS_TOKEN"):
        Settings(environment="test", auth_mode="local", metrics_enabled=True)

"""T-06: on-prem switches - organisation creation, API key lifetime, upload size."""

from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest

from bomagent_api.app import Settings, create_app
from bomagent_cad.base import MAX_FILE_BYTES
from bomagent_common.messaging import InMemoryQueue
from bomagent_common.storage import InMemoryObjectStore
from bomagent_testing.kb import make_kb

pytestmark = pytest.mark.integration

MIB = 1024 * 1024


def _client(app_engine, platform_engine, **settings: Any) -> httpx.AsyncClient:
    app = create_app(
        Settings(environment="test", auth_mode="local", **settings),
        engine=app_engine,
        platform_engine=platform_engine,
        store=InMemoryObjectStore(enforce_tenant=False),
        queues={"ingest": InMemoryQueue(), "runs": InMemoryQueue()},
        kb=make_kb(),
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://a")


async def _login(c: httpx.AsyncClient, sub: str) -> dict[str, str]:
    tok = (await c.post("/v1/dev/token", json={"sub": sub, "email": f"{sub}@x.eu"})).json()
    return {"Authorization": f"Bearer {tok['access_token']}"}


async def _org(c: httpx.AsyncClient, sub: str) -> dict[str, str]:
    auth = await _login(c, sub)
    org = await c.post("/v1/organizations", headers=auth, json={"name": sub, "slug": sub})
    assert org.status_code == 201, org.text
    return auth | {"X-Org-Id": org.json()["id"]}


async def test_org_creation_enabled_by_default(app_engine, platform_engine):
    c = _client(app_engine, platform_engine)
    await _org(c, f"on-{uuid.uuid4().hex[:6]}")


async def test_org_creation_can_be_disabled(app_engine, platform_engine):
    c = _client(app_engine, platform_engine, allow_organization_creation=False)
    auth = await _login(c, f"off-{uuid.uuid4().hex[:6]}")
    resp = await c.post("/v1/organizations", headers=auth, json={"name": "x", "slug": "x-off"})
    assert resp.status_code == 403
    assert resp.json()["type"].endswith("organization-creation-disabled")
    # everything else keeps working (the login itself, /me)
    assert (await c.get("/v1/me", headers=auth)).status_code == 200


async def _create(c, h, **body):
    return await c.post("/v1/api-keys", headers=h, json={"name": "k", "roles": ["viewer"]} | body)


def _days_left(created: dict[str, Any]) -> float:
    from datetime import UTC, datetime

    exp = datetime.fromisoformat(created["expires_at"])
    return (exp - datetime.now(UTC)).total_seconds() / 86400


async def test_api_key_default_has_no_cap(app_engine, platform_engine):
    c = _client(app_engine, platform_engine)
    h = await _org(c, f"k1-{uuid.uuid4().hex[:6]}")
    resp = await _create(c, h)
    assert resp.status_code == 201, resp.text
    assert resp.json()["expires_at"] is None
    long = await _create(c, h, expires_in_days=730)
    assert long.status_code == 201


async def test_api_key_without_expiry_gets_the_cap(app_engine, platform_engine):
    c = _client(app_engine, platform_engine, api_key_max_days=90)
    h = await _org(c, f"k2-{uuid.uuid4().hex[:6]}")
    resp = await _create(c, h)
    assert resp.status_code == 201, resp.text
    assert 89.9 < _days_left(resp.json()) <= 90


async def test_api_key_beyond_the_cap_is_refused(app_engine, platform_engine):
    c = _client(app_engine, platform_engine, api_key_max_days=90)
    h = await _org(c, f"k3-{uuid.uuid4().hex[:6]}")
    resp = await _create(c, h, expires_in_days=91)
    assert resp.status_code == 422
    assert resp.json()["type"].endswith("api-key-expiry-too-long")
    assert "90" in resp.json()["detail"]


async def test_api_key_within_cap_is_kept(app_engine, platform_engine):
    c = _client(app_engine, platform_engine, api_key_max_days=90)
    h = await _org(c, f"k4-{uuid.uuid4().hex[:6]}")
    resp = await _create(c, h, expires_in_days=30)
    assert resp.status_code == 201, resp.text
    assert 29.9 < _days_left(resp.json()) <= 30


async def test_upload_limit_is_configurable(app_engine, platform_engine):
    c = _client(app_engine, platform_engine, max_upload_mb=1)
    h = await _org(c, f"up-{uuid.uuid4().hex[:6]}")
    pid = (await c.post("/v1/projects", headers=h, json={"name": "p"})).json()["id"]
    url = f"/v1/projects/{pid}/files"
    ok = await c.post(url, headers=h, files={"file": ("a.kicad_sch", b"x" * MIB)})
    assert ok.status_code == 201, ok.text
    # just above the limit but inside the multipart slack: refused by the streaming counter
    over = await c.post(url, headers=h, files={"file": ("b.kicad_sch", b"x" * (MIB + 1))})
    assert over.status_code == 413
    assert over.json()["type"].endswith("file-too-large")
    # far above: refused from Content-Length before the body is read
    big = await c.post(url, headers=h, files={"file": ("c.kicad_sch", b"x" * (MIB + 200_000))})
    assert big.status_code == 413


def test_upload_limit_is_capped_at_the_parser_limit():
    assert Settings(environment="test", auth_mode="local").upload_limit_bytes == 64 * MIB
    huge = Settings(environment="test", auth_mode="local", max_upload_mb=1024)
    assert huge.upload_limit_bytes == MAX_FILE_BYTES

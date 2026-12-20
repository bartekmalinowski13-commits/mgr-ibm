"""Generic OIDC sign-in config, configurable CSP origins and security headers (T-03)."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from bomagent_allinone.app import Settings, create_app, spa_csp
from bomagent_common.storage import InMemoryObjectStore

ISSUER = "https://login.example-idp.test:8443/realms/bom"
SECURITY_HEADERS = {
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "permissions-policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "cross-origin-opener-policy": "same-origin",
    "cross-origin-resource-policy": "same-origin",
}


def _oidc(**kw: Any) -> Settings:
    base: dict[str, Any] = {
        "environment": "test",
        "auth_mode": "oidc",
        "oidc_issuer": ISSUER,
        "oidc_jwks_url": f"{ISSUER}/certs",
        "oidc_client_id": "bom-spa",
        "oidc_redirect_uri": "https://bom.corp.test/auth/callback",
        "start_workers": False,
    }
    return Settings(**(base | kw))


@contextlib.asynccontextmanager
async def running(app: Any) -> AsyncIterator[httpx.AsyncClient]:
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://onprem") as c,
    ):
        yield c


def _app(settings: Settings, app_engine: Any, platform_engine: Any) -> Any:
    return create_app(
        settings, engine=app_engine, platform_engine=platform_engine, store=InMemoryObjectStore()
    )


@pytest.fixture
def static_dir(tmp_path: Path) -> Path:
    (tmp_path / "index.html").write_text("<!doctype html><title>BOM Agent</title>")
    return tmp_path


@pytest.mark.integration
async def test_config_json_oidc_mode(app_engine, platform_engine):
    app = _app(_oidc(oidc_scopes="openid email groups"), app_engine, platform_engine)
    async with running(app) as client:
        resp = await client.get("/config.json")
    assert resp.status_code == 200
    assert resp.json() == {
        "auth": {
            "mode": "oidc",
            "issuer": ISSUER,
            "clientId": "bom-spa",
            "redirectUri": "https://bom.corp.test/auth/callback",
            "scopes": "openid email groups",
        },
        "mode": "demo",
        "llm": "fake",
        "embeddings": "fake",
        "research_mode": True,
    }


@pytest.mark.integration
async def test_config_json_oidc_defaults_scopes_and_derives_the_redirect_uri(
    app_engine, platform_engine
):
    app = _app(_oidc(oidc_redirect_uri=None), app_engine, platform_engine)
    async with running(app) as client:
        auth = (await client.get("/config.json")).json()["auth"]
    assert auth["scopes"] == "openid profile email"
    assert auth["redirectUri"] == "http://onprem/auth/callback"


@pytest.mark.integration
@pytest.mark.parametrize("missing", [{"oidc_client_id": None}, {"oidc_issuer": ""}])
async def test_config_json_oidc_missing_client_is_404(app_engine, platform_engine, missing):
    app = _app(_oidc(**missing), app_engine, platform_engine)
    async with running(app) as client:
        resp = await client.get("/config.json")
    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("application/problem+json")


def test_csp_allows_the_issuer_origin_in_oidc_mode():
    csp = spa_csp(_oidc().csp_connect_origins)
    assert "connect-src 'self' https://login.example-idp.test:8443;" in csp
    assert "/realms" not in csp  # an origin, not the issuer path
    # not in local mode, where the issuer plays no role in the SPA
    local = _oidc(auth_mode="local").csp_connect_origins
    assert "login.example-idp.test" not in spa_csp(local)


def test_csp_extra_origins():
    s = _oidc(
        csp_connect_src="https://graph.example.test http://vllm:8000 http://10.1.2.3:9000/ "
        "https://login.example-idp.test:8443"
    )
    assert s.csp_connect_origins == [
        "https://login.example-idp.test:8443",
        "https://graph.example.test",
        "http://vllm:8000",
        "http://10.1.2.3:9000",
    ]
    csp = spa_csp(s.csp_connect_origins)
    assert (
        "connect-src 'self' https://login.example-idp.test:8443 https://graph.example.test "
        "http://vllm:8000 http://10.1.2.3:9000;" in csp
    )
    assert spa_csp([]).count("connect-src 'self';") == 1
    assert spa_csp(["https://a.test/"]).count("connect-src 'self' https://a.test;") == 1


@pytest.mark.parametrize(
    "value",
    [
        "https://a.test; script-src 'unsafe-eval'",  # injects a directive
        "https://a.test;script-src",
        "'unsafe-eval'",
        "'self'",
        "*",
        "https://*.a.test",
        "http://public.example.com",  # plain http only for private hosts
        "ftp://a.test",
        "https://a.test/path",
        "https://user@a.test",
        "https://a.test?x=1",
        "a.test",
        "data:",
        "https://a.test,https://b.test",
    ],
)
def test_invalid_extra_origin_fails_startup(value):
    with pytest.raises(ValidationError, match="BOMAGENT_CSP_CONNECT_SRC"):
        _oidc(csp_connect_src=value)


def test_extra_origin_error_never_echoes_secret_looking_values():
    with pytest.raises(ValidationError) as err:
        _oidc(csp_connect_src="https://user:hunter2@a.test")
    assert "hunter2" not in str(err.value)


@pytest.mark.integration
def test_oidc_in_production_without_an_issuer_still_fails_startup(app_engine, platform_engine):
    s = _oidc(environment="prod", oidc_issuer="", oidc_jwks_url="", allow_fake_llm=True)
    with pytest.raises(RuntimeError, match="BOMAGENT_OIDC_ISSUER"):
        _app(s, app_engine, platform_engine)


@pytest.mark.integration
async def test_security_headers_present_on_spa_and_api(app_engine, platform_engine, static_dir):
    app = _app(_oidc(static_dir=str(static_dir)), app_engine, platform_engine)
    async with running(app) as client:
        responses = {
            "spa": await client.get("/"),
            "deep": await client.get("/projects/1"),
            "health": await client.get("/healthz"),
            "api_404": await client.get("/v1/does-not-exist"),
            "api_401": await client.get("/v1/projects"),
            "file_404": await client.get("/missing.js"),
        }
    for name, resp in responses.items():
        for header, value in SECURITY_HEADERS.items():
            assert resp.headers.get(header) == value, (name, header)
    assert responses["api_401"].status_code in (401, 403)
    assert (
        "connect-src 'self' https://login.example-idp.test:8443;"
        in (responses["spa"].headers["content-security-policy"])
    )


@pytest.mark.parametrize(
    "issuer",
    [
        "https://a.test;script-src 'unsafe-eval'/x",
        "https://a.test * /x",
        "https://a.test:99999/realms/x",
        "https://a.test:abc/realms/x",
        "http://public.example.com/realms/x",
        "https://[::1/x",
    ],
)
def test_an_issuer_that_is_not_a_clean_origin_fails_startup(issuer):
    with pytest.raises(ValidationError, match="BOMAGENT_OIDC_ISSUER") as err:
        _oidc(oidc_issuer=issuer)
    assert "unsafe-eval" not in str(err.value).replace("must be", "")


def test_a_private_http_issuer_is_allowed():
    assert _oidc(oidc_issuer="http://keycloak:8080/realms/x").csp_connect_origins == [
        "http://keycloak:8080"
    ]


def test_redirect_uri_is_required_outside_local_and_test():
    with pytest.raises(ValidationError, match="BOMAGENT_OIDC_REDIRECT_URI"):
        _oidc(environment="prod", oidc_redirect_uri=None, allow_fake_llm=True)
    _oidc(environment="prod", allow_fake_llm=True)  # set: fine
    _oidc(environment="test", oidc_redirect_uri=None)  # local/test keep the fallback


@pytest.mark.integration
async def test_config_json_is_never_cached(app_engine, platform_engine):
    app = _app(_oidc(), app_engine, platform_engine)
    async with running(app) as client:
        resp = await client.get("/config.json")
    assert resp.headers["cache-control"] == "no-store"


@pytest.mark.integration
async def test_supabase_winning_over_oidc_settings_is_logged(app_engine, platform_engine, capsys):
    _app(
        _oidc(supabase_url="https://abcdefghijklmnop.supabase.co", supabase_anon_key="anon"),
        app_engine,
        platform_engine,
    )
    lines = [ln for ln in capsys.readouterr().out.splitlines() if "oidc_sign_in_ignored" in ln]
    assert len(lines) == 1
    assert "BOMAGENT_OIDC_CLIENT_ID" in lines[0]

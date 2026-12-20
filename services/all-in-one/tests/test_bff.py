"""Backend-for-frontend sign-in (ADR-0027, T-32): the server runs the OIDC code flow, keeps the
session in ``app.auth_sessions`` and gives the browser only an HttpOnly cookie."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy import text

from bomagent_allinone.app import Settings, create_app, spa_csp
from bomagent_allinone.bff import SessionKeys, session_id_hash
from bomagent_api.auth import LOCAL_ISSUER, LocalIdp
from bomagent_common.db import platform_transaction, tenant_transaction
from bomagent_common.storage import InMemoryObjectStore

pytestmark = pytest.mark.integration

KEY = "integration-session-key-0123456789abcdef"  # a test value
AUDIENCE = "bom-web"
ISSUER = LOCAL_ISSUER
AUTHORIZE = f"{ISSUER}/authorize"
TOKEN = f"{ISSUER}/token"
END_SESSION = f"{ISSUER}/logout"
REDIRECT = "https://bom.corp.test/auth/callback"
SESSION_COOKIE = "__Host-bomagent_session"
LOGIN_COOKIE = "__Host-bomagent_login"
ORIGIN = "https://bom.corp.test"


class FakeIdp:
    """The identity provider's discovery and token endpoints behind ``httpx.MockTransport``."""

    def __init__(self) -> None:
        self.idp = LocalIdp(AUDIENCE)
        self.sub = f"u-{uuid.uuid4().hex[:10]}"
        self.challenge = ""
        self.nonce = ""
        self.id_ttl = 3600
        self.issue_refresh = True
        self.fail_exchange = False
        self.fail_refresh = False
        self.refresh_mode = "ok"  # ok | 500 | timeout | no_id_token
        self.refresh_tokens_seen: list[str] = []
        self.exchanges: list[dict[str, str]] = []

    def _id_token(self, nonce: str | None) -> str:
        extra = {"nonce": nonce} if nonce else None
        return self.idp.issue(
            self.sub, f"{self.sub}@example.test", "Test User", ttl_s=self.id_ttl, extra_claims=extra
        )

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == f"{ISSUER}/.well-known/openid-configuration":
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": AUTHORIZE,
                    "token_endpoint": TOKEN,
                    "end_session_endpoint": END_SESSION,
                },
            )
        if url == TOKEN and request.method == "POST":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            if form["grant_type"] == "authorization_code":
                self.exchanges.append(form)
                digest = hashlib.sha256(form["code_verifier"].encode()).digest()
                challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
                if self.fail_exchange or form["code"] != "good-code" or challenge != self.challenge:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                body: dict[str, Any] = {"id_token": self._id_token(self.nonce)}
                if self.issue_refresh:
                    body["refresh_token"] = "refresh-1"
                return httpx.Response(200, json=body)
            if form["grant_type"] == "refresh_token":
                self.refresh_tokens_seen.append(form["refresh_token"])
                if self.fail_refresh:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                if self.refresh_mode == "500":
                    return httpx.Response(503, json={"error": "temporarily_unavailable"})
                if self.refresh_mode == "timeout":
                    raise httpx.ReadTimeout("slow idp", request=request)
                if self.refresh_mode == "no_id_token":
                    return httpx.Response(200, json={"access_token": "at", "expires_in": 600})
                n = len(self.refresh_tokens_seen) + 1
                return httpx.Response(
                    200, json={"id_token": self._id_token(None), "refresh_token": f"refresh-{n}"}
                )
        return httpx.Response(404)


PAGE = "<!doctype html><html><head><title>BOM Agent</title></head><body></body></html>"


@pytest.fixture
def static_dir(tmp_path: Path) -> Path:
    (tmp_path / "index.html").write_text(PAGE)
    return tmp_path


def _settings(static_dir: Path, **kw: Any) -> Settings:
    base: dict[str, Any] = {
        "environment": "test",
        "auth_mode": "oidc",
        "oidc_issuer": ISSUER,
        "oidc_audience": AUDIENCE,
        "oidc_client_id": "bom-web",
        "oidc_redirect_uri": REDIRECT,
        "auth_session": "bff",
        "session_key": KEY,
        "start_workers": False,
        "static_dir": str(static_dir),
    }
    return Settings(**(base | kw))


@contextlib.asynccontextmanager
async def running(
    settings: Settings, app_engine: Any, platform_engine: Any, fake: FakeIdp
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(
        settings,
        engine=app_engine,
        platform_engine=platform_engine,
        store=InMemoryObjectStore(),
        idp_transport=httpx.MockTransport(fake.handler),
    )
    app.state.verifier = fake.idp.verifier  # the fake IdP's key instead of a JWKS fetch
    app.state.fake_idp = fake
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as client,
    ):
        client.app = app  # type: ignore[attr-defined]
        yield client


@pytest.fixture
async def env(static_dir, app_engine, platform_engine):
    fake = FakeIdp()
    async with running(_settings(static_dir), app_engine, platform_engine, fake) as client:
        yield client, fake


async def start_login(client: httpx.AsyncClient, fake: FakeIdp, **params: str) -> httpx.Response:
    resp = await client.get("/auth/login", params=params)
    assert resp.status_code == 303, resp.text
    query = parse_qs(urlsplit(resp.headers["location"]).query)
    fake.challenge, fake.nonce = query["code_challenge"][0], query["nonce"][0]
    return resp


async def sign_in(client: httpx.AsyncClient, fake: FakeIdp, **params: str) -> httpx.Response:
    login = await start_login(client, fake, **params)
    state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
    return await client.get("/auth/callback", params={"code": "good-code", "state": state})


async def csrf_of(client: httpx.AsyncClient) -> str:
    resp = await client.get("/auth/session")
    assert resp.status_code == 200, resp.text
    return str(resp.json()["csrfToken"])


async def session_row(platform_engine: Any, session_id: str) -> Any:
    async with platform_transaction(platform_engine) as conn:
        return (
            await conn.execute(
                text("SELECT * FROM app.auth_sessions WHERE id_hash = :h"),
                {"h": session_id_hash(session_id)},
            )
        ).first()


def set_cookie_headers(resp: httpx.Response) -> list[str]:
    return resp.headers.get_list("set-cookie")


# ---------------------------------------------------------------- login


async def test_login_redirects_to_the_provider_with_pkce_state_and_nonce(env):
    client, _ = env
    resp = await client.get("/auth/login")
    assert resp.status_code == 303
    parts = urlsplit(resp.headers["location"])
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == AUTHORIZE
    q = {k: v[0] for k, v in parse_qs(parts.query).items()}
    assert q["response_type"] == "code"
    assert q["client_id"] == "bom-web"
    assert q["redirect_uri"] == REDIRECT
    assert q["scope"] == "openid profile email"
    assert q["code_challenge_method"] == "S256"
    assert len(q["code_challenge"]) == 43  # base64url of a SHA-256
    assert len(q["state"]) >= 32
    assert len(q["nonce"]) >= 32
    assert "code_verifier" not in q  # the verifier stays on the server side
    assert resp.headers["cache-control"] == "no-store"


async def test_login_values_are_random_per_attempt(env):
    client, _ = env
    first = parse_qs(urlsplit((await client.get("/auth/login")).headers["location"]).query)
    second = parse_qs(urlsplit((await client.get("/auth/login")).headers["location"]).query)
    for name in ("state", "nonce", "code_challenge"):
        assert first[name] != second[name]


async def test_login_cookie_is_sealed_and_hardened(env):
    client, fake = env
    resp = await start_login(client, fake)
    (cookie,) = [c for c in set_cookie_headers(resp) if c.startswith(LOGIN_COOKIE)]
    low = cookie.lower()
    assert "httponly" in low
    assert "secure" in low
    assert "samesite=lax" in low
    assert "path=/" in low
    assert "domain" not in low
    assert "max-age=" in low
    state = parse_qs(urlsplit(resp.headers["location"]).query)["state"][0]
    assert state not in cookie  # sealed, not readable


async def test_login_does_not_follow_an_open_redirect(env):
    client, fake = env
    resp = await sign_in(client, fake, return_to="//evil.example/x")
    assert resp.headers["location"] == "/"
    resp = await sign_in(client, fake, return_to="/projects/42")
    assert resp.headers["location"] == "/projects/42"


# ---------------------------------------------------------------- callback


async def test_callback_sets_a_hardened_session_cookie_and_leaks_no_token(env, platform_engine):
    client, fake = env
    resp = await sign_in(client, fake)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"
    cookies = [c for c in set_cookie_headers(resp) if c.startswith(f"{SESSION_COOKIE}=")]
    assert len(cookies) == 1
    low = cookies[0].lower()
    for attr in ("httponly", "secure", "samesite=strict", "path=/"):
        assert attr in low, cookies[0]
    assert "domain" not in low
    session_id = client.cookies[SESSION_COOKIE]
    assert len(session_id) >= 43  # >= 256 bits as base64url
    # nothing the identity provider issued reaches the browser
    everything = resp.text + str(resp.headers)
    assert "refresh-1" not in everything
    assert "id_token" not in everything
    # the login cookie is spent
    assert any(
        c.startswith(f"{LOGIN_COOKIE}=") and "max-age=0" in c.lower()
        for c in set_cookie_headers(resp)
    )
    # the exchange carried the PKCE verifier
    assert fake.exchanges[0]["redirect_uri"] == REDIRECT
    # server side: hashed id, encrypted refresh token
    row = await session_row(platform_engine, session_id)
    assert row.id_hash != session_id
    assert row.sub == fake.sub
    assert b"refresh-1" not in bytes(row.refresh_token_enc)
    assert (
        SessionKeys(KEY).open(bytes(row.refresh_token_enc), aad=row.id_hash.encode())
        == b"refresh-1"
    )


async def test_the_cookie_authenticates_api_requests_and_session_endpoint(env):
    client, fake = env
    await sign_in(client, fake)
    me = await client.get("/v1/me")
    assert me.status_code == 200
    assert me.json()["sub"] == fake.sub
    info = await client.get("/auth/session")
    body = info.json()
    assert body["sub"] == fake.sub
    assert body["email"] == f"{fake.sub}@example.test"
    assert body["csrfToken"]
    assert info.headers["cache-control"] == "no-store"
    assert "token" not in {k.lower() for k in body if k != "csrfToken"}
    assert "refresh" not in info.text.lower()
    assert "id_token" not in info.text


async def test_session_endpoint_without_a_session_is_401(env):
    client, _ = env
    resp = await client.get("/auth/session")
    assert resp.status_code == 401
    assert resp.headers["content-type"].startswith("application/problem+json")


@pytest.mark.parametrize("failure", ["state", "no-login-cookie", "tampered", "nonce", "exchange"])
async def test_callback_failures_start_no_session(env, failure):
    client, fake = env
    login = await start_login(client, fake)
    state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
    if failure == "state":
        state = "x" * 43
    elif failure == "no-login-cookie":
        client.cookies.delete(LOGIN_COOKIE)
    elif failure == "tampered":
        value = client.cookies[LOGIN_COOKIE]
        client.cookies.set(LOGIN_COOKIE, value[:-2] + ("AA" if value[-2:] != "AA" else "BB"))
    elif failure == "nonce":
        fake.nonce = "a-nonce-this-browser-never-sent"
    elif failure == "exchange":
        fake.fail_exchange = True
    resp = await client.get("/auth/callback", params={"code": "good-code", "state": state})
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/login?error=")
    assert SESSION_COOKIE not in client.cookies
    assert (await client.get("/v1/me")).status_code == 401


async def test_callback_checks_the_iss_response_parameter_when_present(env):
    client, fake = env
    login = await start_login(client, fake)
    state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
    bad = await client.get(
        "/auth/callback",
        params={"code": "good-code", "state": state, "iss": "https://evil.example"},
    )
    assert bad.headers["location"].startswith("/login?error=")  # RFC 9207 mix-up defence
    assert SESSION_COOKIE not in client.cookies
    login = await start_login(client, fake)
    state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
    ok = await client.get(
        "/auth/callback", params={"code": "good-code", "state": state, "iss": ISSUER}
    )
    assert ok.headers["location"] == "/"
    assert SESSION_COOKIE in client.cookies


async def test_callback_with_a_provider_error_is_refused(env):
    client, fake = env
    await start_login(client, fake)
    resp = await client.get("/auth/callback", params={"error": "access_denied", "state": "x"})
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/login?error=")
    assert SESSION_COOKIE not in client.cookies


async def test_a_login_cannot_be_replayed(env):
    client, fake = env
    login = await start_login(client, fake)
    state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
    first = await client.get("/auth/callback", params={"code": "good-code", "state": state})
    assert first.headers["location"] == "/"
    client.cookies.delete(SESSION_COOKIE)
    second = await client.get("/auth/callback", params={"code": "good-code", "state": state})
    assert second.headers["location"].startswith("/login?error=")  # login cookie was spent
    assert SESSION_COOKIE not in client.cookies


async def test_login_rotates_the_session_id_and_revokes_the_old_one(env, platform_engine):
    client, fake = env
    await sign_in(client, fake)
    old = client.cookies[SESSION_COOKIE]
    await sign_in(client, fake)
    new = client.cookies[SESSION_COOKIE]
    assert new != old
    old_row = await session_row(platform_engine, old)
    assert old_row.revoked_at is not None
    assert (await client.get("/v1/me")).status_code == 200
    client.cookies.set(SESSION_COOKIE, old)
    assert (await client.get("/v1/me")).status_code == 401


# ---------------------------------------------------------------- CSRF and origin


async def test_state_changing_request_without_a_csrf_token_is_403(env):
    client, fake = env
    await sign_in(client, fake)
    body = {"name": "Acme", "slug": f"acme-{uuid.uuid4().hex[:8]}"}
    resp = await client.post("/v1/organizations", json=body)
    assert resp.status_code == 403
    assert resp.json()["type"].endswith("/csrf-failed")
    bad = await client.post("/v1/organizations", json=body, headers={"X-CSRF-Token": "nope"})
    assert bad.status_code == 403
    ok = await client.post(
        "/v1/organizations", json=body, headers={"X-CSRF-Token": await csrf_of(client)}
    )
    assert ok.status_code == 201, ok.text


async def test_a_csrf_token_of_another_session_is_refused(
    env, static_dir, app_engine, platform_engine
):
    client, fake = env
    await sign_in(client, fake)
    other_fake = FakeIdp()
    async with running(_settings(static_dir), app_engine, platform_engine, other_fake) as other:
        await sign_in(other, other_fake)
        foreign = await csrf_of(other)
    resp = await client.post(
        "/v1/organizations",
        json={"name": "A", "slug": f"acme-{uuid.uuid4().hex[:8]}"},
        headers={"X-CSRF-Token": foreign},
    )
    assert resp.status_code == 403


async def test_cross_origin_request_is_refused_even_with_a_valid_token(env):
    client, fake = env
    await sign_in(client, fake)
    token = await csrf_of(client)
    body = {"name": "A", "slug": f"acme-{uuid.uuid4().hex[:8]}"}
    for headers in (
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Sec-Fetch-Site": "cross-site"},
    ):
        resp = await client.post(
            "/v1/organizations", json=body, headers={"X-CSRF-Token": token, **headers}
        )
        assert resp.status_code == 403, headers
    same = await client.post(
        "/v1/organizations", json=body, headers={"X-CSRF-Token": token, "Origin": ORIGIN}
    )
    assert same.status_code == 201


async def test_safe_methods_need_no_csrf_token(env):
    client, fake = env
    await sign_in(client, fake)
    assert (await client.get("/v1/me")).status_code == 200


async def test_bearer_requests_are_unchanged_in_bff_mode(env):
    client, fake = env
    token = fake.idp.issue("cli-user", "cli@example.test", "CLI")
    headers = {"Authorization": f"Bearer {token}"}
    assert (await client.get("/v1/me", headers=headers)).status_code == 200
    slug = f"cli-{uuid.uuid4().hex[:8]}"
    made = await client.post("/v1/organizations", headers=headers, json={"name": "C", "slug": slug})
    assert made.status_code == 201  # no CSRF token for a bearer caller
    bad = await client.get("/v1/me", headers={"Authorization": "Bearer garbage"})
    assert bad.status_code == 401
    assert (await client.get("/v1/me")).status_code == 401  # and no cookie, no access


async def test_a_bearer_header_wins_over_the_cookie(env):
    client, fake = env
    await sign_in(client, fake)
    token = fake.idp.issue("someone-else", "else@example.test", "Else")
    me = await client.get("/v1/me", headers={"Authorization": f"Bearer {token}"})
    assert me.json()["sub"] == "someone-else"


# ---------------------------------------------------------------- refresh


async def backdate(platform_engine: Any, session_id: str, **columns: str) -> None:
    sets = ", ".join(f"{c} = now() - interval '{v}'" for c, v in columns.items())
    async with platform_transaction(platform_engine) as conn:
        await conn.execute(
            text(f"UPDATE app.auth_sessions SET {sets} WHERE id_hash = :h"),
            {"h": session_id_hash(session_id)},
        )


async def test_an_expired_id_token_is_refreshed_server_side(env, platform_engine):
    client, fake = env
    await sign_in(client, fake)
    sid = client.cookies[SESSION_COOKIE]
    await backdate(platform_engine, sid, id_expires_at="1 minute")
    assert (await client.get("/v1/me")).status_code == 200
    assert fake.refresh_tokens_seen == ["refresh-1"]
    row = await session_row(platform_engine, sid)
    assert row.id_expires_at is not None
    assert (
        SessionKeys(KEY).open(bytes(row.refresh_token_enc), aad=row.id_hash.encode())
        == b"refresh-2"
    )
    assert (await client.get("/v1/me")).status_code == 200  # fresh again: no second refresh
    assert fake.refresh_tokens_seen == ["refresh-1"]
    await backdate(platform_engine, sid, id_expires_at="1 minute")
    assert (await client.get("/v1/me")).status_code == 200
    assert fake.refresh_tokens_seen == ["refresh-1", "refresh-2"]  # the rotated token is used


async def test_a_failed_refresh_ends_the_session(env, platform_engine):
    client, fake = env
    await sign_in(client, fake)
    sid = client.cookies[SESSION_COOKIE]
    await backdate(platform_engine, sid, id_expires_at="1 minute")
    fake.fail_refresh = True
    assert (await client.get("/v1/me")).status_code == 401
    assert (await session_row(platform_engine, sid)).revoked_at is not None
    fake.fail_refresh = False
    assert (await client.get("/v1/me")).status_code == 401  # stays revoked


@pytest.mark.parametrize("mode", ["500", "timeout"])
async def test_a_transient_refresh_failure_keeps_the_session(env, platform_engine, mode):
    client, fake = env
    await sign_in(client, fake)
    sid = client.cookies[SESSION_COOKIE]
    await backdate(platform_engine, sid, id_expires_at="1 minute")
    fake.refresh_mode = mode
    res = await client.get("/v1/me")
    assert res.status_code == 503  # not 401: the SPA must not sign the user out
    row = await session_row(platform_engine, sid)
    assert row.revoked_at is None
    assert row.refresh_token_enc is not None
    fake.refresh_mode = "ok"
    assert (await client.get("/v1/me")).status_code == 200  # the next request retries
    assert fake.refresh_tokens_seen == ["refresh-1", "refresh-1"]


async def test_concurrent_requests_refresh_once_and_leave_no_lock_behind(env, platform_engine):
    import asyncio

    client, fake = env
    await sign_in(client, fake)
    sid = client.cookies[SESSION_COOKIE]
    await backdate(platform_engine, sid, id_expires_at="1 minute")
    results = await asyncio.gather(*(client.get("/v1/me") for _ in range(4)))
    assert [r.status_code for r in results] == [200] * 4
    assert fake.refresh_tokens_seen == ["refresh-1"]


async def test_a_jwks_outage_during_refresh_keeps_the_session(env, platform_engine, monkeypatch):
    from jwt.exceptions import PyJWKClientConnectionError

    client, fake = env
    await sign_in(client, fake)
    sid = client.cookies[SESSION_COOKIE]
    await backdate(platform_engine, sid, id_expires_at="1 minute")
    verifier = client.app.state.verifier  # type: ignore[attr-defined]

    class DownJwks:
        def get_signing_key_from_jwt(self, token: str) -> Any:
            raise PyJWKClientConnectionError("jwks unreachable")

    with monkeypatch.context() as m:
        m.setattr(verifier, "_jwk_client", DownJwks())
        assert (await client.get("/v1/me")).status_code == 503
    assert (await session_row(platform_engine, sid)).revoked_at is None
    assert (await client.get("/v1/me")).status_code == 200  # JWKS back: the retry succeeds


async def test_a_refreshed_id_token_of_another_user_revokes(env, platform_engine):
    client, fake = env
    await sign_in(client, fake)
    sid = client.cookies[SESSION_COOKIE]
    await backdate(platform_engine, sid, id_expires_at="1 minute")
    fake.sub = "someone-else"  # the refresh answers with a token of another subject
    assert (await client.get("/v1/me")).status_code == 401
    assert (await session_row(platform_engine, sid)).revoked_at is not None


async def test_a_refresh_response_without_an_id_token_keeps_the_identity(env, platform_engine):
    client, fake = env
    await sign_in(client, fake)
    sid = client.cookies[SESSION_COOKIE]
    await backdate(platform_engine, sid, id_expires_at="1 minute")
    fake.refresh_mode = "no_id_token"
    me = await client.get("/v1/me")
    assert me.status_code == 200
    assert me.json()["sub"] == fake.sub
    row = await session_row(platform_engine, sid)
    assert row.revoked_at is None
    assert (await client.get("/v1/me")).status_code == 200
    assert fake.refresh_tokens_seen == ["refresh-1"]  # id_expires_at moved forward


async def test_without_a_refresh_token_the_session_ends_with_the_id_token(env, platform_engine):
    client, fake = env
    fake.issue_refresh = False
    await sign_in(client, fake)
    sid = client.cookies[SESSION_COOKIE]
    row = await session_row(platform_engine, sid)
    assert row.refresh_token_enc is None
    assert row.expires_at <= row.id_expires_at  # never outlives the ID token
    await backdate(platform_engine, sid, id_expires_at="1 minute")
    assert (await client.get("/v1/me")).status_code == 401
    assert fake.refresh_tokens_seen == []


# ---------------------------------------------------------------- expiry


async def test_idle_session_expires(env, platform_engine):
    client, fake = env
    await sign_in(client, fake)
    await backdate(platform_engine, client.cookies[SESSION_COOKIE], last_seen_at="2 hours")
    assert (await client.get("/v1/me")).status_code == 401


async def test_absolute_lifetime_is_enforced(env, platform_engine):
    client, fake = env
    await sign_in(client, fake)
    await backdate(platform_engine, client.cookies[SESSION_COOKIE], expires_at="1 second")
    assert (await client.get("/v1/me")).status_code == 401


async def test_activity_keeps_a_session_alive_but_not_past_the_absolute_limit(env, platform_engine):
    client, fake = env
    await sign_in(client, fake)
    sid = client.cookies[SESSION_COOKIE]
    await backdate(platform_engine, sid, last_seen_at="20 minutes")  # idle limit is 30 minutes
    assert (await client.get("/v1/me")).status_code == 200
    row = await session_row(platform_engine, sid)
    async with platform_transaction(platform_engine) as conn:
        age = (await conn.execute(text("SELECT now() - :t"), {"t": row.last_seen_at})).scalar()
    assert age.total_seconds() < 60  # touched


async def test_unknown_or_malformed_cookies_are_401(env):
    client, _ = env
    for value in ("", "x", "a" * 500, "../../etc/passwd", "' OR 1=1 --"):
        client.cookies.set(SESSION_COOKIE, value)
        assert (await client.get("/v1/me")).status_code == 401, value


# ---------------------------------------------------------------- logout


async def test_logout_revokes_the_session_and_audits_it(env, platform_engine, app_engine):
    client, fake = env
    await sign_in(client, fake)
    token = await csrf_of(client)
    slug = f"acme-{uuid.uuid4().hex[:8]}"
    made = await client.post(
        "/v1/organizations", json={"name": "Acme", "slug": slug}, headers={"X-CSRF-Token": token}
    )
    org_id = uuid.UUID(made.json()["id"])
    sid = client.cookies[SESSION_COOKIE]
    out = await client.post("/auth/logout", headers={"X-CSRF-Token": token})
    assert out.status_code == 200
    end = out.json()["endSessionUrl"]
    assert end.startswith(END_SESSION)
    assert "client_id=bom-web" in end
    assert "id_token_hint" not in end
    cleared = [c for c in set_cookie_headers(out) if c.startswith(f"{SESSION_COOKIE}=")]
    assert cleared
    assert "max-age=0" in cleared[0].lower()
    assert "httponly" in cleared[0].lower()
    assert (await session_row(platform_engine, sid)).revoked_at is not None
    client.cookies.set(SESSION_COOKIE, sid)  # replaying the old cookie gets nowhere
    assert (await client.get("/v1/me")).status_code == 401
    async with tenant_transaction(app_engine, org_id) as conn:
        actions = [
            r.action
            for r in await conn.execute(text("SELECT action FROM audit.events ORDER BY seq"))
        ]
    assert "auth.logout" in actions


async def test_logout_needs_the_csrf_token(env, platform_engine):
    client, fake = env
    await sign_in(client, fake)
    sid = client.cookies[SESSION_COOKIE]
    assert (await client.post("/auth/logout")).status_code == 403
    assert (
        await session_row(platform_engine, sid)
    ).revoked_at is None  # a forged logout does nothing


async def test_logout_without_a_session_is_harmless(env):
    client, _ = env
    resp = await client.post("/auth/logout")
    assert resp.status_code == 200
    assert resp.json()["endSessionUrl"] is None


async def test_login_is_audited_in_every_organisation_of_the_user(env, app_engine):
    client, fake = env
    await sign_in(client, fake)
    token = await csrf_of(client)
    made = await client.post(
        "/v1/organizations",
        json={"name": "Acme", "slug": f"acme-{uuid.uuid4().hex[:8]}"},
        headers={"X-CSRF-Token": token},
    )
    org_id = uuid.UUID(made.json()["id"])
    await sign_in(client, fake)  # a second sign-in: the user now belongs to an organisation
    async with tenant_transaction(app_engine, org_id) as conn:
        rows = (
            await conn.execute(
                text("SELECT action, actor_id, after FROM audit.events WHERE action = 'auth.login'")
            )
        ).all()
    assert len(rows) == 1
    assert rows[0].actor_id == fake.sub
    assert "refresh" not in json.dumps(rows[0].after or {})


# ---------------------------------------------------------------- config and CSP


async def test_config_json_announces_the_bff_mode(env):
    client, _ = env
    body = (await client.get("/config.json")).json()
    assert body["auth"] == {
        "mode": "bff",
        "loginUrl": "/auth/login",
        "sessionUrl": "/auth/session",
        "logoutUrl": "/auth/logout",
    }
    assert "issuer" not in json.dumps(body)
    assert "clientId" not in json.dumps(body)


async def test_the_spa_catch_all_does_not_shadow_the_auth_routes(env):
    client, _ = env
    assert (
        (await client.get("/auth/session"))
        .headers["content-type"]
        .startswith("application/problem")
    )
    page = await client.get("/projects")
    assert page.status_code == 200
    assert "BOM Agent" in page.text


def test_csp_never_allows_unsafe_inline_scripts_and_the_style_nonce_replaces_it():
    default = spa_csp([])
    assert "script-src 'self';" in default
    assert "unsafe-eval" not in default
    assert "style-src 'self' 'unsafe-inline'" in default  # default mode: unchanged
    nonced = spa_csp([], style_nonce="abc123")
    assert "style-src 'self' 'nonce-abc123';" in nonced
    assert "unsafe-inline" not in nonced
    assert "unsafe-eval" not in nonced
    assert "script-src 'self';" in nonced


async def test_bff_index_carries_a_fresh_nonce_in_header_and_meta(env):
    client, _ = env
    seen = set()
    for path in ("/", "/projects/1", "/index.html"):
        resp = await client.get(path)
        csp = resp.headers["content-security-policy"]
        assert "unsafe-inline" not in csp
        nonce = csp.split("'nonce-")[1].split("'")[0]
        assert f'<meta name="csp-nonce" content="{nonce}" />' in resp.text
        assert resp.headers["cache-control"] == "no-store"
        seen.add(nonce)
    assert len(seen) == 3  # a new nonce for every response


async def test_default_mode_index_is_unchanged(static_dir, app_engine, platform_engine):
    settings = _settings(static_dir, auth_session="spa", session_key=None)
    async with running(settings, app_engine, platform_engine, FakeIdp()) as client:
        resp = await client.get("/")
        assert (
            (await client.get("/auth/session")).headers["content-type"].startswith("text/html")
        )  # no bff routes in spa mode: the SPA fallback answers
    assert resp.headers["content-security-policy"] == spa_csp(
        [ISSUER]
    )  # issuer origin is the only extra
    assert resp.text == PAGE
    assert "csp-nonce" not in resp.text


# ---------------------------------------------------------------- error and edge paths


class DownIdp(FakeIdp):
    """An identity provider whose discovery document cannot be fetched."""

    def handler(self, request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/.well-known/openid-configuration"):
            return httpx.Response(503)
        return super().handler(request)


async def test_login_with_an_unreachable_provider_is_502_and_sets_no_cookie(
    static_dir, app_engine, platform_engine
):
    async with running(_settings(static_dir), app_engine, platform_engine, DownIdp()) as client:
        resp = await client.get("/auth/login")
    assert resp.status_code == 502
    assert resp.json()["type"].endswith("/idp-unavailable")
    assert LOGIN_COOKIE not in "".join(set_cookie_headers(resp))


async def test_a_well_formed_but_unknown_session_cookie_is_401(env):
    client, _ = env
    client.cookies.set(SESSION_COOKIE, "A" * 43)  # right shape, never issued
    assert (await client.get("/v1/me")).status_code == 401
    assert (await client.get("/auth/session")).status_code == 401


async def test_a_session_revoked_while_the_refresh_waits_for_its_lock_is_401(
    env, platform_engine, monkeypatch
):
    client, fake = env
    await sign_in(client, fake)
    sid = client.cookies[SESSION_COOKIE]
    await backdate(platform_engine, sid, id_expires_at="1 minute")
    store = client.app.state.cookie_sessions.store  # type: ignore[attr-defined]
    real_load = store.load
    calls = 0

    async def load(session_id: str) -> Any:
        nonlocal calls
        calls += 1
        return await real_load(session_id) if calls == 1 else None  # gone by the second look

    monkeypatch.setattr(store, "load", load)
    assert (await client.get("/v1/me")).status_code == 401
    assert fake.refresh_tokens_seen == []  # the refresh token was never spent


async def test_a_refresh_token_that_cannot_be_opened_revokes_the_session(env, platform_engine):
    client, fake = env
    await sign_in(client, fake)
    sid = client.cookies[SESSION_COOKIE]
    async with platform_transaction(platform_engine) as conn:
        await conn.execute(
            text("UPDATE app.auth_sessions SET refresh_token_enc = :junk WHERE id_hash = :h"),
            {"junk": b"x" * 64, "h": session_id_hash(sid)},
        )
    await backdate(platform_engine, sid, id_expires_at="1 minute")
    assert (await client.get("/v1/me")).status_code == 401
    assert (await session_row(platform_engine, sid)).revoked_at is not None
    assert fake.refresh_tokens_seen == []  # nothing was sent to the provider


async def test_a_refresh_whose_id_token_fails_verification_revokes(
    env, platform_engine, monkeypatch
):
    from bomagent_common.problems import ProblemError

    client, fake = env
    await sign_in(client, fake)
    sid = client.cookies[SESSION_COOKIE]
    await backdate(platform_engine, sid, id_expires_at="1 minute")
    sessions = client.app.state.cookie_sessions  # type: ignore[attr-defined]

    async def rejected(tokens: Any) -> Any:
        raise ProblemError(401, "Unauthorized", "bad signature", slug="invalid-token")

    monkeypatch.setattr(sessions, "_verify", rejected)
    assert (await client.get("/v1/me")).status_code == 401  # a 401 problem is not a 503
    assert (await session_row(platform_engine, sid)).revoked_at is not None
    assert (await session_row(platform_engine, sid)).refresh_token_enc is None  # token dropped


async def test_a_refresh_with_a_non_json_400_is_transient(env, platform_engine):
    client, fake = env
    await sign_in(client, fake)
    sid = client.cookies[SESSION_COOKIE]
    await backdate(platform_engine, sid, id_expires_at="1 minute")
    original = fake.handler

    def html_400(request: httpx.Request) -> httpx.Response:
        if str(request.url) == TOKEN and b"refresh_token" in request.content:
            return httpx.Response(400, content=b"<html>proxy error</html>")
        return original(request)

    transport = client.app.state.cookie_sessions.provider._transport  # type: ignore[attr-defined]
    transport.handler = html_400
    res = await client.get("/v1/me")
    assert res.status_code == 503  # not 401: only an explicit invalid_grant ends the session
    assert (await session_row(platform_engine, sid)).revoked_at is None


async def test_callback_without_an_id_token_starts_no_session(env):
    client, fake = env
    login = await start_login(client, fake)
    state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
    original = fake.handler

    def no_id_token(request: httpx.Request) -> httpx.Response:
        if str(request.url) == TOKEN:
            return httpx.Response(200, json={"access_token": "at"})
        return original(request)

    client.app.state.cookie_sessions.provider._transport.handler = no_id_token  # type: ignore[attr-defined]
    resp = await client.get("/auth/callback", params={"code": "good-code", "state": state})
    assert resp.headers["location"].startswith("/login?error=")
    assert SESSION_COOKIE not in client.cookies


async def test_callback_with_an_expired_login_cookie_is_refused(env, monkeypatch):
    client, fake = env
    login = await start_login(client, fake)
    state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
    real_time = time.time
    monkeypatch.setattr("bomagent_allinone.bff.time.time", lambda: real_time() + 3600)
    resp = await client.get("/auth/callback", params={"code": "good-code", "state": state})
    assert resp.headers["location"].startswith("/login?error=")
    assert fake.exchanges == []  # the code was never exchanged
    assert SESSION_COOKIE not in client.cookies


async def test_audit_skips_memberships_that_are_not_active(env, app_engine, monkeypatch):
    client, fake = env
    await sign_in(client, fake)
    made = await client.post(
        "/v1/organizations",
        json={"name": "Acme", "slug": f"acme-{uuid.uuid4().hex[:8]}"},
        headers={"X-CSRF-Token": await csrf_of(client)},
    )
    org_id = uuid.UUID(made.json()["id"])

    async def invited(request: Any, principal: Any) -> list[dict[str, Any]]:
        return [{"tenant_id": org_id, "roles": ["admin"], "status": "invited"}]

    monkeypatch.setattr("bomagent_allinone.bff.memberships", invited)
    resp = await sign_in(client, fake)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"
    async with tenant_transaction(app_engine, org_id) as conn:
        logins = (
            await conn.execute(text("SELECT count(*) FROM audit.events WHERE action='auth.login'"))
        ).scalar()
    assert logins == 0  # an invited (not yet active) member has no audit trail in that tenant


async def test_a_failing_audit_does_not_block_signing_in_or_out(env, platform_engine, monkeypatch):
    client, fake = env

    async def broken(request: Any, principal: Any) -> Any:
        raise RuntimeError("audit store down")

    monkeypatch.setattr("bomagent_allinone.bff.memberships", broken)
    resp = await sign_in(client, fake)
    assert resp.headers["location"] == "/"  # signed in regardless
    sid = client.cookies[SESSION_COOKIE]
    out = await client.post("/auth/logout", headers={"X-CSRF-Token": await csrf_of(client)})
    assert out.status_code == 200
    assert (await session_row(platform_engine, sid)).revoked_at is not None


async def test_logout_still_revokes_when_the_provider_is_down(env, platform_engine, monkeypatch):
    client, fake = env
    await sign_in(client, fake)
    sid = client.cookies[SESSION_COOKIE]
    token = await csrf_of(client)
    provider = client.app.state.cookie_sessions.provider  # type: ignore[attr-defined]

    async def down() -> Any:
        raise httpx.ConnectError("idp gone")

    monkeypatch.setattr(provider, "endpoints", down)
    out = await client.post("/auth/logout", headers={"X-CSRF-Token": token})
    assert out.status_code == 200
    assert out.json()["endSessionUrl"] is None
    assert (await session_row(platform_engine, sid)).revoked_at is not None


async def test_logout_with_an_unknown_session_cookie_clears_it_and_audits_nothing(env):
    client, _ = env
    client.cookies.set(SESSION_COOKIE, "B" * 43)  # right shape, never issued
    out = await client.post("/auth/logout")  # no CSRF token needed: there is no session to protect
    assert out.status_code == 200
    assert out.json()["endSessionUrl"] is None
    cleared = [c for c in set_cookie_headers(out) if c.startswith(f"{SESSION_COOKIE}=")]
    assert cleared
    assert "max-age=0" in cleared[0].lower()

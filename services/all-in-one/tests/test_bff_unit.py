"""BFF session building blocks without a database (ADR-0027): sealing, CSRF, redirects."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from bomagent_allinone import bff
from bomagent_allinone.app import Settings
from bomagent_allinone.bff import (
    BffSessions,
    Provider,
    SessionKeys,
    check_origin,
    safe_return_to,
    session_id_hash,
)

KEY = "unit-test-session-key-0123456789abcdef"  # 38 chars, a test value
ISSUER = "https://login.example-idp.test/realms/bom"


def test_seal_roundtrip_and_tamper_detection():
    keys = SessionKeys(KEY)
    blob = keys.seal(b"refresh-token-value", aad=b"row-1")
    assert b"refresh-token-value" not in blob
    assert keys.open(blob, aad=b"row-1") == b"refresh-token-value"
    assert keys.open(blob, aad=b"row-2") is None  # bound to its row
    assert keys.open(blob[:-1] + bytes([blob[-1] ^ 1]), aad=b"row-1") is None
    assert keys.open(b"short", aad=b"row-1") is None
    assert SessionKeys("another-key-another-key-another-key!").open(blob, aad=b"row-1") is None


def test_seal_uses_a_fresh_nonce():
    keys = SessionKeys(KEY)
    assert keys.seal(b"x", aad=b"a") != keys.seal(b"x", aad=b"a")


def test_csrf_token_is_bound_to_the_session_and_the_key():
    keys = SessionKeys(KEY)
    token = keys.csrf_token("session-a")
    assert token == keys.csrf_token("session-a")
    assert token != keys.csrf_token("session-b")
    assert token != SessionKeys("another-key-another-key-another-key!").csrf_token("session-a")
    assert len(base64.urlsafe_b64decode(token + "=")) == 32


def test_session_ids_are_stored_hashed():
    assert session_id_hash("abc") == hashlib.sha256(b"abc").hexdigest()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "/"),
        ("", "/"),
        ("/projects/1?tab=x", "/projects/1?tab=x"),
        ("//evil.example", "/"),
        ("/\\evil.example", "/"),
        ("https://evil.example", "/"),
        ("javascript:alert(1)", "/"),
        ("/a\r\nSet-Cookie: x=y", "/"),
        ("/" + "a" * 3000, "/"),
    ],
)
def test_return_to_is_a_local_path_only(value, expected):
    assert safe_return_to(value) == expected


@pytest.mark.parametrize(
    ("origin", "fetch_site", "ok"),
    [
        ("https://bom.corp.test", None, True),
        (None, None, True),  # not a browser: the CSRF token still decides
        (None, "same-origin", True),
        (None, "cross-site", False),
        ("https://evil.example", None, False),
        ("null", None, False),
        ("http://bom.corp.test", None, False),
    ],
)
def test_origin_check(origin, fetch_site, ok):
    assert check_origin(origin, fetch_site, allowed={"https://bom.corp.test"}) is ok


def _bff(**kw: Any) -> Settings:
    base: dict[str, Any] = {
        "environment": "test",
        "auth_mode": "oidc",
        "oidc_issuer": ISSUER,
        "oidc_client_id": "bom-web",
        "oidc_redirect_uri": "https://bom.corp.test/auth/callback",
        "auth_session": "bff",
        "session_key": KEY,
        "start_workers": False,
    }
    return Settings(**(base | kw))


def test_default_is_the_spa_mode():
    s = Settings(environment="test")
    assert s.auth_session == "spa"
    assert s.session_key is None


def test_bff_settings_defaults():
    s = _bff()
    assert (s.session_idle_s, s.session_absolute_s) == (1800, 8 * 3600)
    assert "session_key" not in repr(s)  # a secret never shows up in a repr


@pytest.mark.parametrize(
    ("override", "needle"),
    [
        ({"session_key": None}, "BOMAGENT_SESSION_KEY"),
        ({"session_key": "short"}, "BOMAGENT_SESSION_KEY"),
        ({"oidc_client_id": None}, "BOMAGENT_OIDC_CLIENT_ID"),
        ({"oidc_issuer": ""}, "BOMAGENT_OIDC_ISSUER"),
        ({"auth_mode": "local"}, "BOMAGENT_AUTH_MODE"),
        ({"supabase_url": "https://abcdefghijklmnop.supabase.co"}, "SUPABASE"),
        ({"oidc_userinfo_url": "https://idp.example.test/userinfo"}, "USERINFO"),
        ({"session_absolute_s": 60, "session_idle_s": 120}, "BOMAGENT_SESSION_IDLE_S"),
    ],
)
def test_bff_settings_are_validated_without_echoing_the_key(override, needle):
    with pytest.raises(ValidationError, match=needle) as excinfo:
        _bff(**override)
    assert KEY not in str(excinfo.value)


def test_session_key_can_come_from_a_file(tmp_path, monkeypatch):
    path = tmp_path / "session_key"
    path.write_text(KEY + "\n")
    monkeypatch.setenv("BOMAGENT_SESSION_KEY_FILE", str(path))
    monkeypatch.setenv("BOMAGENT_AUTH_SESSION", "bff")
    monkeypatch.setenv("BOMAGENT_AUTH_MODE", "oidc")
    monkeypatch.setenv("BOMAGENT_OIDC_ISSUER", ISSUER)
    monkeypatch.setenv("BOMAGENT_OIDC_CLIENT_ID", "bom-web")
    s = Settings(environment="test", start_workers=False)
    assert s.session_key == KEY


def test_outside_local_the_redirect_uri_is_required_for_bff():
    with pytest.raises(ValidationError, match="BOMAGENT_OIDC_REDIRECT_URI"):
        _bff(environment="dev", oidc_redirect_uri=None, oidc_jwks_url=f"{ISSUER}/certs")


# ---------------------------------------------------------------- provider discovery


def _provider(handler: Any, **kw: Any) -> Provider:
    base: dict[str, Any] = {
        "issuer": ISSUER,
        "client_id": "bom-web",
        "client_secret": None,
        "redirect_uri": None,
        "scopes": "openid",
        "local_only_hosts": None,
        "transport": httpx.MockTransport(handler),
    }
    return Provider(**(base | kw))


def _discovery(**overrides: Any) -> Any:
    doc = {
        "issuer": ISSUER,
        "authorization_endpoint": f"{ISSUER}/authorize",
        "token_endpoint": f"{ISSUER}/token",
    } | overrides

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={k: v for k, v in doc.items() if v is not ...})

    return handler


async def test_discovery_without_an_end_session_endpoint_is_fine():
    ep = await _provider(_discovery()).endpoints()
    assert ep.end_session is None
    assert ep.token == f"{ISSUER}/token"


async def test_discovery_is_cached_after_the_first_fetch():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return _discovery()(request)

    provider = _provider(handler)
    await provider.endpoints()
    await provider.endpoints()
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("overrides", "error", "needle"),
    [
        ({"token_endpoint": ...}, TypeError, "no token"),
        ({"authorization_endpoint": 42}, TypeError, "no authorization"),
        ({"token_endpoint": "http://idp.example.test/token"}, ValueError, "must use https"),
        ({"issuer": "https://other-idp.example.test"}, ValueError, "does not match"),
        ({"end_session_endpoint": "http://idp.example.test/logout"}, ValueError, "end_session"),
    ],
)
async def test_discovery_documents_that_are_unsafe_are_refused(overrides, error, needle):
    with pytest.raises(error, match=needle):
        await _provider(_discovery(**overrides)).endpoints()


async def test_discovery_accepts_the_issuer_with_a_trailing_slash():
    provider = _provider(_discovery(issuer=ISSUER + "/"))
    assert (await provider.endpoints()).authorization == f"{ISSUER}/authorize"


async def test_local_only_egress_refuses_endpoints_outside_the_network():
    with pytest.raises(ValueError, match="egress policy local-only"):
        await _provider(_discovery(), local_only_hosts=["10.0.0.5"]).endpoints()


async def test_discovery_http_error_is_not_swallowed():
    provider = _provider(lambda request: httpx.Response(500))
    with pytest.raises(httpx.HTTPStatusError):
        await provider.endpoints()


async def test_token_request_sends_the_client_secret_in_the_body_when_configured():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("openid-configuration"):
            return _discovery()(request)
        seen.append(request.content.decode())
        return httpx.Response(200, json={"id_token": "t"})

    body = await _provider(handler, client_secret="s3cret-value").token_request(
        {"grant_type": "authorization_code"}
    )
    assert body == {"id_token": "t"}
    assert "client_secret=s3cret-value" in seen[0]
    assert "client_id=bom-web" in seen[0]
    seen.clear()
    await _provider(handler).token_request({"grant_type": "authorization_code"})
    assert "client_secret" not in seen[0]  # a public client sends none


async def test_a_token_response_that_is_not_an_object_is_refused():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("openid-configuration"):
            return _discovery()(request)
        return httpx.Response(200, json=["not", "an", "object"])

    with pytest.raises(TypeError, match="not an object"):
        await _provider(handler).token_request({"grant_type": "refresh_token"})


# ---------------------------------------------------------------- small helpers


@pytest.mark.parametrize(
    ("resp", "dead"),
    [
        (httpx.Response(400, json={"error": "invalid_grant"}), True),
        (httpx.Response(400, json={"error": "invalid_client"}), False),
        (httpx.Response(400, content=b"<html>oops</html>"), False),  # unparsable: transient
        (httpx.Response(400, json=["invalid_grant"]), False),
        (httpx.Response(503, json={"error": "invalid_grant"}), False),  # only HTTP 400 counts
    ],
)
def test_only_a_400_invalid_grant_kills_the_refresh_token(resp, dead):
    assert bff._is_invalid_grant(resp) is dead


@pytest.mark.parametrize(
    ("expires_in", "window"),
    [(10, 60.0), (600, 600.0), (99999, 3600.0), (120.5, 120.5)],
)
def test_access_window_is_clamped(expires_in, window):
    assert bff._access_window(expires_in) == window


@pytest.mark.parametrize("junk", [None, "600", True, [], {}])
def test_access_window_falls_back_when_expires_in_is_unusable(junk):
    assert bff._access_window(junk) == 300.0


def test_id_exp_needs_a_numeric_exp():
    assert bff._id_exp({"exp": 1700000000}) == 1700000000.0
    for claims in ({}, {"exp": "soon"}, {"exp": True}, {"exp": None}):
        with pytest.raises(TypeError, match="exp"):
            bff._id_exp(claims)


# ---------------------------------------------------------------- BffSessions without a database


def _sessions(provider: Provider | None = None, verifier: Any = None) -> BffSessions:
    return BffSessions(
        store=None,  # type: ignore[arg-type]  # these paths never reach the store
        keys=SessionKeys(KEY),
        provider=provider or _provider(_discovery()),
        verifier_of=lambda: verifier,
        engine=None,  # type: ignore[arg-type]
        allowed_origins=set(),
    )


def _login_request(value: str | None) -> Any:
    return SimpleNamespace(cookies={} if value is None else {bff.LOGIN_COOKIE: value})


def _sealed_login(payload: Any, *, aad: bytes = b"login") -> str:
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return bff._b64(SessionKeys(KEY).seal(raw, aad=aad))


def _good_login(**kw: Any) -> dict[str, Any]:
    return {"s": "st", "n": "no", "v": "ve", "r": "/", "x": int(time.time()) + 60} | kw


def test_open_login_accepts_a_valid_sealed_cookie():
    data = _sessions()._open_login(_login_request(_sealed_login(_good_login())))
    assert data is not None
    assert data["s"] == "st"


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "A" * 1025,  # longer than any sealed login cookie
        "!!! not base64 !!!",
        _sealed_login(b"{not json"),  # authentic seal, garbage inside (ValueError path)
        _sealed_login(_good_login(), aad=b"other"),  # sealed for another purpose
        _sealed_login(["a", "list"]),
        _sealed_login(_good_login(s=1)),  # a field of the wrong type
        _sealed_login({k: v for k, v in _good_login().items() if k != "v"}),
        _sealed_login(_good_login(x="soon")),
        _sealed_login(_good_login(x=int(time.time()) - 5)),  # expired after the 10 minute TTL
    ],
)
def test_open_login_refuses_anything_that_is_not_a_fresh_login(value):
    assert _sessions()._open_login(_login_request(value)) is None


async def test_a_token_response_without_an_id_token_is_refused():
    sessions = _sessions()
    for tokens in ({}, {"id_token": ""}, {"id_token": 5}, {"access_token": "at"}):
        with pytest.raises(ValueError, match="no ID token"):
            await sessions._verify(tokens)


def _request_to(redirect: str | None = None) -> Any:
    return SimpleNamespace(base_url="https://bom.corp.test/")


async def test_end_session_url_is_built_from_the_provider_endpoint():
    provider = _provider(
        _discovery(end_session_endpoint=f"{ISSUER}/logout"),
        redirect_uri="https://bom.corp.test/auth/callback",
    )
    url = await _sessions(provider)._end_session_url(_request_to())
    assert url is not None
    assert url.startswith(f"{ISSUER}/logout?")
    assert "post_logout_redirect_uri=https%3A%2F%2Fbom.corp.test%2Flogin" in url
    assert "id_token_hint" not in url
    with_query = _provider(
        _discovery(end_session_endpoint=f"{ISSUER}/logout?tenant=a"),
        redirect_uri="https://bom.corp.test/auth/callback",
    )
    assert "logout?tenant=a&client_id=bom-web" in str(
        await _sessions(with_query)._end_session_url(_request_to())
    )


async def test_end_session_url_is_none_when_the_provider_has_none():
    assert await _sessions()._end_session_url(_request_to()) is None


async def test_end_session_url_is_none_when_discovery_fails():
    provider = _provider(lambda request: httpx.Response(500))
    assert await _sessions(provider)._end_session_url(_request_to()) is None

"""BFF session building blocks without a database (ADR-0027): sealing, CSRF, redirects."""

from __future__ import annotations

import base64
import hashlib
from typing import Any

import pytest
from pydantic import ValidationError

from bomagent_allinone.app import Settings
from bomagent_allinone.bff import SessionKeys, check_origin, safe_return_to, session_id_hash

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

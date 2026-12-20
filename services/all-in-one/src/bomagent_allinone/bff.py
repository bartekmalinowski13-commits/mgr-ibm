"""Backend-for-frontend sign-in (``BOMAGENT_AUTH_SESSION=bff``, ADR-0027, audit T-32).

The server runs the OIDC authorization-code flow (PKCE, ``state``, ``nonce``) against the
configured provider and keeps the session itself; the browser only holds an opaque random
session id in a ``__Host-`` cookie (``Secure``, ``HttpOnly``, ``SameSite=Strict``, ``Path=/``,
no ``Domain``). No access, ID or refresh token ever reaches JavaScript, Web Storage or a
response body.

* ``GET /auth/login`` - starts the flow; the PKCE verifier, ``state`` and ``nonce`` travel in a
  short-lived sealed cookie (AES-GCM, key derived from ``BOMAGENT_SESSION_KEY``), nothing is
  stored server-side before the user came back.
* ``GET /auth/callback`` - checks ``state`` and the sealed cookie, exchanges the code, verifies
  the ID token (signature, issuer, audience, ``nonce``) with the API's own verifier, creates the
  session (a new id on every login; the previous session of the browser is revoked) and audits
  ``auth.login`` in every organisation the user belongs to.
* ``GET /auth/session`` - who is signed in, plus the CSRF token of this session.
* ``POST /auth/logout`` - revokes the session, clears the cookie, audits ``auth.logout``.

The session lives in ``app.auth_sessions`` (a platform table, no tenant data): the SHA-256 of
the id, the identity claims, the provider's refresh token encrypted with the session key, an
idle and an absolute expiry. When the ID token has expired the refresh token is used on the
server; a definitive refusal (``invalid_grant``) revokes the session, a transient failure
answers 503 and is retried by the next request.

Authentication of ``/v1`` requests plugs in through ``app.state.cookie_sessions``
(:class:`bomagent_api.auth.CookieSessions`): a request without an ``Authorization`` header is
authenticated by the cookie; state-changing methods additionally need ``X-CSRF-Token`` (an HMAC
of the session id, compared in constant time) and a matching ``Origin``. A bearer token (API
keys, CLI) always wins and is not subject to CSRF checks.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlencode, urlsplit

import httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from bomagent_api.auth import SESSION_COOKIE, Principal, TokenVerifier, memberships
from bomagent_common.audit import AuditEvent, emit_audit
from bomagent_common.db import platform_transaction, tenant_transaction
from bomagent_common.logging import get_logger
from bomagent_common.problems import ProblemError
from bomagent_common.tenancy import TenantContext
from bomagent_llm.eu_guard import is_private_endpoint

log = get_logger(__name__)

LOGIN_COOKIE = "__Host-bomagent_login"
CSRF_HEADER = "X-CSRF-Token"
LOGIN_TTL_S = 600
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
MAX_RETURN_TO = 2048
MAX_COOKIE_VALUE = 256
#: how often a session's ``last_seen_at`` is written (idle expiry has this much slack)
TOUCH_EVERY_S = 30
#: the ID token counts as expired this long before ``exp`` (clock skew between hosts)
EXPIRY_SKEW_S = 10
NO_STORE = {"Cache-Control": "no-store"}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def session_id_hash(session_id: str) -> str:
    """What is stored for a session id: a database dump never holds a usable cookie value."""
    return hashlib.sha256(session_id.encode()).hexdigest()


class SessionKeys:
    """Keys derived from ``BOMAGENT_SESSION_KEY``: AES-GCM sealing and CSRF tokens."""

    def __init__(self, secret: str) -> None:
        raw = secret.encode()
        self._seal = AESGCM(hmac.new(raw, b"bomagent-bff/seal/v1", hashlib.sha256).digest())
        self._csrf = hmac.new(raw, b"bomagent-bff/csrf/v1", hashlib.sha256).digest()

    def seal(self, plaintext: bytes, *, aad: bytes) -> bytes:
        """``nonce || ciphertext`` (random 96-bit nonce); ``aad`` binds it to its row."""
        nonce = os.urandom(12)
        return nonce + self._seal.encrypt(nonce, plaintext, aad)

    def open(self, blob: bytes, *, aad: bytes) -> bytes | None:
        """The plaintext, ``None`` for anything that is not a valid seal of this key and ``aad``."""
        if len(blob) < 12 + 16:
            return None
        try:
            return self._seal.decrypt(blob[:12], blob[12:], aad)
        except InvalidTag:
            return None

    def csrf_token(self, session_id: str) -> str:
        return _b64(hmac.new(self._csrf, session_id.encode(), hashlib.sha256).digest())


def safe_return_to(value: str | None) -> str:
    """A same-site path to go back to after sign-in; anything else (absolute URLs, ``//host``,
    backslashes, control characters, very long values) becomes ``/``."""
    if (
        not value
        or len(value) > MAX_RETURN_TO
        or not value.startswith("/")
        or value.startswith(("//", "/\\"))
        or any(ord(c) < 0x20 or c == "\\" or ord(c) == 0x7F for c in value)
    ):
        return "/"
    return value


def check_origin(origin: str | None, fetch_site: str | None, *, allowed: set[str]) -> bool:
    """Whether a state-changing request comes from the application's own origin.

    ``Origin`` (sent by browsers on cross-origin and on POST requests) must be one of
    ``allowed``; without it ``Sec-Fetch-Site`` must not say cross-site. Neither header means
    the caller is no browser (the CSRF token still has to match)."""
    if origin is not None:
        return origin in allowed
    return fetch_site in (None, "same-origin", "none")


@dataclass(frozen=True)
class SessionRow:
    id_hash: str
    principal: Principal
    refresh_token_enc: bytes | None
    id_expired: bool


SameSite = Literal["lax", "strict"]


def _set_cookie(
    response: Response, name: str, value: str, *, max_age: int, same_site: SameSite
) -> None:
    # ``__Host-`` requires Secure, Path=/ and no Domain; browsers enforce it
    response.set_cookie(
        name, value, max_age=max_age, path="/", secure=True, httponly=True, samesite=same_site
    )


def _clear_cookie(response: Response, name: str, *, same_site: SameSite) -> None:
    response.delete_cookie(name, path="/", secure=True, httponly=True, samesite=same_site)


@dataclass(frozen=True)
class Endpoints:
    authorization: str
    token: str
    end_session: str | None


class Provider:
    """The OIDC provider as seen by the server: discovery and the token endpoint."""

    def __init__(
        self,
        *,
        issuer: str,
        client_id: str,
        client_secret: str | None,
        redirect_uri: str | None,
        scopes: str,
        local_only_hosts: list[str] | None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.issuer = issuer.rstrip("/")
        self.client_id = client_id
        self._client_secret = client_secret
        self.redirect_uri = redirect_uri
        self.scopes = scopes
        self._local_only_hosts = local_only_hosts
        self._transport = transport
        self._endpoints: Endpoints | None = None

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self._transport, timeout=10.0, follow_redirects=False)

    def _checked(self, url: Any, name: str) -> str:
        if not isinstance(url, str):
            raise TypeError(f"discovery document has no {name}")
        if not (url.startswith("https://") or is_private_endpoint(url)):
            raise ValueError(f"discovery {name} must use https")
        if self._local_only_hosts is not None and not is_private_endpoint(
            url, self._local_only_hosts
        ):
            raise ValueError(f"discovery {name} is outside the network (egress policy local-only)")
        return url

    async def endpoints(self) -> Endpoints:
        if self._endpoints is None:
            async with self._client() as client:
                resp = await client.get(f"{self.issuer}/.well-known/openid-configuration")
            resp.raise_for_status()
            doc = resp.json()
            if doc.get("issuer") != self.issuer and doc.get("issuer") != self.issuer + "/":
                raise ValueError("discovery issuer does not match the configured issuer")
            end = doc.get("end_session_endpoint")
            self._endpoints = Endpoints(
                authorization=self._checked(doc.get("authorization_endpoint"), "authorization"),
                token=self._checked(doc.get("token_endpoint"), "token"),
                end_session=self._checked(end, "end_session") if end else None,
            )
        return self._endpoints

    async def token_request(self, form: Mapping[str, str]) -> dict[str, Any]:
        """POST to the token endpoint; the client secret (confidential client) goes in the body."""
        data = {**form, "client_id": self.client_id}
        if self._client_secret:
            data["client_secret"] = self._client_secret
        async with self._client() as client:
            resp = await client.post((await self.endpoints()).token, data=data)
        resp.raise_for_status()
        body = resp.json()
        if not isinstance(body, dict):
            raise TypeError("token response is not an object")
        return body


class SessionStore:
    """``app.auth_sessions`` through the platform role (the app role has no privilege)."""

    def __init__(
        self, engine: AsyncEngine, keys: SessionKeys, *, idle_s: int, absolute_s: int
    ) -> None:
        self._engine, self._keys = engine, keys
        self.idle_s, self.absolute_s = idle_s, absolute_s

    async def create(self, principal: Principal, refresh_token: str | None, id_exp: float) -> str:
        session_id = secrets.token_urlsafe(32)  # 256 bits
        id_hash = session_id_hash(session_id)
        enc = (
            self._keys.seal(refresh_token.encode(), aad=id_hash.encode()) if refresh_token else None
        )
        # without a refresh token the session cannot outlive the ID token it was built from
        lifetime = (
            self.absolute_s if enc else min(self.absolute_s, max(1, int(id_exp - time.time())))
        )
        async with platform_transaction(self._engine) as conn:
            await conn.execute(
                text(
                    "DELETE FROM app.auth_sessions WHERE expires_at < now() - interval '1 day'"
                    " OR revoked_at < now() - interval '1 day'"
                )
            )
            await conn.execute(
                text(
                    "INSERT INTO app.auth_sessions (id_hash, sub, email, name, email_verified,"
                    " auth_time, identity_provider, mfa, refresh_token_enc, id_expires_at,"
                    " expires_at) VALUES (:h, :sub, :email, :name, :ev, :at, :idp, :mfa, :enc,"
                    " to_timestamp(:exp), now() + make_interval(secs => :life))"
                ),
                {
                    "h": id_hash,
                    "sub": principal.sub,
                    "email": principal.email,
                    "name": principal.name,
                    "ev": principal.email_verified,
                    "at": principal.auth_time,
                    "idp": principal.identity_provider,
                    "mfa": principal.mfa,
                    "enc": enc,
                    "exp": id_exp,
                    "life": lifetime,
                },
            )
        return session_id

    async def load(self, session_id: str) -> SessionRow | None:
        """The live session (not revoked, within both expiries), touched at most every
        ``TOUCH_EVERY_S`` seconds."""
        id_hash = session_id_hash(session_id)
        async with platform_transaction(self._engine) as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT sub, email, name, email_verified, auth_time, identity_provider,"
                        " mfa, refresh_token_enc,"
                        " id_expires_at <= now() + make_interval(secs => :skew) AS id_expired"
                        " FROM app.auth_sessions WHERE id_hash = :h AND revoked_at IS NULL"
                        " AND expires_at > now()"
                        " AND last_seen_at > now() - make_interval(secs => :idle)"
                    ),
                    {"h": id_hash, "idle": self.idle_s, "skew": EXPIRY_SKEW_S},
                )
            ).first()
            if row is None:
                return None
            await conn.execute(
                text(
                    "UPDATE app.auth_sessions SET last_seen_at = now() WHERE id_hash = :h"
                    " AND last_seen_at < now() - make_interval(secs => :every)"
                ),
                {"h": id_hash, "every": TOUCH_EVERY_S},
            )
        return SessionRow(
            id_hash=id_hash,
            principal=Principal(
                sub=row.sub,
                email=row.email,
                name=row.name,
                email_verified=row.email_verified,
                auth_time=row.auth_time,
                identity_provider=row.identity_provider,
                mfa=row.mfa,
            ),
            refresh_token_enc=bytes(row.refresh_token_enc) if row.refresh_token_enc else None,
            id_expired=bool(row.id_expired),
        )

    async def renew(
        self, row: SessionRow, principal: Principal, refresh_token: str | None, id_exp: float
    ) -> None:
        enc = (
            self._keys.seal(refresh_token.encode(), aad=row.id_hash.encode())
            if refresh_token
            else row.refresh_token_enc
        )
        async with platform_transaction(self._engine) as conn:
            await conn.execute(
                text(
                    "UPDATE app.auth_sessions SET email = :email, name = :name,"
                    " email_verified = :ev, auth_time = :at, identity_provider = :idp,"
                    " mfa = :mfa, refresh_token_enc = :enc, id_expires_at = to_timestamp(:exp)"
                    " WHERE id_hash = :h AND revoked_at IS NULL"
                ),
                {
                    "h": row.id_hash,
                    "email": principal.email,
                    "name": principal.name,
                    "ev": principal.email_verified,
                    "at": principal.auth_time,
                    "idp": principal.identity_provider,
                    "mfa": principal.mfa,
                    "enc": enc,
                    "exp": id_exp,
                },
            )

    async def revoke(self, session_id: str) -> bool:
        async with platform_transaction(self._engine) as conn:
            done = await conn.execute(
                text(
                    "UPDATE app.auth_sessions SET revoked_at = now(), refresh_token_enc = NULL"
                    " WHERE id_hash = :h AND revoked_at IS NULL"
                ),
                {"h": session_id_hash(session_id)},
            )
        return bool(done.rowcount)


def _cookie_value(request: Request, name: str) -> str | None:
    value = request.cookies.get(name)
    return value if value and len(value) <= MAX_COOKIE_VALUE else None


def _is_invalid_grant(resp: httpx.Response) -> bool:
    """RFC 6749 5.2: the one answer that says the refresh token is dead (HTTP 400)."""
    if resp.status_code != 400:
        return False
    try:
        body = resp.json()
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("error") == "invalid_grant"


def _access_window(expires_in: object) -> float:
    """Seconds to trust the session after a refresh without an ID token (60 s .. 1 h)."""
    if isinstance(expires_in, int | float) and not isinstance(expires_in, bool):
        return min(max(float(expires_in), 60.0), 3600.0)
    return 300.0


def _id_exp(claims: Mapping[str, Any]) -> float:
    exp = claims.get("exp")
    if isinstance(exp, bool) or not isinstance(exp, int | float):
        raise TypeError("ID token has no usable exp")
    return float(exp)


class BffSessions:
    """The sign-in routes' logic and the ``CookieSessions`` hook of the API's auth dependency."""

    def __init__(
        self,
        *,
        store: SessionStore,
        keys: SessionKeys,
        provider: Provider,
        verifier_of: Any,
        engine: AsyncEngine,
        allowed_origins: set[str],
    ) -> None:
        self.store, self.keys, self.provider = store, keys, provider
        self._verifier_of = verifier_of
        self._engine = engine
        self.allowed_origins = allowed_origins
        self._locks: dict[str, tuple[asyncio.Lock, int]] = {}  # lock, users (holder + waiters)

    # -------------------------------------------------- CookieSessions (API auth hook)

    async def principal(self, request: Request) -> Principal | None:
        session_id = _cookie_value(request, SESSION_COOKIE)
        if session_id is None:
            return None
        row = await self.store.load(session_id)
        if row is None:
            return None
        if request.method not in SAFE_METHODS:
            self.check_csrf(request, session_id)
        if row.id_expired:
            refreshed = await self._refresh(session_id, row)
            return refreshed.principal if refreshed else None
        return row.principal

    def check_csrf(self, request: Request, session_id: str) -> None:
        """403 ``csrf-failed`` unless the origin and the ``X-CSRF-Token`` header are right."""
        problem = ProblemError(
            403, "Forbidden", "the request failed the CSRF check", slug="csrf-failed"
        )
        own = {f"{request.url.scheme}://{request.url.netloc}"}
        if not check_origin(
            request.headers.get("origin"),
            request.headers.get("sec-fetch-site"),
            allowed=self.allowed_origins or own,
        ):
            raise problem
        given = request.headers.get(CSRF_HEADER, "")
        if not hmac.compare_digest(given.encode(), self.keys.csrf_token(session_id).encode()):
            raise problem

    def _acquire(self, key: str) -> asyncio.Lock:
        lock, users = self._locks.get(key) or (asyncio.Lock(), 0)
        self._locks[key] = (lock, users + 1)
        return lock

    def _release(self, key: str) -> None:
        lock, users = self._locks[key]
        if users <= 1:
            del self._locks[key]  # nobody holds or waits for this lock any more
        else:
            self._locks[key] = (lock, users - 1)

    async def _refresh(self, session_id: str, row: SessionRow) -> SessionRow | None:  # noqa: PLR0911 - one exit per outcome
        """Swap the refresh token for a new ID token on the server.

        Only a definitive answer of the provider ends the session (``invalid_grant``, an ID token
        that fails verification, another user). A transient failure (network error, timeout, 5xx,
        unparsable answer) keeps the session and answers this request with 503
        ``idp-unavailable``; the next request retries, bounded by the session's absolute expiry.
        503 and not 401: the SPA signs the user out on 401 only.
        """
        lock = self._acquire(row.id_hash)
        try:
            async with lock:
                current = await self.store.load(session_id)  # another request may have done it
                if current is None:
                    return None
                if not current.id_expired:
                    return current
                refresh = (
                    self.keys.open(current.refresh_token_enc, aad=current.id_hash.encode())
                    if current.refresh_token_enc
                    else None
                )
                if refresh is None:
                    await self.store.revoke(session_id)
                    return None
                try:
                    tokens = await self.provider.token_request(
                        {"grant_type": "refresh_token", "refresh_token": refresh.decode()}
                    )
                except httpx.HTTPStatusError as exc:
                    if _is_invalid_grant(exc.response):
                        log.info("bff_refresh_refused", status=exc.response.status_code)
                        await self.store.revoke(session_id)
                        return None
                    return self._refresh_unavailable(exc)
                except (httpx.HTTPError, ValueError, TypeError, OSError) as exc:
                    return self._refresh_unavailable(exc)
                new_refresh = tokens.get("refresh_token")
                try:
                    if tokens.get("id_token"):
                        principal, claims = await self._verify(tokens)
                        if principal.sub != current.principal.sub:
                            raise ValueError("refreshed ID token belongs to another user")  # noqa: TRY301 - caught by the fail-closed handler
                        id_exp = _id_exp(claims)
                    else:
                        # OIDC Core 12.2: the ID token of a refresh response is optional. Keep
                        # the identity of the session and extend the window briefly.
                        principal = current.principal
                        id_exp = time.time() + _access_window(tokens.get("expires_in"))
                    await self.store.renew(
                        current,
                        principal,
                        new_refresh if isinstance(new_refresh, str) and new_refresh else None,
                        id_exp,
                    )
                except ProblemError as exc:
                    if (
                        exc.problem.status == 503
                    ):  # e.g. the JWKS could not be fetched: not the token's fault
                        return self._refresh_unavailable(exc)
                    log.warning("bff_refresh_failed", error=type(exc).__name__)
                    await self.store.revoke(session_id)
                    return None
                except Exception as exc:  # a verified-bad answer: fail closed
                    log.warning("bff_refresh_failed", error=type(exc).__name__)
                    await self.store.revoke(session_id)
                    return None
                return SessionRow(current.id_hash, principal, current.refresh_token_enc, False)
        finally:
            self._release(row.id_hash)

    @staticmethod
    def _refresh_unavailable(exc: Exception) -> SessionRow:
        log.warning("bff_refresh_unavailable", error=type(exc).__name__)
        raise ProblemError(
            503,
            "Service Unavailable",
            "the identity provider could not be reached; try again",
            slug="idp-unavailable",
        ) from exc

    async def _verify(self, tokens: Mapping[str, Any]) -> tuple[Principal, Mapping[str, Any]]:
        id_token = tokens.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise ValueError("token response has no ID token")
        verifier: TokenVerifier = self._verifier_of()
        return await asyncio.to_thread(verifier.verify_claims, id_token)

    # -------------------------------------------------- sign-in

    def redirect_uri(self, request: Request) -> str:
        return self.provider.redirect_uri or f"{str(request.base_url).rstrip('/')}/auth/callback"

    async def login(self, request: Request) -> Response:
        try:
            endpoints = await self.provider.endpoints()
        except Exception as exc:
            log.warning("bff_discovery_failed", error=type(exc).__name__)
            raise ProblemError(
                502,
                "Bad Gateway",
                "the identity provider cannot be reached",
                slug="idp-unavailable",
            ) from exc
        verifier = secrets.token_urlsafe(48)
        state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        challenge = _b64(hashlib.sha256(verifier.encode()).digest())
        sealed = self.keys.seal(
            json.dumps(
                {
                    "s": state,
                    "n": nonce,
                    "v": verifier,
                    "r": safe_return_to(request.query_params.get("return_to")),
                    "x": int(time.time()) + LOGIN_TTL_S,
                }
            ).encode(),
            aad=b"login",
        )
        params = {
            "response_type": "code",
            "client_id": self.provider.client_id,
            "redirect_uri": self.redirect_uri(request),
            "scope": self.provider.scopes,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
            "state": state,
            "nonce": nonce,
        }
        response = Response(
            status_code=303,
            headers={"Location": f"{endpoints.authorization}?{urlencode(params)}", **NO_STORE},
        )
        _set_cookie(response, LOGIN_COOKIE, _b64(sealed), max_age=LOGIN_TTL_S, same_site="lax")
        return response

    def _failure(self, reason: str) -> Response:
        response = Response(
            status_code=303, headers={"Location": "/login?error=signin_failed", **NO_STORE}
        )
        _clear_cookie(response, LOGIN_COOKIE, same_site="lax")
        log.info("bff_login_refused", reason=reason)
        return response

    def _open_login(self, request: Request) -> dict[str, Any] | None:
        raw = request.cookies.get(LOGIN_COOKIE)
        if not raw or len(raw) > 1024:
            return None
        try:
            plain = self.keys.open(_unb64(raw), aad=b"login")
            data = json.loads(plain) if plain else None
        except ValueError:
            return None
        if not isinstance(data, dict) or not all(
            isinstance(data.get(k), str) for k in ("s", "n", "v", "r")
        ):
            return None
        if not isinstance(data.get("x"), int) or data["x"] < time.time():
            return None
        return data

    async def callback(self, request: Request) -> Response:
        login = self._open_login(request)
        params = request.query_params
        if login is None:
            return self._failure("no-login")
        if "error" in params:
            return self._failure("provider-error")
        iss = params.get("iss")  # RFC 9207: present only when the provider supports it
        if iss is not None and iss.rstrip("/") != self.provider.issuer:
            return self._failure("iss")
        code, state = params.get("code"), params.get("state", "")
        if not code or not hmac.compare_digest(state.encode(), login["s"].encode()):
            return self._failure("state")
        try:
            tokens = await self.provider.token_request(
                {
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": self.redirect_uri(request),
                    "code_verifier": login["v"],
                }
            )
            principal, claims = await self._verify(tokens)
            nonce = claims.get("nonce")
            if not isinstance(nonce, str) or not hmac.compare_digest(
                nonce.encode(), login["n"].encode()
            ):
                raise ValueError("nonce mismatch")  # noqa: TRY301 - caught by the broad fail-closed handler
            id_exp = _id_exp(claims)
        except Exception as exc:
            log.info("bff_login_failed", error=type(exc).__name__)
            return self._failure("token")
        refresh = tokens.get("refresh_token")
        previous = _cookie_value(request, SESSION_COOKIE)
        if previous:  # rotation: the browser's old session ends with this sign-in
            await self.store.revoke(previous)
        session_id = await self.store.create(
            principal, refresh if isinstance(refresh, str) and refresh else None, id_exp
        )
        await self._audit(request, principal, "auth.login", session_id)
        response = Response(status_code=303, headers={"Location": login["r"], **NO_STORE})
        _clear_cookie(response, LOGIN_COOKIE, same_site="lax")
        _set_cookie(
            response, SESSION_COOKIE, session_id, max_age=self.store.absolute_s, same_site="strict"
        )
        return response

    async def session_info(self, request: Request) -> Response:
        principal = await self.principal(request)
        session_id = _cookie_value(request, SESSION_COOKIE)
        if principal is None or session_id is None:
            raise ProblemError(401, "Unauthorized", "not signed in", slug="missing-token")
        return JSONResponse(
            {
                "sub": principal.sub,
                "email": principal.email,
                "name": principal.name,
                "csrfToken": self.keys.csrf_token(session_id),
            },
            headers=NO_STORE,
        )

    async def logout(self, request: Request) -> Response:
        session_id = _cookie_value(request, SESSION_COOKIE)
        end_url: str | None = None
        if session_id is not None:
            row = await self.store.load(session_id)
            if row is not None:
                self.check_csrf(request, session_id)  # a forged logout does nothing
                await self.store.revoke(session_id)
                await self._audit(request, row.principal, "auth.logout", session_id)
                end_url = await self._end_session_url(request)
        response = JSONResponse({"endSessionUrl": end_url}, headers=NO_STORE)
        _clear_cookie(response, SESSION_COOKIE, same_site="strict")
        return response

    async def _end_session_url(self, request: Request) -> str | None:
        try:
            end = (await self.provider.endpoints()).end_session
        except Exception:
            return None
        if not end:
            return None
        origin = urlsplit(self.redirect_uri(request))
        params = {
            "client_id": self.provider.client_id,
            "post_logout_redirect_uri": f"{origin.scheme}://{origin.netloc}/login",
        }
        return f"{end}{'&' if '?' in end else '?'}{urlencode(params)}"

    async def _audit(
        self, request: Request, principal: Principal, action: str, session_id: str
    ) -> None:
        """One audit event per organisation of the user (the audit chain is per tenant);
        a failing audit must not block signing in or out, but is logged."""
        try:
            rows = await memberships(request, principal)
            for member in rows:
                if member["status"] != "active":
                    continue
                ctx = TenantContext(
                    tenant_id=member["tenant_id"],
                    actor_id=principal.sub,
                    actor_type="user",
                    roles=frozenset(member["roles"]),
                    request_id=request.headers.get("x-request-id"),
                )
                async with tenant_transaction(self._engine, ctx.tenant_id) as conn:
                    await emit_audit(
                        conn,
                        AuditEvent(
                            action=action,
                            object_type="session",
                            object_id=session_id_hash(session_id)[:16],
                        ),
                        ctx,
                    )
        except Exception as exc:
            log.error("bff_audit_failed", action=action, error=type(exc).__name__)  # noqa: TRY400 - no traceback: it could carry data


def install_bff(
    app: FastAPI,
    *,
    settings: Any,
    transport: httpx.AsyncBaseTransport | None = None,
) -> BffSessions:
    """Wire the sign-in routes and the cookie authentication into ``app``. Called before the
    SPA catch-all is registered, so ``/auth/*`` is never answered with ``index.html``."""
    keys = SessionKeys(settings.session_key)
    redirect = settings.oidc_redirect_uri
    origins = {f"{p.scheme}://{p.netloc}" for p in [urlsplit(redirect)] if redirect}
    provider = Provider(
        issuer=settings.oidc_issuer,
        client_id=settings.oidc_client_id,
        client_secret=settings.oidc_client_secret,
        redirect_uri=redirect,
        scopes=settings.oidc_scopes,
        local_only_hosts=settings.egress_hosts if settings.egress_policy == "local-only" else None,
        transport=transport,
    )
    sessions = BffSessions(
        store=SessionStore(
            app.state.platform_engine,
            keys,
            idle_s=settings.session_idle_s,
            absolute_s=settings.session_absolute_s,
        ),
        keys=keys,
        provider=provider,
        verifier_of=lambda: app.state.verifier,
        engine=app.state.engine,
        allowed_origins=origins,
    )
    router = APIRouter(prefix="/auth", include_in_schema=False)

    @router.get("/login")
    async def login(request: Request) -> Response:
        return await sessions.login(request)

    @router.get("/callback")
    async def callback(request: Request) -> Response:
        return await sessions.callback(request)

    @router.get("/session")
    async def session(request: Request) -> Response:
        return await sessions.session_info(request)

    @router.post("/logout")
    async def logout(request: Request) -> Response:
        return await sessions.logout(request)

    app.include_router(router)
    app.state.cookie_sessions = sessions
    return sessions


__all__ = ["BffSessions", "SessionKeys", "install_bff", "safe_return_to", "session_id_hash"]

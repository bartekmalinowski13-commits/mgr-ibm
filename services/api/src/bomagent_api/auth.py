"""Authentication (ADR-0005): the API depends only on OIDC - a signed JWT from the IdP
(Amazon Cognito in AWS; Supabase Auth in the Supabase pilot - asymmetric JWKS keys, claims
under ``user_metadata`` selected by the ``oidc_*_claim`` settings). Locally and in tests a
built-in mock IdP signs tokens with an ephemeral key; it is refused in any other
environment.

The active organisation comes from the ``X-Org-Id`` header and is checked against the
user's memberships in the database (roles come from the database, never from the
token), then becomes the request's ``TenantContext``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Protocol

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, Header, Request
from jwt import PyJWKClient
from jwt.exceptions import PyJWKClientConnectionError
from sqlalchemy import text

from bomagent_api.sso import join_on_first_sign_in, require_sso_if_enforced
from bomagent_common.db import tenant_transaction, user_transaction
from bomagent_common.problems import ProblemError
from bomagent_common.tenancy import TenantContext, tenant_scope

ALGORITHMS = ("RS256",)  # Cognito
#: JWS algorithms verified with a public key; HS* (shared secret) and ``none`` never
ASYMMETRIC_ALGORITHMS = frozenset(
    {"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"}
)
API_KEY_PREFIX = "bomk_"
#: cookie of the server-side browser session (BFF mode, ADR-0027); ``__Host-``: Secure, Path=/
SESSION_COOKIE = "__Host-bomagent_session"
LOCAL_ISSUER = "https://local-idp.bomagent.invalid"


@dataclass(frozen=True)
class Principal:
    sub: str
    email: str
    name: str
    email_verified: bool = False
    #: ``auth_time`` claim (epoch seconds of the original sign-in at the IdP), when present
    auth_time: int | None = None
    #: Cognito federation: the identity provider the user signed in through
    identity_provider: str | None = None
    #: the token proves a second factor (SEC-06): ``aal`` >= aal2 or an ``amr`` value from
    #: the configured set, read from top-level (IdP-signed) claims only
    mfa: bool = False


#: authentication assurance levels that mean "two factors" (Supabase ``aal2``; NIST ``aal3``)
MFA_AAL_VALUES = frozenset({"aal2", "aal3"})
#: default RFC 8176 ``amr`` values accepted as multi-factor. ``otp`` alone is NOT in it:
#: Supabase uses it for e-mail one-time codes, which are a single factor.
DEFAULT_MFA_AMR_VALUES: tuple[str, ...] = ("mfa",)


def mfa_from_claims(
    claims: Mapping[str, Any], amr_values: Sequence[str] = DEFAULT_MFA_AMR_VALUES
) -> bool:
    """Whether the (already signature-verified) claims prove a second factor.

    Supabase: top-level ``aal`` is ``aal2`` after a TOTP/phone/WebAuthn challenge (its ``amr``
    is a list of ``{method, timestamp}`` objects and is not trusted on its own, because
    ``otp`` there can mean an e-mail code). Cognito / generic OIDC: ``amr`` as a list of
    RFC 8176 strings (``mfa``, ...; Cognito needs a pre-token-generation trigger to add it).
    Only top-level claims are read - ``user_metadata`` is editable by the user and ignored.
    Anything absent or of an unexpected shape is "no MFA" (fail closed).
    """
    aal = claims.get("aal")
    if isinstance(aal, str) and aal in MFA_AAL_VALUES:
        return True
    amr = claims.get("amr")
    if isinstance(amr, list):
        return any(isinstance(v, str) and v in amr_values for v in amr)
    return False


def claim(claims: Mapping[str, Any], path: str) -> Any:
    """Value at a dotted ``path`` (``user_metadata.full_name``), ``None`` when absent."""
    value: Any = claims
    for part in path.split("."):
        if not isinstance(value, Mapping) or part not in value:
            return None
        value = value[part]
    return value


def check_algorithms(algorithms: Sequence[str]) -> list[str]:
    """Only asymmetric JWS algorithms: tokens are verified with the IdP's public keys
    (JWKS), never with a shared secret (e.g. Supabase's legacy HS256 JWT secret)."""
    bad = [a for a in algorithms if a not in ASYMMETRIC_ALGORITHMS]
    if bad or not algorithms:
        raise ValueError(f"only asymmetric JWT algorithms are allowed, got {bad or 'none'}")
    return list(algorithms)


class TokenVerifier:
    """Validates signature, issuer, audience, expiry against ``jwks_url`` (or a fixed
    ``public_key``). Which claims carry the e-mail, its verification and the display name
    is configurable as dotted paths (Cognito: top-level; Supabase: ``user_metadata``)."""

    def __init__(
        self,
        issuer: str,
        audience: str,
        *,
        jwks_url: str | None = None,
        public_key: Any = None,
        algorithms: Sequence[str] = ALGORITHMS,
        email_claim: str = "email",
        email_verified_claim: str = "email_verified",
        name_claims: Sequence[str] = ("name",),
        mfa_amr_values: Sequence[str] = DEFAULT_MFA_AMR_VALUES,
    ) -> None:
        self.issuer, self.audience = issuer, audience
        self._jwk_client = PyJWKClient(jwks_url, cache_keys=True) if jwks_url else None
        self._public_key = public_key
        self.algorithms = check_algorithms(algorithms)
        self.email_claim = email_claim
        self.email_verified_claim = email_verified_claim
        self.name_claims = tuple(name_claims)
        self.mfa_amr_values = tuple(mfa_amr_values)

    @classmethod
    def from_settings(cls, settings: OidcSettings) -> TokenVerifier:
        return cls(
            settings.oidc_issuer,
            settings.oidc_audience,
            jwks_url=settings.oidc_jwks_url,
            algorithms=settings.oidc_algorithms,
            email_claim=settings.oidc_email_claim,
            email_verified_claim=settings.oidc_email_verified_claim,
            name_claims=settings.oidc_name_claims,
            mfa_amr_values=settings.oidc_mfa_amr_values,
        )

    def verify(self, token: str) -> Principal:
        return self.verify_claims(token)[0]

    def verify_claims(self, token: str) -> tuple[Principal, Mapping[str, Any]]:
        """:meth:`verify`, plus the verified claims (the BFF sign-in checks ``nonce`` and
        ``exp`` of the ID token it received)."""
        try:
            key = (
                self._jwk_client.get_signing_key_from_jwt(token).key
                if self._jwk_client
                else self._public_key
            )
            claims = jwt.decode(
                token,
                key,
                algorithms=self.algorithms,
                audience=self.audience,
                issuer=self.issuer,
                options={"require": ["exp", "sub", "iss"]},
            )
        except PyJWKClientConnectionError as exc:  # keys not fetchable: not the token's fault
            raise ProblemError(
                503,
                "Service Unavailable",
                "the identity provider's keys could not be fetched; try again",
                slug="idp-unavailable",
            ) from exc
        except jwt.PyJWTError as exc:
            raise ProblemError(
                401, "Unauthorized", "invalid or expired token", slug="invalid-token"
            ) from exc
        names = (claim(claims, path) for path in self.name_claims)
        email = claim(claims, self.email_claim)
        principal = Principal(
            sub=str(claims["sub"]),
            email=str(email) if isinstance(email, str) else "",
            name=next((str(n) for n in names if isinstance(n, str) and n), ""),
            # OIDC: boolean; some IdPs (older Cognito) send the string "true"
            email_verified=claim(claims, self.email_verified_claim) in (True, "true"),
            auth_time=_auth_time(claims.get("auth_time")),
            identity_provider=_identity_provider(claims.get("identities")),
            mfa=mfa_from_claims(claims, self.mfa_amr_values),
        )
        return principal, claims


class OidcSettings(Protocol):
    oidc_issuer: str
    oidc_audience: str
    oidc_jwks_url: str | None
    oidc_algorithms: list[str]
    oidc_email_claim: str
    oidc_email_verified_claim: str
    oidc_name_claims: list[str]
    oidc_mfa_amr_values: list[str]


def _auth_time(value: Any) -> int | None:
    """``auth_time`` as epoch seconds; booleans, strings and negatives are not a time."""
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        return None
    return int(value)


def _identity_provider(identities: Any) -> str | None:
    """Provider name from Cognito's ``identities`` claim (list, or its JSON string)."""
    if isinstance(identities, str):
        try:
            identities = json.loads(identities)
        except ValueError:
            return None
    if isinstance(identities, list) and identities and isinstance(identities[0], dict):
        name = identities[0].get("providerName")
        return str(name) if name else None
    return None


class LocalIdp:
    """Mock identity provider for local development and tests only."""

    def __init__(self, audience: str) -> None:
        self._key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.verifier = TokenVerifier(LOCAL_ISSUER, audience, public_key=self._key.public_key())
        self.audience = audience

    def issue(
        self,
        sub: str,
        email: str,
        name: str = "",
        ttl_s: int = 3600,
        *,
        email_verified: bool = True,
        identity_provider: str | None = None,
        extra_claims: Mapping[str, Any] | None = None,
    ) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": LOCAL_ISSUER,
            "aud": self.audience,
            "sub": sub,
            "email": email,
            "name": name,
            "email_verified": email_verified,
            "auth_time": now,
            "iat": now,
            "exp": now + ttl_s,
        }
        if identity_provider:  # as Cognito sets it for federated users
            claims["identities"] = [{"providerName": identity_provider, "providerType": "SAML"}]
        claims.update(extra_claims or {})  # local/test: e.g. ``aal`` / ``amr`` shapes
        return jwt.encode(
            claims,
            self._key,
            algorithm="RS256",
        )


def _bearer(authorization: str | None) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise ProblemError(401, "Unauthorized", "missing bearer token", slug="missing-token")
    return authorization.split(" ", 1)[1].strip()


class CookieSessions(Protocol):
    """Server-side browser sessions (``BOMAGENT_AUTH_SESSION=bff``, ADR-0027).

    ``principal`` is called only for a request without an ``Authorization`` header. It returns
    the signed-in user, ``None`` when there is no valid session, and raises ``ProblemError``
    403 when a state-changing request fails the CSRF or origin check."""

    async def principal(self, request: Request) -> Principal | None: ...


async def _cookie_principal(request: Request, authorization: str | None) -> Principal | None:
    """The user of the session cookie; ``None`` when this request is not cookie-authenticated
    (an ``Authorization`` header always wins, so API keys and the CLI are unchanged)."""
    sessions: CookieSessions | None = getattr(request.app.state, "cookie_sessions", None)
    if sessions is None or authorization:
        return None
    principal = await sessions.principal(request)
    if principal is None:
        raise ProblemError(401, "Unauthorized", "missing bearer token", slug="missing-token")
    return principal


async def current_principal(
    request: Request, authorization: Annotated[str | None, Header()] = None
) -> Principal:
    cookie_user = await _cookie_principal(request, authorization)
    if cookie_user is not None:
        return cookie_user
    token = _bearer(authorization)
    if token.startswith(API_KEY_PREFIX):
        raise ProblemError(
            401, "Unauthorized", "this endpoint needs a user token", slug="user-token-required"
        )
    return await _verify_user(request, token)


async def _verify_user(request: Request, token: str) -> Principal:
    verifier: TokenVerifier = request.app.state.verifier
    if verifier._jwk_client is None:
        return verifier.verify(token)
    return await asyncio.to_thread(verifier.verify, token)  # JWKS fetch blocks


class UserInfo:
    """The identity provider's user endpoint (Supabase Auth ``GET /auth/v1/user``).

    Used where a verified e-mail matters and the token claim is editable by the user
    (Supabase ``user_metadata``): the provider itself says whether the address is confirmed.
    """

    def __init__(self, url: str, apikey: str | None) -> None:
        self.url, self.apikey = url, apikey

    async def fetch(self, token: str) -> dict[str, Any] | None:
        import httpx

        headers = {"Authorization": f"Bearer {token}"}
        if self.apikey:
            headers["apikey"] = self.apikey
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(self.url, headers=headers)
        if resp.status_code != 200:
            return None
        data = resp.json()
        return data if isinstance(data, dict) else None


async def require_verified_email(request: Request, principal: Principal) -> None:
    """403 ``email-not-verified`` unless the caller's e-mail is confirmed.

    With a user endpoint configured the token claim is ignored (it may be user-editable):
    the provider must report the same address with a confirmation time.
    """
    problem = ProblemError(
        403, "Forbidden", "a verified e-mail address is required", slug="email-not-verified"
    )
    if not principal.email:
        raise problem
    userinfo: UserInfo | None = getattr(request.app.state, "userinfo", None)
    if userinfo is None:
        if not principal.email_verified:
            raise problem
        return
    token = _bearer(request.headers.get("authorization"))
    try:
        user = await userinfo.fetch(token)
    except Exception as exc:  # provider unreachable: fail closed
        raise problem from exc
    if (
        not user
        or not user.get("email_confirmed_at")
        or str(user.get("email") or "").strip().lower() != principal.email.strip().lower()
    ):
        raise problem


async def memberships(request: Request, principal: Principal) -> list[dict[str, Any]]:
    if principal.identity_provider and principal.email:
        await join_on_first_sign_in(
            request.app.state.engine,
            principal.sub,
            principal.email,
            principal.name,
            principal.identity_provider,
        )
    async with user_transaction(request.app.state.engine, principal.sub) as conn:
        rows = await conn.execute(
            text("SELECT tenant_id, slug, name, roles, status FROM tenancy.memberships_of(:sub)"),
            {"sub": principal.sub},
        )
        return [dict(r._mapping) for r in rows]


def api_key_hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


async def api_key_context(request: Request, key: str) -> TenantContext:
    """Resolve an organisation API key. The lookup runs without tenant context; RLS
    (``api_key_lookup``) shows only the active key with this exact hash."""
    engine = request.app.state.engine
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.api_key_hash', :h, true)"), {"h": api_key_hash(key)}
        )
        row = (
            await conn.execute(text("SELECT id, tenant_id, roles FROM tenancy.api_keys"))
        ).first()
    if row is None:
        raise ProblemError(401, "Unauthorized", "invalid or expired token", slug="invalid-token")
    async with tenant_transaction(engine, row.tenant_id) as conn:
        await conn.execute(
            text(
                "UPDATE tenancy.api_keys SET last_used_at = now() WHERE id = :i AND"
                " (last_used_at IS NULL OR last_used_at < now() - interval '1 minute')"
            ),
            {"i": row.id},
        )
    return TenantContext(
        tenant_id=row.tenant_id,
        actor_id=f"apikey:{row.id}",
        actor_type="api_key",
        roles=frozenset(row.roles),
        request_id=request.headers.get("x-request-id"),
    )


async def still_authorized(request: Request, ctx: TenantContext) -> bool:
    """Re-check for long-lived responses (SSE): membership or key still active."""
    if ctx.actor_type == "api_key":
        engine = request.app.state.engine
        async with tenant_transaction(engine, ctx.tenant_id) as conn:
            active = await conn.execute(
                text(
                    "SELECT 1 FROM tenancy.api_keys WHERE id = :i AND revoked_at IS NULL"
                    " AND (expires_at IS NULL OR expires_at > now())"
                ),
                {"i": uuid.UUID(ctx.actor_id.removeprefix("apikey:"))},
            )
            return active.first() is not None
    principal = Principal(sub=ctx.actor_id, email="", name="")
    return any(
        m["tenant_id"] == ctx.tenant_id and m["status"] == "active"
        for m in await memberships(request, principal)
    )


async def org_context(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    x_org_id: Annotated[str | None, Header()] = None,
) -> Any:
    """Dependency: the active organisation as TenantContext. A user token needs
    ``X-Org-Id`` and a membership (403 otherwise); an API key is bound to its own
    organisation (``X-Org-Id`` optional, must match). In ``bff`` mode a request without
    ``Authorization`` is authenticated by the session cookie instead."""
    principal = await _cookie_principal(request, authorization)
    token = "" if principal is not None else _bearer(authorization)
    if token.startswith(API_KEY_PREFIX):
        key_ctx = await api_key_context(request, token)
        if x_org_id and x_org_id != str(key_ctx.tenant_id):
            raise ProblemError(
                403, "Forbidden", "not a member of this organisation", slug="not-a-member"
            )
        await _rate_limit(request, key_ctx)
        with tenant_scope(key_ctx):
            yield key_ctx
        return
    if principal is None:
        principal = await _verify_user(request, token)
    if not x_org_id:
        raise ProblemError(400, "Bad Request", "header X-Org-Id is required", slug="org-required")
    try:
        org_id = uuid.UUID(x_org_id)
    except ValueError as exc:
        raise ProblemError(
            400, "Bad Request", "X-Org-Id must be a UUID", slug="org-required"
        ) from exc
    member = next(
        (
            m
            for m in await memberships(request, principal)
            if m["tenant_id"] == org_id and m["status"] == "active"
        ),
        None,
    )
    if member is None:
        # same answer whether the org exists or not: no enumeration of organisations
        raise ProblemError(
            403, "Forbidden", "not a member of this organisation", slug="not-a-member"
        )
    await require_sso_if_enforced(
        request.app.state.engine,
        org_id,
        principal.sub,
        principal.email,
        principal.identity_provider,
        member["roles"],
        auth_time=principal.auth_time,
        max_auth_age_s=request.app.state.sso_max_auth_age_s,
    )
    ctx = TenantContext(
        tenant_id=org_id,
        actor_id=principal.sub,
        actor_type="user",
        roles=frozenset(member["roles"]),
        request_id=request.headers.get("x-request-id"),
        # SEC-06: ``None`` = step-up not enforced (default); otherwise whether the token
        # proves a second factor, which ``authz.require`` checks for sensitive actions
        mfa=principal.mfa if getattr(request.app.state, "mfa_enforced", False) else None,
    )
    await _rate_limit(request, ctx)
    with tenant_scope(ctx):
        yield ctx


async def _rate_limit(request: Request, ctx: TenantContext) -> None:
    from bomagent_api.plans import hit_rate_limit, plan_of

    async with tenant_transaction(request.app.state.engine, ctx.tenant_id) as conn:
        await hit_rate_limit(conn, ctx.actor_id, await plan_of(conn))


OrgContext = Annotated[TenantContext, Depends(org_context)]
CurrentPrincipal = Annotated[Principal, Depends(current_principal)]

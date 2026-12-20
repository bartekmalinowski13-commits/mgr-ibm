# ADR-0027: Backend-for-frontend session (HttpOnly cookie) instead of tokens in the browser

Status: Proposed · 2026-12-10 (audit finding ONP-05 / T-32; pending acceptance)

## Context
The SPA keeps the ID token, and in Supabase/OIDC mode the refresh token, in `sessionStorage`
(`apps/web/src/lib/session.tsx`). Any script running in the page (an XSS, a compromised dependency) can read
them, and a stolen refresh token outlives the tab. On-prem security reviews flag this, and the CSP still allows
`'unsafe-inline'` for styles. The API itself is bearer-only, so there was no cookie and no CSRF surface.

## Decision
An opt-in mode `BOMAGENT_AUTH_SESSION=bff` (default `spa`: today's behaviour, unchanged) in the all-in-one process:
- The server runs the OIDC authorization-code flow with PKCE, `state` and `nonce` (`/auth/login`, `/auth/callback`)
  against the configured generic OIDC provider; the ID token is verified with the API's own verifier.
- The browser gets only `__Host-bomagent_session`: a random 256-bit id (`secrets.token_urlsafe(32)`), `Secure`,
  `HttpOnly`, `SameSite=Strict`, `Path=/`, no `Domain`. The id is stored hashed (SHA-256) in the platform table
  `app.auth_sessions` with an idle (30 min) and an absolute (8 h) expiry; a new id is issued on every login and
  the old one revoked; logout revokes the row.
- The refresh token stays on the server, AES-GCM encrypted with a key derived from `BOMAGENT_SESSION_KEY`
  (`*_FILE` supported). When the ID token expires the server refreshes it; a failed refresh ends the session.
  Without a refresh token the session ends with the ID token.
- `/v1` accepts the cookie when no `Authorization` header is present. State-changing methods need `X-CSRF-Token`
  (HMAC of the session id, constant-time compare, delivered by `/auth/session`, kept in memory only) and an `Origin`
  equal to the application's origin; otherwise 403 `csrf-failed`. Bearer callers (API keys, CLI) are unchanged.
- The login state (verifier, state, nonce) travels in a short-lived sealed `SameSite=Lax` cookie, so nothing is
  stored before the user returns from the provider.
- Audit events `auth.login` / `auth.logout` are written in each organisation the user belongs to.
- CSP: scripts never allow `'unsafe-inline'`. The built SPA has no inline `<style>` or `style=` markup (React style
  props are CSSOM), but Radix dialog and menu inject a `<style>` element at run time (`react-remove-scroll-bar`).
  In bff mode the server therefore serves `index.html` per response with a nonce and `style-src 'self' 'nonce-...'`;
  the SPA passes the nonce to those libraries (`__webpack_nonce__`). The default `spa` mode keeps
  `'unsafe-inline'` for styles so nothing changes for existing installs.

## Consequences
- Tokens are never reachable from JavaScript; a stolen cookie is limited to `SameSite=Strict`, one browser,
  and revocable server-side. A database dump holds no usable cookie value and no readable refresh token.
- New moving parts: one platform table, a session key to generate and rotate (rotating it signs everyone out),
  the server needs outbound access to the provider's token endpoint (checked against the egress policy).
- Limits: generic OIDC only (no Supabase, no `BOMAGENT_OIDC_USERINFO_URL`); refresh is serialised per process, so
  replicas can race on a rotating refresh token (the loser is signed in again); the nonce-based style CSP is
  covered by header tests, not yet verified in a real browser.
- Known limitation: the session key has no key id, so rotating `BOMAGENT_SESSION_KEY` invalidates every existing
  session (stored refresh tokens and in-flight login cookies no longer open; users sign in again). Rotate in a
  quiet window; a key-id prefix with a previous-key fallback is a possible follow-up.
- Refresh failures: only a definitive provider answer (`invalid_grant`) revokes a session. Timeouts, network
  errors and 5xx keep it and answer the request with 503 `idp-unavailable` (the SPA signs out on 401 only); the
  next request retries until the absolute expiry. A refresh response without `id_token` (optional, OIDC Core 12.2)
  keeps the session's identity and extends it by `expires_in` (60 s to 1 h, default 5 min).
- A JWKS fetch failure while verifying a refreshed ID token is transient too (503, session kept); a token that
  fails verification (signature, `iss`, `aud`, `nonce`, another `sub`) revokes.
- Revocation latency: a user disabled at the provider keeps a session until the ID token (or, without one, the
  `expires_in` window of at most 1 h) runs out and the refresh is refused. A misconfigured client
  (`invalid_client`, not `invalid_grant`) is not treated as a dead refresh token: requests answer 503 until the
  session's absolute expiry.
- The `iss` authorization-response parameter (RFC 9207) is checked when the provider sends it.

## Alternatives considered
Keep tokens in memory only (lost on reload, still readable by XSS); a stateless encrypted cookie holding the
tokens (no revocation, large cookie); a separate BFF service (another deployable for a single-process install).

/**
 * Sign-in with OIDC: authorization code flow with PKCE for a public client (no secret in
 * the browser). Two shapes of the `oidc` config: a generic provider (`issuer`; endpoints
 * come from its discovery document: Entra ID, AD FS, Keycloak, Authentik, ...) and the
 * Amazon Cognito hosted login (`domain`, ADR-0005; kept for backward compatibility). The
 * ID token is sent to the API as the bearer token; the API verifies issuer, audience,
 * expiry and the verified e-mail. Locally `/config.json` is absent and the mock IdP is used.
 */
import type { BffConfig } from "./bff";
import type { Session } from "./session";

/** Generic OIDC provider (the server contract of the all-in-one `/config.json`). */
export type GenericOidcConfig = {
  mode: "oidc";
  issuer: string;
  clientId: string;
  redirectUri: string;
  scopes?: string;
  logoutUri?: string;
  domain?: never;
};

/** Amazon Cognito hosted login: no `issuer`, URLs are built from `domain`. */
export type CognitoOidcConfig = {
  mode: "oidc";
  domain: string;
  clientId: string;
  redirectUri: string;
  logoutUri?: string;
  issuer?: never;
  scopes?: never;
};

export type OidcConfig = GenericOidcConfig | CognitoOidcConfig;

export type AuthConfig =
  | { mode: "local" }
  | OidcConfig
  | BffConfig
  | { mode: "supabase"; url: string; anonKey: string; providers?: string[] };

const VERIFIER = "bomagent.pkce.verifier";
const STATE = "bomagent.pkce.state";
const NONCE = "bomagent.pkce.nonce";
const DEFAULT_SCOPES = "openid email profile";

type Endpoints = { authorization: string; token: string; endSession?: string };

/** What answers the runs: `demo` = the deterministic fake model (BOMs are illustrative). */
export type RuntimeInfo = {
  mode: "demo" | "live";
  llm?: string;
  embeddings?: string;
  /** false = the A/B variant choice is hidden and runs use variant B (on-prem bundle) */
  researchMode: boolean;
};

type DeploymentConfig = {
  auth?: AuthConfig;
  mode?: "demo" | "live";
  llm?: string;
  embeddings?: string;
  research_mode?: boolean;
};

export function parseRuntime(cfg: DeploymentConfig | undefined): RuntimeInfo {
  return {
    mode: cfg?.mode === "demo" ? "demo" : "live",
    llm: cfg?.llm,
    embeddings: cfg?.embeddings,
    researchMode: cfg?.research_mode !== false,
  };
}

let cached: Promise<DeploymentConfig | undefined> | undefined;

/** `/config.json` is written next to the SPA at deployment (no build-time secrets). */
function deploymentConfig(): Promise<DeploymentConfig | undefined> {
  cached ??= fetch("/config.json")
    .then(async (r) => (r.ok ? ((await r.json()) as DeploymentConfig) : undefined))
    .catch(() => undefined);
  // a transient failure must not hide the demo notice for the whole page lifetime
  void cached.then((cfg) => {
    if (cfg === undefined) cached = undefined;
  });
  return cached;
}

export function authConfig(): Promise<AuthConfig> {
  return deploymentConfig().then((cfg) => cfg?.auth ?? { mode: "local" as const });
}

export function runtimeInfo(): Promise<RuntimeInfo> {
  return deploymentConfig().then(parseRuntime);
}

function base64Url(bytes: Uint8Array): string {
  let s = "";
  for (const b of bytes) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function randomString(bytes = 32): string {
  return base64Url(crypto.getRandomValues(new Uint8Array(bytes)));
}

export async function pkceChallenge(verifier: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  return base64Url(new Uint8Array(digest));
}

export function authorizeUrl(
  cfg: OidcConfig,
  challenge: string,
  state: string,
  identityProvider?: string,
  nonce?: string,
  /** `authorization_endpoint` from discovery; required for a generic provider. */
  authorizationEndpoint?: string,
): string {
  const params = new URLSearchParams({
    response_type: "code",
    client_id: cfg.clientId,
    redirect_uri: cfg.redirectUri,
    scope: cfg.issuer !== undefined ? (cfg.scopes ?? DEFAULT_SCOPES) : DEFAULT_SCOPES,
    code_challenge_method: "S256",
    code_challenge: challenge,
    state,
  });
  // Cognito skips its own page and goes to the organisation's SAML / OIDC provider
  if (identityProvider && cfg.issuer === undefined)
    params.set("identity_provider", identityProvider);
  // binds the ID token to this browser session (token-injection defence)
  if (nonce) params.set("nonce", nonce);
  if (cfg.issuer !== undefined) {
    if (!authorizationEndpoint) throw new Error("authorization endpoint is unknown");
    return `${authorizationEndpoint}?${params}`;
  }
  return `${cfg.domain}/oauth2/authorize?${params}`;
}

function idTokenClaims(token: string): Record<string, unknown> {
  const part = token.split(".")[1] ?? "";
  const json = atob(
    part
      .replace(/-/g, "+")
      .replace(/_/g, "/")
      .padEnd(Math.ceil(part.length / 4) * 4, "="),
  );
  return JSON.parse(
    new TextDecoder().decode(Uint8Array.from(json, (c) => c.charCodeAt(0))),
  ) as Record<string, unknown>;
}

/** The `nonce` claim of an ID token ("" when absent). The API verifies the signature. */
export function idTokenNonce(token: string): string {
  const nonce = idTokenClaims(token).nonce;
  return typeof nonce === "string" ? nonce : "";
}

export function decodeIdToken(token: string): { sub: string; email: string; name: string } {
  const claims = idTokenClaims(token);
  return {
    sub: String(claims.sub ?? ""),
    email: String(claims.email ?? ""),
    name: String(claims.name ?? claims.given_name ?? ""),
  };
}

/** Too many requests from this address: sign-in must not silently skip single sign-on. */
export class RateLimitedError extends Error {
  constructor(readonly retryAfterS: number) {
    super("rate-limited");
  }
}

/** The domain after the last "@" when it looks like one; the address itself never leaves. */
export function emailDomain(email: string): string | undefined {
  const trimmed = email.trim();
  const domain = trimmed.slice(trimmed.lastIndexOf("@") + 1).toLowerCase();
  return trimmed.includes("@") && /^[a-z0-9-]+(\.[a-z0-9-]+)+$/.test(domain) ? domain : undefined;
}

/**
 * Identity provider of the e-mail's organisation, if it uses single sign-on. Only the domain
 * is sent (POST body, not the URL): the address stays in the browser.
 */
export async function discoverSso(email: string): Promise<string | undefined> {
  const domain = emailDomain(email);
  if (!domain) return undefined;
  const resp = await fetch("/v1/sso/discover", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ domain }),
  });
  if (resp.status === 429) {
    throw new RateLimitedError(Number(resp.headers.get("Retry-After")) || 60);
  }
  if (!resp.ok) return undefined;
  const body = (await resp.json()) as { sso: boolean; provider?: string | null };
  return body.sso && body.provider ? body.provider : undefined;
}

/** http is acceptable only for a local or private-network development provider. */
function isDevHost(hostname: string): boolean {
  const h = hostname.replace(/^\[|\]$/g, "").toLowerCase();
  if (h === "localhost" || h.endsWith(".localhost") || h === "::1") return true;
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(h);
  if (!m) return false;
  const [a, b] = [Number(m[1]), Number(m[2])];
  return a === 127 || a === 10 || (a === 192 && b === 168) || (a === 172 && b >= 16 && b <= 31);
}

/**
 * `devOrigin` is set only for an http development issuer: then every endpoint must live on
 * the issuer's own origin, so a discovery document cannot redirect the code elsewhere.
 */
function checkedEndpoint(value: unknown, name: string, devOrigin?: string): string {
  if (typeof value !== "string") throw new Error(`discovery document has no ${name}`);
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    throw new Error(`discovery document has an invalid ${name}`);
  }
  if (devOrigin !== undefined) {
    if (url.origin !== devOrigin) throw new Error(`discovery ${name} must be on the issuer origin`);
  } else if (url.protocol !== "https:") {
    throw new Error(`discovery ${name} must use https`);
  }
  return value;
}

const discoveryCache = new Map<string, Promise<Endpoints>>();

/** Test hook: forget discovered endpoints. */
export function resetDiscoveryCache(): void {
  discoveryCache.clear();
}

async function discover(issuer: string): Promise<Endpoints> {
  let issuerUrl: URL;
  try {
    issuerUrl = new URL(issuer);
  } catch {
    throw new Error("OIDC issuer is not a valid URL");
  }
  const allowHttp = issuerUrl.protocol === "http:" && isDevHost(issuerUrl.hostname);
  if (issuerUrl.protocol !== "https:" && !allowHttp) throw new Error("OIDC issuer must use https");
  const resp = await fetch(`${issuer.replace(/\/+$/, "")}/.well-known/openid-configuration`);
  if (!resp.ok) throw new Error(`OIDC discovery failed (${resp.status})`);
  const doc = (await resp.json()) as Record<string, unknown>;
  // OIDC Discovery 4.3: the document must name exactly the issuer it was fetched for
  if (doc.issuer !== issuer)
    throw new Error("discovery issuer does not match the configured issuer");
  const devOrigin = allowHttp ? issuerUrl.origin : undefined;
  const endSession = doc.end_session_endpoint;
  return {
    authorization: checkedEndpoint(doc.authorization_endpoint, "authorization_endpoint", devOrigin),
    token: checkedEndpoint(doc.token_endpoint, "token_endpoint", devOrigin),
    endSession:
      endSession === undefined
        ? undefined
        : checkedEndpoint(endSession, "end_session_endpoint", devOrigin),
  };
}

/** Endpoints of the provider, fetched once per issuer and cached in memory. */
function endpoints(cfg: OidcConfig): Promise<Endpoints> {
  if (cfg.issuer === undefined) {
    return Promise.resolve({
      authorization: `${cfg.domain}/oauth2/authorize`,
      token: `${cfg.domain}/oauth2/token`,
      endSession: undefined,
    });
  }
  let found = discoveryCache.get(cfg.issuer);
  if (!found) {
    found = discover(cfg.issuer);
    discoveryCache.set(cfg.issuer, found);
    // a failure must not be remembered: the provider may be back on the next attempt
    const issuer = cfg.issuer;
    const created = found;
    // evict only the entry this call created, never a newer one
    created.catch(() => {
      if (discoveryCache.get(issuer) === created) discoveryCache.delete(issuer);
    });
  }
  return found;
}

export async function startLogin(cfg: OidcConfig, identityProvider?: string): Promise<void> {
  const { authorization } = await endpoints(cfg);
  const verifier = randomString(48);
  const state = randomString(16);
  const nonce = randomString(16);
  sessionStorage.setItem(VERIFIER, verifier);
  sessionStorage.setItem(STATE, state);
  sessionStorage.setItem(NONCE, nonce);
  window.location.assign(
    authorizeUrl(cfg, await pkceChallenge(verifier), state, identityProvider, nonce, authorization),
  );
}

type TokenResponse = { id_token?: string; refresh_token?: string; expires_in?: number };

/** Session from a token response; the ID token is the bearer token the API verifies. */
function sessionFrom(tokens: TokenResponse, fallbackRefresh?: string): Session {
  const token = tokens.id_token;
  if (!token) throw new Error("token response has no ID token");
  const session: Session = { token, ...decodeIdToken(token) };
  const refreshToken = tokens.refresh_token ?? fallbackRefresh;
  if (refreshToken) {
    const exp = Number(idTokenClaims(token).exp);
    const expiresAt = Number.isFinite(exp)
      ? exp * 1000
      : typeof tokens.expires_in === "number"
        ? Date.now() + tokens.expires_in * 1000
        : undefined;
    if (expiresAt !== undefined) {
      session.refreshToken = refreshToken;
      session.expiresAt = expiresAt;
    }
  }
  return session;
}

/**
 * Exchanges the authorization code for tokens; rejects a mismatched state (CSRF) and an ID
 * token whose nonce is not the one this browser sent.
 */
export async function completeLogin(cfg: OidcConfig, search: URLSearchParams): Promise<Session> {
  const verifier = sessionStorage.getItem(VERIFIER);
  const expected = sessionStorage.getItem(STATE);
  const nonce = sessionStorage.getItem(NONCE);
  sessionStorage.removeItem(VERIFIER);
  sessionStorage.removeItem(STATE);
  sessionStorage.removeItem(NONCE);
  const code = search.get("code");
  if (!code || !verifier || !expected || search.get("state") !== expected) {
    throw new Error("sign-in response is invalid or expired");
  }
  const resp = await fetch((await endpoints(cfg)).token, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      grant_type: "authorization_code",
      client_id: cfg.clientId,
      code,
      redirect_uri: cfg.redirectUri,
      code_verifier: verifier,
    }),
  });
  if (!resp.ok) throw new Error(`token exchange failed (${resp.status})`);
  const tokens = (await resp.json()) as TokenResponse;
  if (!tokens.id_token || !nonce || idTokenNonce(tokens.id_token) !== nonce) {
    throw new Error("sign-in response is invalid or expired");
  }
  return sessionFrom(tokens);
}

/** Swaps a refresh token for a fresh ID token at the provider's `token_endpoint`. */
export async function refreshOidcSession(cfg: OidcConfig, refreshToken: string): Promise<Session> {
  const resp = await fetch((await endpoints(cfg)).token, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      grant_type: "refresh_token",
      client_id: cfg.clientId,
      refresh_token: refreshToken,
    }),
  });
  if (!resp.ok) throw new Error(`token refresh failed (${resp.status})`);
  return sessionFrom((await resp.json()) as TokenResponse, refreshToken);
}

/** Cognito hosted-login logout URL (legacy `domain` config only). */
export function logoutUrl(cfg: CognitoOidcConfig): string {
  const params = new URLSearchParams({
    client_id: cfg.clientId,
    logout_uri: cfg.logoutUri ?? new URL("/login", cfg.redirectUri).toString(),
  });
  return `${cfg.domain}/logout?${params}`;
}

/**
 * Where to send the browser to end the provider's session, or undefined when the provider
 * has no `end_session_endpoint` (or cannot be reached): then signing out stays local.
 */
export async function logoutTarget(cfg: OidcConfig, idToken?: string): Promise<string | undefined> {
  if (cfg.issuer === undefined) return logoutUrl(cfg);
  let endSession: string | undefined;
  try {
    endSession = (await endpoints(cfg)).endSession;
  } catch {
    return undefined;
  }
  if (!endSession) return undefined;
  const params = new URLSearchParams({
    client_id: cfg.clientId,
    post_logout_redirect_uri: cfg.logoutUri ?? new URL("/login", cfg.redirectUri).toString(),
  });
  if (idToken) params.set("id_token_hint", idToken);
  return `${endSession}${endSession.includes("?") ? "&" : "?"}${params}`;
}

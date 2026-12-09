import { createHash } from "node:crypto";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  authorizeUrl,
  completeLogin,
  decodeIdToken,
  emailDomain,
  idTokenNonce,
  logoutTarget,
  logoutUrl,
  parseRuntime,
  pkceChallenge,
  refreshOidcSession,
  resetDiscoveryCache,
  startLogin,
} from "./oidc";

describe("PKCE", () => {
  it("derives the S256 challenge: base64url(SHA-256(verifier)) without padding", async () => {
    const verifier = "dBjftJeZ4CVP-mJ92BqsN1grpgK0TA3Fq3OB2zCjydM";
    const expected = createHash("sha256").update(verifier).digest("base64url");
    const challenge = await pkceChallenge(verifier);
    expect(challenge).toBe(expected);
    expect(challenge).toMatch(/^[A-Za-z0-9_-]{43}$/);
  });

  it("builds the hosted-login URL with code flow, S256 and state", () => {
    const url = new URL(
      authorizeUrl(
        {
          mode: "oidc",
          domain: "https://login.example",
          clientId: "abc",
          redirectUri: "https://app/auth/callback",
        },
        "challenge",
        "state-1",
      ),
    );
    expect(url.origin + url.pathname).toBe("https://login.example/oauth2/authorize");
    expect(Object.fromEntries(url.searchParams)).toEqual({
      response_type: "code",
      client_id: "abc",
      redirect_uri: "https://app/auth/callback",
      scope: "openid email profile",
      code_challenge_method: "S256",
      code_challenge: "challenge",
      state: "state-1",
    });
  });

  it("sends the user straight to their organisation's identity provider", () => {
    const url = new URL(
      authorizeUrl(
        {
          mode: "oidc",
          domain: "https://login.example",
          clientId: "abc",
          redirectUri: "https://app/auth/callback",
        },
        "challenge",
        "state-1",
        "org-0123456789abcdef01234567",
      ),
    );
    expect(url.searchParams.get("identity_provider")).toBe("org-0123456789abcdef01234567");
  });

  it("reads profile claims from an ID token (verification happens in the API)", () => {
    const payload = btoa(JSON.stringify({ sub: "u-1", email: "ola@x.eu", name: "Ola" }))
      .replace(/\+/g, "-")
      .replace(/\//g, "_")
      .replace(/=+$/, "");
    expect(decodeIdToken(`h.${payload}.s`)).toEqual({ sub: "u-1", email: "ola@x.eu", name: "Ola" });
  });
});

describe("runtime info from /config.json", () => {
  it("reports demo only when the deployment says so", () => {
    expect(parseRuntime({ mode: "demo", llm: "fake", embeddings: "fake" })).toEqual({
      mode: "demo",
      llm: "fake",
      embeddings: "fake",
      researchMode: true,
    });
    expect(parseRuntime({ mode: "live" }).mode).toBe("live");
    expect(parseRuntime(undefined).mode).toBe("live"); // local dev: no config.json
  });
});

describe("research mode from /config.json", () => {
  it("is on unless the deployment switches it off", () => {
    expect(parseRuntime(undefined).researchMode).toBe(true);
    expect(parseRuntime({ mode: "live" }).researchMode).toBe(true);
    expect(parseRuntime({ mode: "live", research_mode: true }).researchMode).toBe(true);
    expect(parseRuntime({ mode: "live", research_mode: false }).researchMode).toBe(false);
  });
});

describe("sso discovery", () => {
  it("raises RateLimitedError on 429 instead of pretending the e-mail has no SSO", async () => {
    const { discoverSso, RateLimitedError } = await import("./oidc");
    const spy = vi.spyOn(globalThis, "fetch");
    spy.mockResolvedValueOnce(new Response("{}", { status: 429, headers: { "Retry-After": "7" } }));
    await expect(discoverSso("a@b.eu")).rejects.toMatchObject({ retryAfterS: 7 });
    spy.mockResolvedValueOnce(new Response("{}", { status: 429 }));
    await expect(discoverSso("a@b.eu")).rejects.toBeInstanceOf(RateLimitedError);
    spy.mockResolvedValueOnce(new Response(JSON.stringify({ sso: true, provider: "p" })));
    expect(await discoverSso("a@b.eu")).toBe("p");
    spy.mockRestore();
  });
});

describe("sso discovery sends the domain only", () => {
  it("extracts a plain lower-case domain from the address", () => {
    expect(emailDomain(" Ann@Clinic.Example ")).toBe("clinic.example");
    expect(emailDomain("a@b@c.eu")).toBe("c.eu");
    for (const bad of ["", "ann", "ann@", "ann@localhost", "ann@x y.eu", "@", "ann@.eu"]) {
      expect(emailDomain(bad)).toBeUndefined();
    }
  });

  it("POSTs {domain} and never puts the address in the URL or the body", async () => {
    const { discoverSso } = await import("./oidc");
    const spy = vi.spyOn(globalThis, "fetch");
    spy.mockResolvedValueOnce(new Response(JSON.stringify({ sso: false, provider: null })));
    expect(await discoverSso("ann@Clinic.Example")).toBeUndefined();
    const [url, init] = spy.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/v1/sso/discover");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ domain: "clinic.example" });
    expect(String(init.body)).not.toContain("ann");
    spy.mockRestore();
  });

  it("does not call the API for something that is not an address", async () => {
    const { discoverSso } = await import("./oidc");
    const spy = vi.spyOn(globalThis, "fetch");
    expect(await discoverSso("not-an-address")).toBeUndefined();
    expect(spy).not.toHaveBeenCalled();
    spy.mockRestore();
  });
});

const idToken = (claims: object) =>
  `h.${btoa(JSON.stringify(claims)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "")}.s`;
const cfg = {
  mode: "oidc" as const,
  domain: "https://login.example",
  clientId: "abc",
  redirectUri: "https://app/auth/callback",
};

describe("nonce", () => {
  it("is added to the authorize URL only when given", () => {
    const url = new URL(authorizeUrl(cfg, "c", "s", undefined, "n-1"));
    expect(url.searchParams.get("nonce")).toBe("n-1");
    expect(new URL(authorizeUrl(cfg, "c", "s")).searchParams.has("nonce")).toBe(false);
  });

  it("reads the nonce claim as a string only", () => {
    expect(idTokenNonce(idToken({ nonce: "n-1" }))).toBe("n-1");
    expect(idTokenNonce(idToken({ nonce: 5 }))).toBe("");
    expect(idTokenNonce(idToken({}))).toBe("");
  });

  async function login(stored: Record<string, string>, claims: object, state = "st") {
    sessionStorage.clear();
    for (const [k, v] of Object.entries(stored)) sessionStorage.setItem(k, v);
    const spy = vi.spyOn(globalThis, "fetch");
    spy.mockResolvedValueOnce(new Response(JSON.stringify({ id_token: idToken(claims) })));
    try {
      return await completeLogin(cfg, new URLSearchParams({ code: "c", state }));
    } finally {
      spy.mockRestore();
    }
  }
  const saved = {
    "bomagent.pkce.verifier": "v",
    "bomagent.pkce.state": "st",
    "bomagent.pkce.nonce": "n-1",
  };

  it("accepts an ID token carrying the nonce that was sent", async () => {
    const session = await login(saved, { sub: "u", email: "a@b.eu", nonce: "n-1" });
    expect(session.sub).toBe("u");
    expect(sessionStorage.getItem("bomagent.pkce.nonce")).toBeNull();
  });

  it("rejects a missing or different nonce, and a missing stored nonce", async () => {
    await expect(login(saved, { sub: "u", nonce: "other" })).rejects.toThrow(/invalid/);
    await expect(login(saved, { sub: "u" })).rejects.toThrow(/invalid/);
    const { "bomagent.pkce.nonce": _drop, ...noNonce } = saved;
    await expect(login(noNonce, { sub: "u", nonce: "n-1" })).rejects.toThrow(/invalid/);
  });

  it("still rejects a state mismatch", async () => {
    await expect(login(saved, { sub: "u", nonce: "n-1" }, "evil")).rejects.toThrow(/invalid/);
  });
});

describe("generic OIDC provider (discovery + PKCE)", () => {
  const issuer = "https://idp.example/realms/acme";
  const gen = {
    mode: "oidc" as const,
    issuer,
    clientId: "web",
    redirectUri: "https://app/auth/callback",
  };
  const doc = (over: Record<string, unknown> = {}) => ({
    issuer,
    authorization_endpoint: `${issuer}/protocol/openid-connect/auth`,
    token_endpoint: `${issuer}/protocol/openid-connect/token`,
    end_session_endpoint: `${issuer}/protocol/openid-connect/logout`,
    ...over,
  });
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
  let spy: ReturnType<typeof vi.spyOn>;
  const assign = vi.fn();
  beforeEach(() => {
    resetDiscoveryCache();
    sessionStorage.clear();
    spy = vi.spyOn(globalThis, "fetch");
    vi.stubGlobal("location", { ...window.location, assign });
    assign.mockClear();
  });
  afterEach(() => {
    spy.mockRestore();
    vi.unstubAllGlobals();
  });

  it("discovery endpoints are used for authorize and token", async () => {
    spy.mockResolvedValueOnce(json(doc()));
    await startLogin(gen);
    expect(spy.mock.calls[0]?.[0]).toBe(`${issuer}/.well-known/openid-configuration`);
    const url = new URL(assign.mock.calls[0]?.[0] as string);
    expect(url.origin + url.pathname).toBe(`${issuer}/protocol/openid-connect/auth`);
    const nonce = sessionStorage.getItem("bomagent.pkce.nonce");
    spy.mockResolvedValueOnce(json({ id_token: idToken({ sub: "u", nonce }) }));
    await completeLogin(
      gen,
      new URLSearchParams({
        code: "c",
        state: sessionStorage.getItem("bomagent.pkce.state") ?? "",
      }),
    );
    // discovery was fetched once and cached; the second call is the token endpoint
    expect(spy).toHaveBeenCalledTimes(2);
    expect(spy.mock.calls[1]?.[0]).toBe(`${issuer}/protocol/openid-connect/token`);
  });

  it("authorize URL carries code_challenge S256, state and nonce", async () => {
    spy.mockResolvedValueOnce(json(doc()));
    await startLogin({ ...gen, scopes: "openid profile email offline_access" }, "ignored-idp");
    const url = new URL(assign.mock.calls[0]?.[0] as string);
    const verifier = sessionStorage.getItem("bomagent.pkce.verifier") ?? "";
    expect(verifier.length).toBeGreaterThanOrEqual(43);
    expect(url.searchParams.get("code_challenge")).toBe(
      createHash("sha256").update(verifier).digest("base64url"),
    );
    expect(url.searchParams.get("code_challenge_method")).toBe("S256");
    expect(url.searchParams.get("state")).toBe(sessionStorage.getItem("bomagent.pkce.state"));
    expect(url.searchParams.get("nonce")).toBe(sessionStorage.getItem("bomagent.pkce.nonce"));
    expect(url.searchParams.get("scope")).toBe("openid profile email offline_access");
    expect(url.searchParams.get("response_type")).toBe("code");
    expect(url.searchParams.has("identity_provider")).toBe(false);
  });

  it("state mismatch is rejected before any token request", async () => {
    sessionStorage.setItem("bomagent.pkce.verifier", "v");
    sessionStorage.setItem("bomagent.pkce.state", "st");
    sessionStorage.setItem("bomagent.pkce.nonce", "n");
    await expect(
      completeLogin(gen, new URLSearchParams({ code: "c", state: "evil" })),
    ).rejects.toThrow(/invalid/);
    expect(spy).not.toHaveBeenCalled();
  });

  it("rejects a discovery document whose issuer differs", async () => {
    spy.mockResolvedValueOnce(json(doc({ issuer: "https://evil.example" })));
    await expect(startLogin(gen)).rejects.toThrow(/issuer/);
    expect(assign).not.toHaveBeenCalled();
  });

  it("rejects non-https endpoints, and an http issuer unless it is a development host", async () => {
    spy.mockResolvedValueOnce(json(doc({ token_endpoint: "http://idp.example/token" })));
    await expect(startLogin(gen)).rejects.toThrow(/https/);
    resetDiscoveryCache();
    await expect(startLogin({ ...gen, issuer: "http://idp.example" })).rejects.toThrow(/https/);
    expect(spy).toHaveBeenCalledTimes(1);
    resetDiscoveryCache();
    const local = "http://localhost:8080/realms/dev";
    spy.mockResolvedValueOnce(
      json(
        doc({
          issuer: local,
          authorization_endpoint: `${local}/auth`,
          token_endpoint: `${local}/token`,
          end_session_endpoint: `${local}/logout`,
        }),
      ),
    );
    await startLogin({ ...gen, issuer: local });
    expect(assign).toHaveBeenCalledTimes(1);
  });

  it("an http dev issuer needs every endpoint on the issuer's own origin", async () => {
    const local = "http://localhost:8080/realms/dev";
    const ok = {
      issuer: local,
      authorization_endpoint: `${local}/auth`,
      token_endpoint: `${local}/token`,
    };
    for (const bad of [
      { token_endpoint: "http://evil.example/token" },
      { authorization_endpoint: "http://localhost:9999/auth" },
      { end_session_endpoint: "https://evil.example/logout" },
    ]) {
      resetDiscoveryCache();
      spy.mockResolvedValueOnce(json({ ...ok, ...bad }));
      await expect(startLogin({ ...gen, issuer: local })).rejects.toThrow(/origin/);
    }
    expect(assign).not.toHaveBeenCalled();
    for (const host of ["10.1.2.3", "192.168.0.5", "172.20.0.1"]) {
      resetDiscoveryCache();
      const iss = `http://${host}:8080`;
      spy.mockResolvedValueOnce(
        json({ issuer: iss, authorization_endpoint: `${iss}/a`, token_endpoint: `${iss}/t` }),
      );
      await startLogin({ ...gen, issuer: iss });
    }
    expect(assign).toHaveBeenCalledTimes(3);
  });

  it("a late failure of an old discovery does not evict a newer cached entry", async () => {
    let failOld: (e: Error) => void = () => {};
    spy.mockReturnValueOnce(new Promise<Response>((_, rej) => (failOld = rej)));
    const old = startLogin(gen).catch(() => undefined);
    resetDiscoveryCache();
    spy.mockResolvedValueOnce(json(doc()));
    await startLogin(gen);
    failOld(new Error("late"));
    await old;
    await startLogin(gen); // served from the newer cache entry
    expect(spy).toHaveBeenCalledTimes(2);
  });

  it("accepts the issuer only when the document names it exactly (trailing slash)", async () => {
    const slash = `${issuer}/`;
    spy.mockResolvedValueOnce(json(doc({ issuer: slash })));
    await startLogin({ ...gen, issuer: slash });
    expect(spy.mock.calls[0]?.[0]).toBe(`${issuer}/.well-known/openid-configuration`);
    resetDiscoveryCache();
    spy.mockResolvedValueOnce(json(doc())); // document without the slash
    await expect(startLogin({ ...gen, issuer: slash })).rejects.toThrow(/issuer/);
    resetDiscoveryCache();
    spy.mockResolvedValueOnce(json(doc({ issuer: slash })));
    await expect(startLogin(gen)).rejects.toThrow(/issuer/);
  });

  it("a callback cannot be replayed: the stored attempt is gone after first use", async () => {
    sessionStorage.setItem("bomagent.pkce.verifier", "v");
    sessionStorage.setItem("bomagent.pkce.state", "st");
    sessionStorage.setItem("bomagent.pkce.nonce", "n");
    spy.mockResolvedValueOnce(json(doc()));
    spy.mockResolvedValueOnce(json({ id_token: idToken({ sub: "u", nonce: "n" }) }));
    const params = new URLSearchParams({ code: "c", state: "st" });
    await completeLogin(gen, params);
    expect(sessionStorage.getItem("bomagent.pkce.state")).toBeNull();
    const calls = spy.mock.calls.length;
    await expect(completeLogin(gen, params)).rejects.toThrow(/invalid/);
    expect(spy).toHaveBeenCalledTimes(calls);
  });

  it("an error= callback never reaches the token endpoint", async () => {
    sessionStorage.setItem("bomagent.pkce.verifier", "v");
    sessionStorage.setItem("bomagent.pkce.state", "st");
    sessionStorage.setItem("bomagent.pkce.nonce", "n");
    await expect(
      completeLogin(gen, new URLSearchParams({ error: "access_denied", state: "st" })),
    ).rejects.toThrow(/invalid/);
    expect(spy).not.toHaveBeenCalled();
  });

  it("does not remember a failed discovery", async () => {
    spy.mockResolvedValueOnce(new Response("", { status: 503 }));
    await expect(startLogin(gen)).rejects.toThrow(/503/);
    spy.mockResolvedValueOnce(json(doc()));
    await startLogin(gen);
    expect(assign).toHaveBeenCalledTimes(1);
  });

  it("logout uses end_session_endpoint when present and falls back to local sign-out", async () => {
    spy.mockResolvedValueOnce(json(doc()));
    const url = new URL((await logoutTarget(gen, "the-id-token")) ?? "");
    expect(url.origin + url.pathname).toBe(`${issuer}/protocol/openid-connect/logout`);
    expect(url.searchParams.get("id_token_hint")).toBe("the-id-token");
    expect(url.searchParams.get("post_logout_redirect_uri")).toBe("https://app/login");
    resetDiscoveryCache();
    spy.mockResolvedValueOnce(json(doc({ end_session_endpoint: undefined })));
    expect(await logoutTarget(gen)).toBeUndefined();
    resetDiscoveryCache();
    spy.mockRejectedValueOnce(new Error("offline"));
    expect(await logoutTarget(gen)).toBeUndefined();
  });

  it("keeps the refresh token and expiry, and refreshes through the token endpoint", async () => {
    const exp = Math.floor(Date.now() / 1000) + 300;
    sessionStorage.setItem("bomagent.pkce.verifier", "v");
    sessionStorage.setItem("bomagent.pkce.state", "st");
    sessionStorage.setItem("bomagent.pkce.nonce", "n");
    spy.mockResolvedValueOnce(json(doc()));
    spy.mockResolvedValueOnce(
      json({ id_token: idToken({ sub: "u", nonce: "n", exp }), refresh_token: "r-1" }),
    );
    const session = await completeLogin(gen, new URLSearchParams({ code: "c", state: "st" }));
    expect(session).toMatchObject({ refreshToken: "r-1", expiresAt: exp * 1000 });
    spy.mockResolvedValueOnce(json({ id_token: idToken({ sub: "u", exp: exp + 300 }) }));
    const next = await refreshOidcSession(gen, "r-1");
    const body = new URLSearchParams(
      (spy.mock.calls[2] as [string, RequestInit])[1].body as string,
    );
    expect(Object.fromEntries(body)).toEqual({
      grant_type: "refresh_token",
      client_id: "web",
      refresh_token: "r-1",
    });
    expect(next).toMatchObject({ refreshToken: "r-1", expiresAt: (exp + 300) * 1000 });
  });
});

describe("legacy cognito config", () => {
  const cognito = {
    mode: "oidc" as const,
    domain: "https://login.example",
    clientId: "abc",
    redirectUri: "https://app/auth/callback",
  };
  it("still builds the cognito URLs", async () => {
    resetDiscoveryCache();
    const spy = vi.spyOn(globalThis, "fetch");
    expect(logoutUrl(cognito)).toBe(
      "https://login.example/logout?client_id=abc&logout_uri=https%3A%2F%2Fapp%2Flogin",
    );
    expect(await logoutTarget(cognito)).toBe(logoutUrl(cognito));
    sessionStorage.setItem("bomagent.pkce.verifier", "v");
    sessionStorage.setItem("bomagent.pkce.state", "st");
    sessionStorage.setItem("bomagent.pkce.nonce", "n-1");
    spy.mockResolvedValueOnce(
      new Response(JSON.stringify({ id_token: idToken({ nonce: "n-1" }) })),
    );
    await completeLogin(cognito, new URLSearchParams({ code: "c", state: "st" }));
    expect(spy).toHaveBeenCalledTimes(1);
    expect(spy.mock.calls[0]?.[0]).toBe("https://login.example/oauth2/token");
    spy.mockRestore();
  });
});

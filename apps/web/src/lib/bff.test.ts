import { afterEach, describe, expect, it, vi } from "vitest";
import { type BffConfig, bffLogin, bffSignOut, fetchBffSession } from "./bff";

const cfg: BffConfig = {
  mode: "bff",
  loginUrl: "/auth/login",
  sessionUrl: "/auth/session",
  logoutUrl: "/auth/logout",
};

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
  localStorage.clear();
});

describe("fetchBffSession", () => {
  it("returns the signed-in user with the CSRF token and no access token", async () => {
    const fetchMock = vi.fn(async () =>
      Response.json({ sub: "u1", email: "a@b.eu", name: "A", csrfToken: "csrf-1" }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const session = await fetchBffSession(cfg);
    expect(session).toEqual({
      token: "",
      sub: "u1",
      email: "a@b.eu",
      name: "A",
      csrfToken: "csrf-1",
    });
    expect(fetchMock).toHaveBeenCalledWith("/auth/session", { credentials: "same-origin" });
    expect(sessionStorage.length + localStorage.length).toBe(0);
  });

  it("is null without a session or when the server cannot be reached", async () => {
    vi.stubGlobal("fetch", async () => new Response("{}", { status: 401 }));
    expect(await fetchBffSession(cfg)).toBeNull();
    vi.stubGlobal("fetch", async () => {
      throw new TypeError("network");
    });
    expect(await fetchBffSession(cfg)).toBeNull();
  });
});

describe("bffSignOut", () => {
  it("posts with the CSRF header and returns the provider's end-session URL", async () => {
    const fetchMock = vi.fn(async () => Response.json({ endSessionUrl: "https://idp/logout?x=1" }));
    vi.stubGlobal("fetch", fetchMock);
    expect(await bffSignOut(cfg, "csrf-1")).toBe("https://idp/logout?x=1");
    expect(fetchMock).toHaveBeenCalledWith("/auth/logout", {
      method: "POST",
      credentials: "same-origin",
      headers: { "X-CSRF-Token": "csrf-1" },
    });
  });

  it("still signs out locally when the call fails", async () => {
    vi.stubGlobal("fetch", async () => {
      throw new TypeError("network");
    });
    expect(await bffSignOut(cfg, "csrf-1")).toBeUndefined();
  });
});

describe("bffLogin", () => {
  it("builds the login URL with a local return path only", () => {
    expect(bffLogin(cfg, "/runs/1?x=2")).toBe("/auth/login?return_to=%2Fruns%2F1%3Fx%3D2");
    expect(bffLogin(cfg, "https://evil.example")).toBe("/auth/login");
    expect(bffLogin(cfg, "//evil.example")).toBe("/auth/login");
    expect(bffLogin(cfg)).toBe("/auth/login");
  });
});

import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, call, downloadCsv } from "./api";
import { auth, SessionProvider, useSession } from "./session";

function Probe() {
  const { session, signOut, selectOrg } = useSession();
  return (
    <div>
      <p>{session ? `in:${session.sub}` : "out"}</p>
      <button type="button" onClick={() => selectOrg("org-1")}>
        org
      </button>
      <button type="button" onClick={signOut}>
        sign-out
      </button>
    </div>
  );
}

afterEach(() => {
  cleanup();
  sessionStorage.clear();
  localStorage.clear();
  auth.token = "";
  auth.csrfToken = undefined;
});

describe("bff session", () => {
  it("keeps no token anywhere in Web Storage and exposes the CSRF token to the client", async () => {
    render(
      <SessionProvider
        bff
        initialSession={{ token: "", sub: "u1", email: "a@b.eu", name: "A", csrfToken: "c1" }}
      >
        <Probe />
      </SessionProvider>,
    );
    expect(screen.getByText("in:u1")).toBeTruthy();
    expect(auth.token).toBe("");
    expect(auth.csrfToken).toBe("c1");
    await act(async () => screen.getByText("org").click());
    // only the (non-secret) organisation choice is stored
    expect(sessionStorage.length).toBe(0);
    expect(Object.keys(localStorage)).toEqual(["bomagent.org.u1"]);
    expect(JSON.stringify({ ...localStorage })).not.toMatch(/token|refresh|c1/i);
  });

  it("starts signed out without a session and clears the CSRF token on sign-out", async () => {
    const { unmount } = render(
      <SessionProvider bff initialSession={null}>
        <Probe />
      </SessionProvider>,
    );
    expect(screen.getByText("out")).toBeTruthy();
    unmount();
    render(
      <SessionProvider
        bff
        initialSession={{ token: "", sub: "u1", email: "", name: "", csrfToken: "c1" }}
      >
        <Probe />
      </SessionProvider>,
    );
    await act(async () => screen.getByText("sign-out").click());
    expect(auth.csrfToken).toBeUndefined();
    expect(screen.getByText("out")).toBeTruthy();
  });
});

describe("bff session: 401 from the API", () => {
  const signedIn = { token: "", sub: "u1", email: "a@b.eu", name: "A", csrfToken: "c1" };
  const unauthorized = () =>
    Promise.resolve({
      error: { title: "Unauthorized" },
      response: new Response("{}", {
        status: 401,
        headers: { "content-type": "application/json" },
      }),
    });

  it("signs out once, however many calls fail in parallel", async () => {
    render(
      <SessionProvider bff initialSession={signedIn}>
        <Probe />
      </SessionProvider>,
    );
    expect(screen.getByText("in:u1")).toBeTruthy();
    await act(async () => {
      const results = await Promise.all([
        call(unauthorized()).catch((e: unknown) => e),
        call(unauthorized()).catch((e: unknown) => e),
        call(unauthorized()).catch((e: unknown) => e),
      ]);
      for (const r of results) expect(r).toBeInstanceOf(ApiError);
    });
    expect(screen.getByText("out")).toBeTruthy();
    expect(auth.csrfToken).toBeUndefined();
  });

  it("also reacts to a 401 of a raw upload/download helper", async () => {
    vi.stubGlobal("fetch", async () => new Response("", { status: 401 }));
    render(
      <SessionProvider bff initialSession={signedIn}>
        <Probe />
      </SessionProvider>,
    );
    await act(async () => {
      await downloadCsv("r").catch(() => undefined);
    });
    vi.unstubAllGlobals();
    expect(screen.getByText("out")).toBeTruthy();
  });

  it("does nothing outside bff mode (no CSRF token)", async () => {
    render(
      <SessionProvider initialSession={undefined}>
        <Probe />
      </SessionProvider>,
    );
    await act(async () => {
      await call(unauthorized()).catch(() => undefined);
    });
    expect(auth.onUnauthorized).toBeUndefined();
  });
});

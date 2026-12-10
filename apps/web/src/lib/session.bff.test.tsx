import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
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

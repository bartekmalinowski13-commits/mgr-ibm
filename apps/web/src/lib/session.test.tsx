import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SessionProvider, useSession } from "./session";

const refreshOidcSession = vi.fn();
vi.mock("./oidc", () => ({
  authConfig: async () => ({
    mode: "oidc",
    issuer: "https://idp.example",
    clientId: "web",
    redirectUri: "https://a/cb",
  }),
  refreshOidcSession: (...args: unknown[]) => refreshOidcSession(...args),
}));

function Probe() {
  const { session } = useSession();
  return <p>{session ? `in:${session.token}` : "out"}</p>;
}

afterEach(() => {
  cleanup();
  sessionStorage.clear();
  refreshOidcSession.mockReset();
});

function seed() {
  sessionStorage.setItem(
    "bomagent.session",
    JSON.stringify({
      token: "t1",
      sub: "u",
      email: "a@b.eu",
      name: "A",
      refreshToken: "r1",
      expiresAt: Date.now() - 1000,
    }),
  );
}

describe("oidc session refresh", () => {
  it("swaps in the refreshed token", async () => {
    seed();
    refreshOidcSession.mockResolvedValue({ token: "t2", sub: "u", email: "a@b.eu", name: "A" });
    render(
      <SessionProvider>
        <Probe />
      </SessionProvider>,
    );
    await waitFor(() => expect(screen.getByText("in:t2")).toBeTruthy());
    expect(refreshOidcSession).toHaveBeenCalledWith(
      expect.objectContaining({ mode: "oidc" }),
      "r1",
    );
  });

  it("signs the user out when the refresh fails", async () => {
    seed();
    refreshOidcSession.mockRejectedValue(new Error("token refresh failed (400)"));
    render(
      <SessionProvider>
        <Probe />
      </SessionProvider>,
    );
    await act(async () => {});
    await waitFor(() => expect(screen.getByText("out")).toBeTruthy());
    expect(sessionStorage.getItem("bomagent.session")).toBeNull();
  });
});

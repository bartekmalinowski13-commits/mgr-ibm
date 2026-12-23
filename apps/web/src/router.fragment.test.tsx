import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import "./lib/i18n";
import { SessionProvider } from "./lib/session";

vi.mock("./lib/oidc", async (orig) => ({
  ...(await orig<typeof import("./lib/oidc")>()),
  authConfig: async () => ({ mode: "supabase", url: "https://p.supabase.co", anonKey: "a" }),
  runtimeInfo: async () => ({}),
}));

afterEach(cleanup);

describe("e-mail link result through the real router (SU-1)", () => {
  it("shows the new-password form for a recovery link on the Site URL", async () => {
    // the router is created at import time, like on a fresh page load
    window.history.replaceState(null, "", "/#access_token=rec&type=recovery");
    const { router } = await import("./router");
    render(
      <QueryClientProvider client={new QueryClient()}>
        <SessionProvider>
          <RouterProvider router={router} />
        </SessionProvider>
      </QueryClientProvider>,
    );
    await screen.findByRole("button", { name: /Save password|Zapisz hasło/ });
    expect(window.location.pathname).toBe("/auth/reset");
    expect(window.location.hash).toBe("");
  });
});

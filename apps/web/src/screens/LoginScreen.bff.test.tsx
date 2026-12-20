import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const assign = vi.fn();
vi.mock("../lib/oidc", () => ({
  authConfig: async () => ({
    mode: "bff",
    loginUrl: "/auth/login",
    sessionUrl: "/auth/session",
    logoutUrl: "/auth/logout",
  }),
  discoverSso: vi.fn(),
  RateLimitedError: class extends Error {},
  startLogin: vi.fn(),
}));
vi.mock("../lib/session", () => ({ useSession: () => ({ session: null, signIn: vi.fn() }) }));
vi.mock("@tanstack/react-router", () => ({
  Navigate: () => null,
  useNavigate: () => vi.fn(),
}));
vi.mock("./AuthLayout", () => ({
  AuthLayout: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
}));

import "../lib/i18n";
import { LoginScreen } from "./LoginScreen";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("LoginScreen in bff mode", () => {
  it("sends the browser to the server-side login and shows no e-mail or token field", async () => {
    vi.stubGlobal("location", { ...window.location, assign, search: "", pathname: "/login" });
    render(<LoginScreen />);
    const button = await waitFor(() => screen.getByRole("button"));
    expect(screen.queryByRole("textbox")).toBeNull();
    fireEvent.click(button);
    expect(assign).toHaveBeenCalledWith("/auth/login");
  });

  it("explains a failed sign-in", async () => {
    vi.stubGlobal("location", { ...window.location, assign, search: "?error=signin_failed" });
    render(<LoginScreen />);
    await waitFor(() => expect(screen.getByRole("alert")).toBeTruthy());
  });
});

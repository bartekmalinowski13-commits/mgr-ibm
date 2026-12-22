import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import "../lib/i18n";
import { OnboardingScreen } from "./OnboardingScreen";

const signOut = vi.fn();
const signOutRemote = vi.fn();
const post = vi.fn();
vi.mock("@tanstack/react-router", () => ({
  useNavigate: () => vi.fn(),
  Navigate: () => null,
}));
vi.mock("../lib/session", () => ({
  useSession: () => ({ session: { token: "tok" }, selectOrg: vi.fn(), signOut }),
}));
vi.mock("../lib/oidc", async (orig) => ({
  ...(await orig<typeof import("../lib/oidc")>()),
  authConfig: async () => ({ mode: "supabase", url: "https://p.supabase.co", anonKey: "a" }),
}));
vi.mock("../lib/supabase", () => ({
  signOutRemote: (...a: unknown[]) => signOutRemote(...a),
}));
vi.mock("../lib/api", () => ({
  api: { POST: (...a: unknown[]) => post(...a) },
  call: (p: Promise<unknown>) => p,
  problemMessage: () => "nope",
}));

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

const view = () =>
  render(
    <QueryClientProvider client={new QueryClient()}>
      <OnboardingScreen />
    </QueryClientProvider>,
  );
const button = (name: RegExp) => screen.getByRole("button", { name }) as HTMLButtonElement;

describe("OnboardingScreen", () => {
  it("can be left by signing out (SU-10)", async () => {
    view();
    fireEvent.click(button(/Sign out/));
    expect(signOut).toHaveBeenCalled();
    await waitFor(() =>
      expect(signOutRemote).toHaveBeenCalledWith(
        expect.objectContaining({ mode: "supabase" }),
        "tok",
      ),
    );
  });

  it("is busy while the organisation is being created (SU-11)", async () => {
    let fail: (e: Error) => void = () => {};
    post.mockImplementation(() => new Promise((_, reject) => (fail = reject)));
    view();
    const form = button(/Create organisation/).closest("form") as HTMLFormElement;
    fireEvent.submit(form);
    fireEvent.submit(form);
    expect(post).toHaveBeenCalledTimes(1);
    expect(button(/Create organisation/).disabled).toBe(true);
    expect(button(/Join organisation/).disabled).toBe(true);
    fail(new Error("x"));
    await waitFor(() => expect(button(/Create organisation/).disabled).toBe(false));
  });
});

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import "../lib/i18n";
import { SessionProvider } from "../lib/session";
import type { SupabaseConfig } from "../lib/supabase";
import { SupabaseLogin } from "./SupabaseLogin";

const start = vi.fn();
vi.mock("@tanstack/react-router", () => ({ useNavigate: () => vi.fn() }));
vi.mock("../lib/oidc", async (orig) => ({
  ...(await orig<typeof import("../lib/oidc")>()),
  authConfig: async () => ({ mode: "supabase", url: "https://p.supabase.co", anonKey: "a" }),
}));
vi.mock("../lib/supabase", async (orig) => ({
  ...(await orig<typeof import("../lib/supabase")>()),
  startSocialLogin: (...a: unknown[]) => start(...a),
}));

const base: SupabaseConfig = { mode: "supabase", url: "https://p.supabase.co", anonKey: "a" };

function view(cfg: SupabaseConfig) {
  return render(
    <SessionProvider>
      <SupabaseLogin cfg={cfg} />
    </SessionProvider>,
  );
}

const social = (b: HTMLElement) => /Google|Microsoft|Apple/.test(b.textContent ?? "");

afterEach(() => {
  cleanup();
  start.mockReset();
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

describe("social buttons", () => {
  it("are hidden when the config lists no providers", () => {
    view(base);
    expect(screen.getAllByRole("button").filter(social)).toHaveLength(0);
  });

  it("show only the configured providers, in order, as real buttons", () => {
    view({ ...base, providers: ["azure", "google", "nope"] });
    const buttons = screen.getAllByRole("button").filter(social);
    expect(buttons).toHaveLength(2);
    expect(buttons[0]?.textContent).toMatch(/Microsoft/);
    expect(buttons[1]?.textContent).toMatch(/Google/);
  });

  it("start the flow for the clicked provider", () => {
    view({ ...base, providers: ["google", "apple"] });
    fireEvent.click(screen.getAllByRole("button").filter(social)[1] as HTMLElement);
    expect(start).toHaveBeenCalledWith(expect.objectContaining({ url: base.url }), "apple");
  });
});

function answer(...responses: [number, unknown][]) {
  const fn = vi.fn(async () => {
    const [status, body] = responses.shift() ?? [200, {}];
    return new Response(JSON.stringify(body), { status });
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}

const type = (label: RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const click = (name: RegExp) => fireEvent.click(screen.getByRole("button", { name }));
const resend = /Send the confirmation e-mail again/;

function createAccount() {
  click(/New here/);
  type(/Full name/, "Ada");
  type(/^Email/, "a@b.pl");
  type(/Password/, "password123");
  click(/^Create account$/);
}

describe("sign-up and confirmation e-mail (SU-6)", () => {
  it("does not say whether the address was already registered", async () => {
    answer([422, { error_code: "user_already_exists" }]);
    view(base);
    createAccount();
    const status = await screen.findByRole("status");
    expect(status.textContent).toMatch(/If this address is new/);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByRole("button", { name: resend })).toBeTruthy();
  });

  it("resends the link to the address that signed up", async () => {
    const fn = answer([200, { id: "u1" }]);
    view(base);
    createAccount();
    await screen.findByRole("status");
    type(/^Email/, "other@b.pl");
    click(resend);
    await screen.findByText(/we sent a new confirmation link/);
    const [url, init] = fn.mock.calls[1] as unknown as [string, RequestInit];
    expect(url).toBe("https://p.supabase.co/auth/v1/resend");
    expect(JSON.parse(String(init.body))).toEqual({ type: "signup", email: "a@b.pl" });
  });

  it("offers the resend next to the confirm-your-e-mail error", async () => {
    answer([400, { error_code: "email_not_confirmed" }], [429, {}]);
    view(base);
    expect(screen.queryByRole("button", { name: resend })).toBeNull();
    type(/^Email/, "a@b.pl");
    type(/Password/, "password123");
    click(/^Sign in$/);
    await screen.findByRole("alert");
    click(resend);
    await screen.findByText(/Too many attempts/);
    expect(screen.getByRole("button", { name: resend })).toBeTruthy();
  });
});

describe("expired session (SU-4)", () => {
  it("says why the user is back on the sign-in page", async () => {
    sessionStorage.setItem(
      "bomagent.session",
      JSON.stringify({ token: "t", sub: "u1", refreshToken: "r", expiresAt: 1 }),
    );
    answer([401, {}]);
    view(base);
    await screen.findByText(/Your session expired/);
  });
});

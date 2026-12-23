import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import "../lib/i18n";
import { PrivacyScreen } from "./PrivacyScreen";
import { SupabaseLogin } from "./SupabaseLogin";

vi.mock("@tanstack/react-router", () => ({ useNavigate: () => vi.fn() }));
vi.mock("../lib/session", () => ({ useSession: () => ({ signIn: vi.fn() }) }));

afterEach(cleanup);

describe("privacy notice", () => {
  it("states what is stored, where, and how to get it deleted", () => {
    render(<PrivacyScreen />);
    expect(screen.getAllByRole("heading", { level: 2 }).length).toBe(5);
    expect(document.body.textContent).toContain("Supabase");
  });

  it("is linked from the sign-in screen", () => {
    render(
      <SupabaseLogin cfg={{ mode: "supabase", url: "https://p.supabase.co", anonKey: "a" }} />,
    );
    expect(screen.getByRole("link").getAttribute("href")).toBe("/privacy");
  });
});

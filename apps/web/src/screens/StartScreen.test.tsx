import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import i18n from "../lib/i18n";

const openNewRun = vi.fn();
vi.mock("../lib/layout", () => ({
  usePageTitle: () => undefined,
  useShell: () => ({ openNewRun }),
  SheetSlot: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
vi.mock("../lib/session", () => ({
  useSession: () => ({ session: { name: "Anna Nowak", email: "a@x.pl" }, orgId: "o1" }),
}));
let projectItems: { id: string; name: string; is_sample: boolean; sample_key: string | null }[] =
  [];
const runs = [
  {
    id: "aaaaaaaa-1111",
    project_id: "p1",
    variant: "B",
    status: "completed",
    error: null,
    usage: { cost_eur: 0.36, wall_time_s: 128 },
  },
  {
    id: "bbbbbbbb-2222",
    project_id: "p1",
    variant: "A",
    status: "failed",
    error: "brak pliku",
    usage: { cost_eur: 0, wall_time_s: 4 },
  },
];
let researchMode = true;
vi.mock("../lib/queries", () => ({
  useResearchMode: () => researchMode,
  useProjects: () => ({
    data: { items: projectItems },
  }),
  useRuns: () => ({ data: { items: runs } }),
  useMe: () => ({ data: { organizations: [{ org_id: "o1", name: "Nordvital", roles: [] }] } }),
  useModels: () => ({ data: [{ id: "mistral-large-eu" }] }),
  useUsage: () => ({
    data: {
      plan: "pilot",
      usage: { cost_eur: 24.8, members: 4 },
      limits: { llm_budget_eur_per_month: 40 },
    },
  }),
  useIsOwner: () => false,
  useIsAdmin: () => true,
}));
vi.mock("@tanstack/react-router", () => ({
  Link: ({ children }: { children: ReactNode }) => <a href="/">{children}</a>,
}));

const { StartScreen } = await import("./StartScreen");
await i18n.changeLanguage("pl");
afterEach(cleanup);

describe("StartScreen", () => {
  it("greets by first name", () => {
    render(<StartScreen />);
    expect(screen.getByRole("heading", { name: "Cześć, Anna." })).toBeTruthy();
  });

  it("starts a run on a sample project, its device requirements included, in one click", () => {
    openNewRun.mockReset();
    projectItems = [
      { id: "p1", name: "Holter EKG 3-kan.", is_sample: false, sample_key: null },
      { id: "s-eeg", name: "[Sample] EEG 2-channel", is_sample: true, sample_key: "eeg-2ch" },
      { id: "s-ecg", name: "[Sample] ECG front-end", is_sample: true, sample_key: "ecg-frontend" },
    ];
    render(<StartScreen />);
    const tiles = within(screen.getByRole("list", { name: /przykładowe projekty/i }));
    const names = tiles.getAllByRole("button").map((b) => b.textContent);
    // catalogue order, only the samples the organisation has, never the user's own projects
    expect(names[0]).toMatch(/EKG, 3 odprowadzenia/);
    expect(names[1]).toMatch(/EEG, 2 kanały/);
    expect(names).toHaveLength(2);
    fireEvent.click(tiles.getByRole("button", { name: /EEG, 2 kanały/ }));
    expect(openNewRun).toHaveBeenLastCalledWith({ projectId: "s-eeg", sample: "eeg-2ch" });
    expect(tiles.getByRole("link", { name: /Twój projekt/ })).toBeTruthy();
  });

  it("says where the samples went when the organisation has none", () => {
    projectItems = [];
    render(<StartScreen />);
    expect(screen.getByText(/przykłady zostały usunięte|samples were removed/i)).toBeTruthy();
  });

  it("lists recent runs with number, project, cost and time", () => {
    render(<StartScreen />);
    const rows = within(screen.getByRole("table")).getAllByRole("row");
    expect(rows).toHaveLength(3);
    expect(within(rows[1] as HTMLElement).getByText("#aaaaaaaa")).toBeTruthy();
    expect(within(rows[1] as HTMLElement).getByText("2 min 08 s")).toBeTruthy();
    expect(within(rows[2] as HTMLElement).getByText(/Nieudany: brak pliku/)).toBeTruthy();
  });

  it("shows the variant column of recent runs only in research mode", () => {
    researchMode = true;
    const { unmount } = render(<StartScreen />);
    expect(within(screen.getByRole("table")).getAllByRole("columnheader")).toHaveLength(6);
    unmount();
    researchMode = false;
    render(<StartScreen />);
    expect(within(screen.getByRole("table")).getAllByRole("columnheader")).toHaveLength(5);
    researchMode = true;
  });

  it("fills the title block", () => {
    render(<StartScreen />);
    expect(screen.getByText("Nordvital")).toBeTruthy();
    expect(screen.getByText(/62% z/)).toBeTruthy();
  });
});

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "../lib/i18n";

const get = vi.fn();
vi.mock("../lib/api", async (orig) => ({
  ...(await orig<typeof import("../lib/api")>()),
  api: { GET: (...a: unknown[]) => get(...a) },
  streamRun: () => Promise.resolve(undefined),
}));
vi.mock("../lib/session", () => ({ useSession: () => ({ orgId: "o1" }) }));
let researchMode = true;
vi.mock("../lib/queries", () => ({
  useModelLabel: () => (id: string) => id,
  useProjects: () => ({ data: { items: [{ id: "p1", name: "Holter" }] } }),
  useRuns: () => ({ data: { items: [] }, isSuccess: true }),
  useResearchMode: () => researchMode,
}));
vi.mock("../lib/layout", () => ({
  SheetSlot: ({ children }: { children: ReactNode }) => <div>{children}</div>,
  usePageTitle: () => undefined,
}));
vi.mock("../lib/toast", () => ({ useToast: () => vi.fn() }));
vi.mock("../router", () => ({ runRoute: { useParams: () => ({ runId: "abcdef12-0000" }) } }));
vi.mock("@tanstack/react-router", () => ({
  useNavigate: () => vi.fn(),
  Link: ({ children }: { children: ReactNode }) => <a href="/">{children}</a>,
}));

const { RunScreen } = await import("./RunScreen");

const RUN = {
  id: "abcdef12-0000",
  project_id: "p1",
  variant: "B",
  status: "completed",
  model_id: "m1",
  kb_snapshot_id: null,
  revision_label: "v1",
  runtime: "local",
  input_files: [],
  error: null,
  created_at: "2026-12-01T10:00:00Z",
  started_at: "2026-12-01T10:00:01Z",
  finished_at: "2026-12-01T10:02:00Z",
  usage: { wall_time_s: 120, input_tokens: 10, output_tokens: 5, llm_calls: 3, cost_eur: 0.1 },
};
const TRACE = [{ node: "validate", duration_s: 2, llm_calls: 0 }];

function view() {
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <RunScreen />
    </QueryClientProvider>,
  );
}

beforeEach(async () => {
  researchMode = true;
  await i18n.changeLanguage("en");
  get.mockImplementation(async (path: string) => ({
    data: path.endsWith("/trace") ? TRACE : RUN,
    response: new Response(null, { status: 200 }),
  }));
});
afterEach(cleanup);

describe("RunScreen and research mode", () => {
  it("names the variant in the title block, counters and event log in research mode", async () => {
    view();
    expect((await screen.findAllByText(/Variant B/)).length).toBeGreaterThan(1);
    expect(screen.getByText("Variant")).toBeTruthy(); // title block label
  });

  it("shows no variant anywhere outside research mode", async () => {
    researchMode = false;
    view();
    await screen.findByText(/Live events/);
    await screen.findByText(/Validator: checked the BOM with rules/);
    const text = document.body.textContent ?? "";
    expect(text).not.toMatch(/variant/i);
    expect(text).not.toMatch(/\bhybrid\b/i);
    expect(text).not.toMatch(/\bB:/);
    expect(screen.queryByLabelText(/Variant/i)).toBeNull();
    expect(screen.getAllByText("#abcdef12").length).toBeGreaterThan(0);
    // the label of the run in the counters is not a variant; the data is unchanged
    expect(get).toHaveBeenCalledWith("/v1/runs/{run_id}", expect.anything());
  });
});

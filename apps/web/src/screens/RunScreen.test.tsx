import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { RunProgress } from "../lib/api";
import i18n from "../lib/i18n";
import pl from "../locales/pl.json";

const get = vi.fn();
const stream = vi.fn();
const post = vi.fn();
vi.mock("../lib/api", async (orig) => ({
  ...(await orig<typeof import("../lib/api")>()),
  api: { GET: (...args: unknown[]) => get(...args), POST: (...args: unknown[]) => post(...args) },
  streamRun: (...args: unknown[]) => stream(...args),
}));
vi.mock("../lib/session", () => ({ useSession: () => ({ orgId: "org" }) }));
const toast = vi.fn();
vi.mock("../lib/toast", () => ({ useToast: () => toast }));
vi.mock("../lib/layout", () => ({
  SheetSlot: ({ children }: { children: ReactNode }) => <div>{children}</div>,
  usePageTitle: () => undefined,
}));
const navigate = vi.fn();
vi.mock("@tanstack/react-router", () => ({
  useNavigate: () => navigate,
  Link: ({ children }: { children: ReactNode }) => <a href="/x">{children}</a>,
}));
vi.mock("../router", () => ({ runRoute: { useParams: () => ({ runId: "run-a" }) } }));

const { RunScreen } = await import("./RunScreen");

const run = (id: string, variant: "A" | "B", status: string) => ({
  id,
  variant,
  status,
  project_id: "p",
  model_id: "m",
  runtime: "local",
  revision_id: "rev-1",
  revision_label: "v1",
  kb_snapshot_id: null,
  created_at: "2026-12-01T10:00:00Z",
  usage: {},
  input_files: [],
});

/** What the server says now; tests change it while the screen is open. */
let server: ReturnType<typeof run>[] = [];
let runFails = false;
let trace: { node: string; duration_s: number; llm_calls: number }[] = [];
const traceCalls = () => get.mock.calls.filter(([p]) => p === "/v1/runs/{run_id}/trace").length;

get.mockImplementation(async (path: string, opts?: { params: { path: { run_id: string } } }) => {
  const ok = (data: unknown) => ({ data, response: new Response(null, { status: 200 }) });
  if (path === "/v1/runs/{run_id}") {
    if (runFails)
      return { error: "<html>502</html>", response: new Response(null, { status: 502 }) };
    return ok({ ...server.find((r) => r.id === opts?.params.path.run_id) });
  }
  if (path === "/v1/runs") return ok({ items: server.map((r) => ({ ...r })), next_cursor: null });
  if (path === "/v1/projects") return ok({ items: [{ id: "p", name: "Holter" }] });
  if (path === "/v1/runs/{run_id}/trace") return ok(trace);
  return ok([]);
});

const progress = (status: string): RunProgress => ({ status, usage: {}, steps: 1 });
/** A stream that reports ``status`` and then ends the way the server or the network does. */
const streamEnding =
  (status: string, end: "shutdown" | "forbidden" | "drop" | "error" | "open") =>
  async (_id: string, onProgress: (p: RunProgress) => void, signal: AbortSignal) => {
    onProgress(progress(status));
    if (end === "drop") return undefined;
    if (end === "error") throw new TypeError("network");
    if (end === "open")
      return new Promise((_r, reject) =>
        signal.addEventListener("abort", () => reject(new DOMException("", "AbortError"))),
      );
    return end;
  };

const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

async function renderScreen() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <RunScreen />
    </QueryClientProvider>,
  );
  await wait(100);
}

const stopButton = () => screen.queryByRole("button", { name: pl.run.stop });
const complete = () => {
  server = server.map((r) => ({ ...r, status: "completed" }));
};

beforeEach(async () => {
  vi.useFakeTimers();
  await i18n.changeLanguage("pl");
  runFails = false;
  trace = [];
  post.mockReset();
  stream.mockReset();
  navigate.mockReset();
  get.mockClear();
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("live run view when the event stream ends early (FE-1)", () => {
  it.each(["shutdown", "forbidden", "drop", "error"] as const)(
    "keeps following the run after '%s' and moves on when it completes",
    async (end) => {
      server = [run("run-a", "A", "running")];
      stream.mockImplementation(streamEnding("running", end));
      await renderScreen();
      expect(stopButton()).toBeTruthy();
      expect(screen.queryByText(pl.run.status.running)).toBeTruthy();

      complete();
      const traced = traceCalls();
      await wait(3500);
      expect(stopButton()).toBeNull();
      expect(navigate).toHaveBeenCalledWith({ to: "/runs/$runId/bom", params: { runId: "run-a" } });
      expect(traceCalls()).toBeGreaterThan(traced);
    },
  );

  it("does not keep a stale 'queued' from a lost stream over a newer run status", async () => {
    server = [run("run-a", "A", "queued")];
    stream.mockImplementation(streamEnding("queued", "drop"));
    await renderScreen();
    server = [run("run-a", "A", "running")];
    await wait(3500);
    expect(screen.queryByText(pl.run.status.running)).toBeTruthy();
    expect(screen.queryByText(pl.run.status.queued)).toBeNull();
  });

  it("keeps showing the run when a poll fails during a deploy", async () => {
    server = [run("run-a", "A", "running")];
    stream.mockImplementation(streamEnding("running", "shutdown"));
    await renderScreen();
    runFails = true;
    await wait(3500);
    expect(stopButton()).toBeTruthy();
    runFails = false;
    complete();
    await wait(3500);
    expect(navigate).toHaveBeenCalled();
  });
});

describe("'both and compare' view (TP-1, TP-7)", () => {
  it("reaches the comparison when the runs list sees the sibling finish first", async () => {
    server = [run("run-a", "A", "running"), run("run-b", "B", "queued")];
    stream.mockImplementation((id: string, on: (p: RunProgress) => void, signal: AbortSignal) =>
      streamEnding(id === "run-a" ? "running" : "queued", "open")(id, on, signal),
    );
    await renderScreen();
    complete();
    // the sibling's own stream never says so: it is aborted when the list turns terminal
    await wait(10_500);
    expect(navigate).toHaveBeenCalledWith(
      expect.objectContaining({ search: { a: "run-a", b: "run-b" } }),
    );
    expect(screen.getByText(pl.run.headline.bothDone)).toBeTruthy();
  });

  it("is not 'done' and can still be stopped while the sibling waits", async () => {
    server = [run("run-a", "A", "completed"), run("run-b", "B", "queued")];
    stream.mockImplementation(streamEnding("queued", "open"));
    await renderScreen();
    expect(screen.queryByText(pl.run.status.completed)).toBeNull();
    expect(screen.getByText(pl.run.status.queued)).toBeTruthy();
    expect(stopButton()).toBeTruthy();
    expect(screen.queryByRole("button", { name: pl.run.rerun })).toBeNull();
  });

  it("shows 'running' and Stop while the sibling runs", async () => {
    server = [run("run-a", "A", "completed"), run("run-b", "B", "running")];
    stream.mockImplementation(streamEnding("running", "open"));
    await renderScreen();
    expect(screen.getByText(pl.run.status.running)).toBeTruthy();
    expect(stopButton()).toBeTruthy();
  });

  it("does not pair runs made on different design versions (FE-4)", async () => {
    server = [
      run("run-a", "A", "completed"),
      { ...run("run-b", "B", "completed"), revision_id: "rev-2" },
    ];
    await renderScreen();
    expect(screen.queryByText(pl.compare.open)).toBeNull();
  });
});

describe("requests of a watched pair against the rate limit (120/min per user)", () => {
  const perMinute = async (end: "open" | "drop") => {
    server = [run("run-a", "A", "running"), run("run-b", "B", "running")];
    stream.mockImplementation(streamEnding("running", end));
    await renderScreen();
    await wait(5_000);
    get.mockClear();
    await wait(60_000);
    return get.mock.calls.length;
  };

  it("stays near a quarter of the limit while the event streams are healthy", async () => {
    expect(await perMinute("open")).toBeLessThanOrEqual(24);
  });

  it("polls faster, but under half the limit, once the streams have ended early", async () => {
    const calls = await perMinute("drop");
    expect(calls).toBeGreaterThan(40);
    expect(calls).toBeLessThanOrEqual(58);
  });
});

describe("stopping runs", () => {
  const cancelled = "cancelled by user";
  const stop = async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    fireEvent.click(stopButton() as HTMLElement);
    await wait(100);
  };
  const answer = (status: number) => ({
    ...(status === 200
      ? { data: {} }
      : { error: { title: "Conflict", status, detail: "cannot be cancelled" } }),
    response: new Response(null, { status }),
  });

  it("stops the other run when one has just finished (409), without an error", async () => {
    server = [run("run-a", "A", "running"), run("run-b", "B", "running")];
    stream.mockImplementation(streamEnding("running", "open"));
    post.mockImplementation(async (_p: string, o: { params: { path: { run_id: string } } }) =>
      answer(o.params.path.run_id === "run-a" ? 409 : 200),
    );
    toast.mockReset();
    await renderScreen();
    await stop();
    expect(post).toHaveBeenCalledTimes(2);
    expect(toast.mock.calls).toEqual([[pl.run.cancelled]]);
  });

  it("reports a real failure but still stops the other run", async () => {
    server = [run("run-a", "A", "running"), run("run-b", "B", "running")];
    stream.mockImplementation(streamEnding("running", "open"));
    post.mockImplementation(async (_p: string, o: { params: { path: { run_id: string } } }) =>
      answer(o.params.path.run_id === "run-a" ? 500 : 200),
    );
    toast.mockReset();
    await renderScreen();
    await stop();
    expect(post).toHaveBeenCalledTimes(2);
    expect(toast).toHaveBeenCalledWith(expect.any(String), "error");
  });

  const ended = (id: string, variant: "A" | "B", status: string, error: string | null) => ({
    ...run(id, variant, status),
    error,
  });

  it.each([
    ["cancelled", "cancelled", "A i B zostały zatrzymane."],
    ["completed", "cancelled", "A skończył, B został zatrzymany."],
    ["failed", "failed", "A i B się nie udały."],
    ["completed", "failed", "A skończył, B się nie udał."],
  ])("headline for a pair that ended %s / %s", async (a, b, text) => {
    const of = (id: string, v: "A" | "B", how: string) =>
      ended(
        id,
        v,
        how === "completed" ? "completed" : "failed",
        how === "cancelled" ? cancelled : how === "failed" ? "boom" : null,
      );
    server = [of("run-a", "A", a), of("run-b", "B", b)];
    await renderScreen();
    expect(screen.getByRole("heading", { level: 2, name: text })).toBeTruthy();
  });
});

describe("events of parallel per-line steps", () => {
  it("shows a translated label for select_mpn:<refdes>", async () => {
    server = [run("run-a", "A", "running")];
    trace = [
      { node: "select_mpn:U3", duration_s: 1, llm_calls: 1 },
      { node: "select_mpn:U4", duration_s: 2, llm_calls: 1 },
    ];
    stream.mockImplementation(
      async (_id: string, on: (p: RunProgress) => void, signal: AbortSignal) => {
        on({ ...progress("running"), step: "select_mpn:U4" });
        return streamEnding("running", "open")(_id, () => undefined, signal);
      },
    );
    await renderScreen();
    expect(screen.queryByText(/select_mpn/)).toBeNull();
    expect(screen.getAllByText("Agent doboru: dobrano MPN (2 wyw. LLM)")).toHaveLength(1);
  });
});

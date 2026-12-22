import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

const get = vi.fn();
vi.mock("./api", () => ({
  api: { GET: (...args: unknown[]) => get(...args) },
  call: async (p: Promise<{ data: unknown }>) => (await p).data,
  uploadFile: vi.fn(),
}));
vi.mock("./session", () => ({ useSession: () => ({ orgId: "org" }) }));

const { useRevisions } = await import("./queries");

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("useRevisions (FE-2)", () => {
  it("polls while a version's files are still being parsed, then stops", async () => {
    vi.useFakeTimers();
    let ready = false;
    get.mockImplementation(async () => ({
      // an empty draft is never ready and must not keep the poll going
      data: {
        items: [
          { id: "r2", files: 0, ready: false },
          { id: "r1", files: 2, ready },
        ],
      },
    }));
    const client = new QueryClient();
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    const { result } = renderHook(() => useRevisions("p"), { wrapper });
    const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
    await wait(10);
    ready = true;
    await wait(1600);
    expect(result.current.data?.items[1]?.ready).toBe(true);
    const calls = get.mock.calls.length;
    await wait(10_000);
    expect(get.mock.calls.length).toBe(calls);
  });
});

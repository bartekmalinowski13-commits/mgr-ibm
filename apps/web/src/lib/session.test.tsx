import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "./i18n";
import { auth, SessionProvider, useSession } from "./session";

vi.mock("./oidc", async (orig) => ({
  ...(await orig<typeof import("./oidc")>()),
  authConfig: async () => ({ mode: "supabase", url: "https://p.supabase.co", anonKey: "a" }),
}));

const MINUTE = 60_000;
const ok = () =>
  new Response(JSON.stringify({ access_token: "new", refresh_token: "r2", expires_in: 3600 }));
const fail = (status: number) => new Response("{}", { status });

const fetchMock = vi.fn<() => Promise<Response>>();
let renders: string[] = [];

function Probe() {
  const { session, expired } = useSession();
  if (session) renders.push(session.token);
  return <p>{session ? `in:${session.token}` : expired ? "out:expired" : "out"}</p>;
}

function start(expiresIn: number, client = new QueryClient()) {
  sessionStorage.setItem(
    "bomagent.session",
    JSON.stringify({
      token: "old",
      sub: "u1",
      email: "a@b.pl",
      name: "Ada",
      refreshToken: "r1",
      expiresAt: Date.now() + expiresIn,
    }),
  );
  return render(
    <QueryClientProvider client={client}>
      <SessionProvider>
        <Probe />
      </SessionProvider>
    </QueryClientProvider>,
  );
}

const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("fetch", fetchMock);
  renders = [];
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  fetchMock.mockReset();
  sessionStorage.clear();
});

describe("refresh failures (SU-4)", () => {
  it.each([400, 401, 403])("signs out as expired when the server answers %i", async (status) => {
    fetchMock.mockImplementation(async () => fail(status));
    start(MINUTE);
    await advance(0);
    expect(screen.getByText("out:expired")).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["a network error", () => Promise.reject(new TypeError("offline"))],
    ["429", async () => fail(429)],
    ["503", async () => fail(503)],
  ])("keeps the session and retries after %s", async (_name, first) => {
    fetchMock.mockImplementationOnce(first).mockImplementation(async () => ok());
    start(MINUTE);
    await advance(0);
    expect(screen.getByText("in:old")).toBeTruthy();
    await advance(5_000);
    expect(screen.getByText("in:new")).toBeTruthy();
  });

  it("backs off, stops at token expiry and then reports the expired session", async () => {
    fetchMock.mockImplementation(async () => fail(503));
    start(MINUTE);
    await advance(MINUTE - 1);
    expect(screen.getByText("in:old")).toBeTruthy();
    await advance(1);
    expect(screen.getByText("out:expired")).toBeTruthy();
    const calls = fetchMock.mock.calls.length;
    expect(calls).toBeGreaterThan(2);
    expect(calls).toBeLessThan(10);
    await advance(10 * MINUTE);
    expect(fetchMock.mock.calls.length).toBe(calls);
  });
});

describe("reload after the access token expired (SU-5)", () => {
  it("renders nothing of the app until the token is refreshed", async () => {
    fetchMock.mockImplementation(async () => ok());
    start(-MINUTE);
    expect(renders).toEqual([]);
    await advance(0);
    expect(screen.getByText("in:new")).toBeTruthy();
    expect(renders).not.toContain("old");
  });

  it("shows the expired session when that refresh fails", async () => {
    fetchMock.mockImplementation(() => Promise.reject(new TypeError("offline")));
    start(-MINUTE);
    await advance(0);
    expect(screen.getByText("out:expired")).toBeTruthy();
  });

  it("refetches queries after a refresh that came too late (laptop wake)", async () => {
    let release: (r: Response) => void = () => {};
    fetchMock.mockImplementation(() => new Promise<Response>((r) => (release = r)));
    const client = new QueryClient();
    const invalidate = vi.spyOn(client, "invalidateQueries");
    start(30_000, client);
    await advance(MINUTE);
    await act(async () => release(ok()));
    expect(auth.token).toBe("new");
    expect(invalidate).toHaveBeenCalled();
  });
});

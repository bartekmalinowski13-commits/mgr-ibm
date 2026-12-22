import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import "../lib/i18n";

const get = vi.fn();
vi.mock("../lib/api", async (orig) => ({
  ...(await orig<typeof import("../lib/api")>()),
  api: { GET: (...args: unknown[]) => get(...args) },
}));
vi.mock("../lib/session", () => ({ useSession: () => ({ orgId: "org" }) }));
vi.mock("../lib/layout", () => ({ usePageTitle: () => undefined }));

const { AuditScreen } = await import("./AuditScreen");

const event = (seq: number, action: string, extra: Record<string, unknown>) => ({
  seq,
  action,
  object_type: "member",
  object_id: "sub-gone",
  actor_id: "sub-admin",
  actor_type: "user",
  occurred_at: "2026-12-01T10:00:00Z",
  before: null,
  after: null,
  ...extra,
});

afterEach(cleanup);

describe("audit log of a removed member", () => {
  it("names them by the e-mail recorded with the event, never by subject id", async () => {
    get.mockImplementation(async (path: string) => ({
      data:
        path === "/v1/members"
          ? { items: [{ user_sub: "sub-admin", display_name: "Ada", email: "ada@x.pl" }] }
          : {
              items: [
                event(2, "member.removed", { before: { email: "jan@x.pl", roles: [] } }),
                event(1, "member.roles_changed", { before: { roles: [] }, after: { roles: [] } }),
              ],
              next_cursor: null,
            },
      response: new Response(null, { status: 200 }),
    }));
    render(
      <QueryClientProvider client={new QueryClient()}>
        <AuditScreen />
      </QueryClientProvider>,
    );
    expect(await screen.findAllByText("jan@x.pl")).toHaveLength(2);
    expect(screen.queryByText(/sub-gone/)).toBeNull();
  });
});

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "../lib/i18n";

const get = vi.fn();
const evaluate = vi.fn();
vi.mock("../lib/api", async (orig) => ({
  ...(await orig<typeof import("../lib/api")>()),
  evaluateRun: (...a: unknown[]) => evaluate(...a),
  api: { GET: (...a: unknown[]) => get(...a) },
}));
vi.mock("../lib/session", () => ({ useSession: () => ({ orgId: "org" }) }));
vi.mock("../lib/queries", () => ({ useRuntime: () => ({ data: undefined }) }));
vi.mock("../lib/layout", () => ({ usePageTitle: () => {} }));

const { AuditScreen } = await import("./AuditScreen");
const { ReferencePanel } = await import("./ReferencePanel");
const { VersionHistory } = await import("./VersionHistory");

const ok = (data: unknown) => ({ data, response: new Response(null, { status: 200 }) });
const wrap = (node: ReactNode) =>
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      {node}
    </QueryClientProvider>,
  );

beforeEach(async () => {
  await i18n.changeLanguage("pl");
  get.mockReset();
});
afterEach(cleanup);

describe("field names are translated (FE-9, TP-8)", () => {
  it("in the version history", async () => {
    const version = (v: number) => ({
      version: v,
      reason: "x",
      created_at: "2026-01-01T10:00:00Z",
      lines: 1,
    });
    get.mockImplementation(async (path: string) =>
      ok(
        path.endsWith("/versions")
          ? [version(2), version(1)]
          : {
              added: [],
              removed: [],
              changed: [
                {
                  line: 1,
                  refdes: ["R1"],
                  fields: [{ field: "manufacturer", before: "Yageo", after: "Yageo Corp" }],
                },
              ],
            },
      ),
    );
    wrap(<VersionHistory runId="r" current={2} />);
    const after = await screen.findByText("Yageo Corp");
    expect(after.closest("li")?.textContent).toMatch(/^Producent: /);
  });

  it("in the reference mismatches", async () => {
    evaluate.mockResolvedValue({
      summary: {},
      fields: {},
      diffs: ["missing", "mpn", "quantity"].map((field) => ({
        refdes: "R1",
        field,
        predicted: "",
        expected: "",
      })),
    });
    wrap(<ReferencePanel runId="r" />);
    fireEvent.change(screen.getByTestId("reference-input"), {
      target: { files: [new File(["x"], "r.csv")] },
    });
    expect(await screen.findByRole("cell", { name: "Brak pozycji" })).toBeTruthy();
    expect(screen.getByRole("cell", { name: "MPN" })).toBeTruthy();
    expect(screen.getByRole("cell", { name: "Ilość" })).toBeTruthy();
  });
});

describe("audit log (FE-9, TP-6, TP-8)", () => {
  const event = (seq: number, actor_id: string, actor_type: string) => ({
    seq,
    occurred_at: "2026-01-01T10:00:00Z",
    action: "bom.item_updated",
    object_type: "api_key",
    object_id: "0123456789",
    actor_id,
    actor_type,
  });

  it("shows events, object types and people in words", async () => {
    get.mockImplementation(async (path: string) =>
      ok(
        path === "/v1/members"
          ? { items: [{ user_sub: "sub-ola", email: "ola@x.eu", display_name: "Ola" }] }
          : {
              items: [
                event(3, "sub-ola", "user"),
                event(2, "sub-gone", "user"),
                event(1, "maintenance", "system"),
              ],
              next_cursor: null,
            },
      ),
    );
    wrap(<AuditScreen />);
    await waitFor(() => expect(screen.getByRole("cell", { name: "Ola" })).toBeTruthy());
    expect(screen.getByRole("cell", { name: "Użytkownik" })).toBeTruthy();
    expect(screen.getByRole("cell", { name: "System" })).toBeTruthy();
    expect(screen.getAllByRole("cell", { name: "Poprawiono pozycję BOM" })).toHaveLength(3);
    expect(screen.getAllByRole("cell", { name: /^Klucz API 01234567$/ })).toHaveLength(3);
    expect(screen.getByRole("option", { name: "Organizacja" })).toHaveProperty(
      "value",
      "organization",
    );
    const text = document.body.textContent ?? "";
    for (const raw of ["sub-ola", "sub-gone", "api_key", "bom.item_updated"])
      expect(text).not.toContain(raw);
  });
});

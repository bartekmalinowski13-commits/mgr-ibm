import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import i18n from "../lib/i18n";
import { ToastProvider } from "../lib/toast";

const evaluate = vi.fn();
vi.mock("../lib/api", async (orig) => ({
  ...(await orig<typeof import("../lib/api")>()),
  evaluateRun: (...a: unknown[]) => evaluate(...a),
  api: {
    GET: (path: string) =>
      Promise.resolve({
        data: path.endsWith("/bom")
          ? { version: 1, bom: { design_name: "d", items: [], findings: [] } }
          : { variant: "B", project_id: "p", revision_label: "v1" },
        response: new Response(null, { status: 200 }),
      }),
  },
}));
vi.mock("../lib/session", () => ({ useSession: () => ({ orgId: "org" }) }));
vi.mock("../lib/queries", () => ({
  useProjects: () => ({ data: { items: [] } }),
  useRuntime: () => ({ data: undefined }),
}));
vi.mock("../router", () => ({ bomRoute: { useParams: () => ({ runId: "r1" }) } }));
vi.mock("@tanstack/react-router", () => ({
  Link: ({ children }: { children: ReactNode }) => <a href="/">{children}</a>,
}));
vi.mock("../lib/layout", () => ({
  SheetSlot: ({ children }: { children: ReactNode }) => <>{children}</>,
  usePageTitle: () => {},
}));
vi.mock("./BomTable", () => ({ BomTable: () => null }));
vi.mock("./VersionHistory", () => ({ VersionHistory: () => null }));

const { BomScreen } = await import("./BomScreen");

afterEach(cleanup);

describe("reference metrics belong to one BOM version (FE-7)", () => {
  it("drops the F1 and the metrics when the BOM gets a new version", async () => {
    await i18n.changeLanguage("en");
    evaluate.mockResolvedValue({ summary: { line_f1: 0.5 }, fields: {}, diffs: [] });
    const client = new QueryClient();
    render(
      <QueryClientProvider client={client}>
        <ToastProvider>
          <BomScreen />
        </ToastProvider>
      </QueryClientProvider>,
    );
    const input = await screen.findByTestId("reference-input");
    fireEvent.change(input, { target: { files: [new File(["Reference"], "ref.csv")] } });
    expect(await screen.findByText("F1 0.50")).toBeTruthy();
    expect(screen.getByText("Line F1")).toBeTruthy();

    client.setQueryData(["bom", "org", "r1"], {
      version: 2,
      bom: { design_name: "d", items: [], findings: [] },
    });
    expect(await screen.findByText("BOM v2")).toBeTruthy();
    expect(screen.queryByText("F1 0.50")).toBeNull();
    expect(screen.queryByText("Line F1")).toBeNull();
  });
});

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "../lib/i18n";

const get = vi.fn();
vi.mock("../lib/api", async (orig) => ({
  ...(await orig<typeof import("../lib/api")>()),
  api: { GET: (...a: unknown[]) => get(...a) },
}));
vi.mock("../lib/session", () => ({ useSession: () => ({ orgId: "o1" }) }));

type Rev = {
  id: string;
  label: string;
  status: "draft" | "frozen";
  files: number;
  ready: boolean;
};
let revisions: Rev[] = [];
let isSample = false;
const parsed = {
  id: "f1",
  name: "afe.kicad_sch",
  size_bytes: 1200,
  status: "parsed",
  detected_format: "kicad",
  summary: {},
};
let projectFiles: object[] = [parsed];
const createRevision = vi.fn();
vi.mock("../lib/queries", () => ({
  useIsAdmin: () => false,
  useRuns: () => ({ data: { items: [] } }),
  useRevisions: () => ({ data: { items: revisions }, isPending: false }),
  useRevisionFiles: () => ({ isPending: false, data: projectFiles }),
  useUploadRevisionFiles: () => ({ isPending: false, mutateAsync: vi.fn() }),
  useDeleteRevisionFile: () => ({ mutateAsync: vi.fn() }),
  useCreateRevision: () => ({ isPending: false, mutateAsync: createRevision }),
}));
vi.mock("../router", () => ({ projectRoute: { useParams: () => ({ projectId: "p1" }) } }));
vi.mock("@tanstack/react-router", () => ({
  useNavigate: () => vi.fn(),
  Link: ({ children }: { children: ReactNode }) => <a href="/">{children}</a>,
}));

const { ProjectScreen } = await import("./ProjectScreen");

const rev = (id: string, label: string, status: Rev["status"]): Rev => ({
  id,
  label,
  status,
  files: 4,
  ready: true,
});

function renderScreen() {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ProjectScreen />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  isSample = false;
  projectFiles = [parsed];
  createRevision.mockReset();
  get.mockImplementation(async () => ({
    data: { id: "p1", name: "Holter", description: "", is_sample: isSample },
    response: new Response(null, { status: 200 }),
  }));
});
afterEach(cleanup);

const newVersion = () =>
  screen.queryByRole("button", { name: /upload a new version|wgraj nową wersję/i });

describe("ProjectScreen versions", () => {
  it("offers a new version, not uploads, when the latest version is frozen", async () => {
    revisions = [rev("r2", "v2", "frozen"), rev("r1", "v1", "frozen")];
    createRevision.mockResolvedValue({ id: "r3" });
    renderScreen();
    const button = await screen.findByRole("button", {
      name: /upload a new version|wgraj nową wersję/i,
    });
    expect(screen.queryByTestId("file-input")).toBeNull();
    expect(screen.queryByRole("button", { name: /^(delete file|usuń plik)/i })).toBeNull();
    fireEvent.click(button);
    await waitFor(() => expect(createRevision).toHaveBeenCalledTimes(1));
  });

  it("allows uploads and deletes on a draft version", async () => {
    revisions = [rev("r2", "v2", "draft"), rev("r1", "v1", "frozen")];
    renderScreen();
    expect(await screen.findByTestId("file-input")).toBeTruthy();
    expect(screen.getByRole("button", { name: /^(delete file|usuń plik)/i })).toBeTruthy();
    expect(newVersion()).toBeNull();
  });

  it("shows an earlier frozen version read-only when selected", async () => {
    revisions = [rev("r2", "v2", "draft"), rev("r1", "rev A", "frozen")];
    renderScreen();
    fireEvent.click(await screen.findByRole("button", { name: /^rev A/i }));
    expect(screen.queryByTestId("file-input")).toBeNull();
    expect(newVersion()).toBeTruthy();
  });

  it("gives sample projects no upload and no new version", async () => {
    isSample = true;
    revisions = [rev("r1", "v1", "frozen")];
    renderScreen();
    await screen.findByText("afe.kicad_sch");
    // the project loads after the versions; once it says "sample" the button goes away
    await waitFor(() => expect(newVersion()).toBeNull());
    expect(screen.queryByTestId("file-input")).toBeNull();
  });
});

describe("why a file was rejected (TP-4)", () => {
  const failed = (error: string) => ({
    ...parsed,
    status: "failed",
    detected_format: null,
    summary: { error, message: "Server says why." },
  });

  it("shows the reason in the UI language", async () => {
    await i18n.changeLanguage("pl");
    revisions = [rev("r1", "v1", "draft")];
    projectFiles = [failed("kicad.no_schematic")];
    renderScreen();
    expect(screen.getByText(/Brakuje schematu .kicad_sch/)).toBeTruthy();
    expect(screen.queryByText("Server says why.")).toBeNull();
  });

  it("falls back to the server message for an unknown code", () => {
    revisions = [rev("r1", "v1", "draft")];
    projectFiles = [failed("new.code")];
    renderScreen();
    expect(screen.getByText("Server says why.")).toBeTruthy();
  });
});

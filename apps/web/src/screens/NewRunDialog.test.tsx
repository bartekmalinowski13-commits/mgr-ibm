import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "../lib/i18n";
import type { NewRunPreset } from "../lib/layout";

const post = vi.fn();
vi.mock("../lib/api", async (orig) => ({
  ...(await orig<typeof import("../lib/api")>()),
  api: { POST: (...args: unknown[]) => post(...args) },
}));
const DEFAULT_PROJECTS = [{ id: "p1", name: "ECG", is_sample: false }];
type Item = { id: string; name: string; is_sample: boolean; sample_key?: string | null };
let projectItems: Item[] = DEFAULT_PROJECTS;
const rev = (id: string, label: string, ready: boolean) => ({
  id,
  label,
  ready,
  status: "frozen",
  files: 2,
});
// newest first, as the API lists them
let revisionItems = [rev("r3", "v3", false), rev("r2", "rev B", true), rev("r1", "v1", true)];
vi.mock("../lib/queries", () => ({
  useProjects: () => ({ data: { items: projectItems } }),
  useRevisions: () => ({ data: { items: revisionItems } }),
  useModels: () => ({
    data: [
      { id: "soon", display_name: "Claude Sonnet EU", license_class: "closed", available: false },
      { id: "m1", display_name: "GPT EU", license_class: "closed", available: true },
    ],
  }),
}));
const navigate = vi.fn();
vi.mock("@tanstack/react-router", () => ({
  useNavigate: () => navigate,
  Link: ({ children }: { children: ReactNode }) => <a href="/">{children}</a>,
}));

const { NewRunDialog } = await import("./NewRunDialog");

const ok = (id: string) => ({ data: { id }, response: new Response(null, { status: 201 }) });
const fail = () => ({
  error: {
    type: "https://bomagent.eu/problems/budget-exceeded",
    title: "Budget",
    status: 402,
  },
  response: new Response(null, { status: 402 }),
});
const keyOf = (call: unknown[]) =>
  (call[1] as { headers: Record<string, string> }).headers["Idempotency-Key"];
const bodyOf = (call: unknown[]) => (call[1] as { body: { revision_id?: string } }).body;
const variantOf = (call: unknown[]) => (call[1] as { body: { variant: string } }).body.variant;

function renderDialog(onClose = vi.fn(), preset: NewRunPreset = { projectId: "p1" }) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <NewRunDialog preset={preset} onClose={onClose} />
    </QueryClientProvider>,
  );
  return onClose;
}

beforeEach(() => {
  projectItems = DEFAULT_PROJECTS;
  revisionItems = [rev("r3", "v3", false), rev("r2", "rev B", true), rev("r1", "v1", true)];
  post.mockReset();
  navigate.mockReset();
});
afterEach(cleanup);

describe("NewRunDialog idempotency (I-2)", () => {
  it("does not create variant A twice when B failed and the user retries", async () => {
    post.mockResolvedValueOnce(ok("run-a")).mockResolvedValueOnce(fail());
    const onClose = renderDialog();
    fireEvent.click(screen.getByRole("radio", { name: /both|oba/i }));
    const submit = screen.getByRole("button", { name: /^(start run|uruchom)/i });
    fireEvent.click(submit);
    await screen.findByRole("alert");
    expect(post).toHaveBeenCalledTimes(2);
    const keyB = keyOf(post.mock.calls[1] as unknown[]);

    post.mockResolvedValueOnce(ok("run-b"));
    fireEvent.click(submit);
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(post).toHaveBeenCalledTimes(3);
    const retry = post.mock.calls[2] as unknown[];
    expect(variantOf(retry)).toBe("B");
    expect(keyOf(retry)).toBe(keyB);
  });

  it("reuses the key when the same form is resubmitted after an error", async () => {
    post.mockResolvedValueOnce(fail()).mockResolvedValueOnce(fail());
    renderDialog();
    const submit = screen.getByRole("button", { name: /^(start run|uruchom)/i });
    fireEvent.click(submit);
    await screen.findByRole("alert");
    await waitFor(() => expect((submit as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(submit);
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    expect(keyOf(post.mock.calls[1] as unknown[])).toBe(keyOf(post.mock.calls[0] as unknown[]));
  });

  it("uses a new key once the form changes", async () => {
    post.mockResolvedValueOnce(fail()).mockResolvedValueOnce(fail());
    renderDialog();
    const submit = screen.getByRole("button", { name: /^(start run|uruchom)/i });
    fireEvent.click(submit);
    await screen.findByRole("alert");
    await waitFor(() => expect((submit as HTMLButtonElement).disabled).toBe(false));
    fireEvent.change(screen.getByLabelText(/device|urządzeni/i), { target: { value: "EEG" } });
    fireEvent.click(submit);
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    expect(keyOf(post.mock.calls[1] as unknown[])).not.toBe(keyOf(post.mock.calls[0] as unknown[]));
  });

  it("disables submit while the request is pending (no double submit)", async () => {
    let resolve: (v: unknown) => void = () => undefined;
    post.mockReturnValueOnce(new Promise((r) => (resolve = r)));
    renderDialog();
    const submit = screen.getByRole("button", { name: /^(start run|uruchom)/i });
    fireEvent.click(submit);
    await waitFor(() => expect((submit as HTMLButtonElement).disabled).toBe(true));
    fireEvent.click(submit);
    expect(post).toHaveBeenCalledTimes(1);
    resolve(ok("run-a"));
    await waitFor(() => expect(navigate).toHaveBeenCalled());
  });
});

describe("NewRunDialog navigation", () => {
  it("opens the live run view of variant A after starting both variants", async () => {
    post.mockResolvedValueOnce(ok("run-a")).mockResolvedValueOnce(ok("run-b"));
    renderDialog();
    fireEvent.click(screen.getByRole("radio", { name: /both|oba/i }));
    fireEvent.click(screen.getByRole("button", { name: /^(start run|uruchom)/i }));
    await waitFor(() => expect(navigate).toHaveBeenCalled());
    expect(navigate).toHaveBeenCalledWith({ to: "/runs/$runId", params: { runId: "run-a" } });
  });

  it("opens the live run view after starting one variant", async () => {
    post.mockResolvedValueOnce(ok("run-b"));
    renderDialog();
    fireEvent.click(screen.getByRole("button", { name: /^(start run|uruchom)/i }));
    await waitFor(() => expect(navigate).toHaveBeenCalled());
    expect(navigate).toHaveBeenCalledWith({ to: "/runs/$runId", params: { runId: "run-b" } });
  });
});

describe("NewRunDialog model picker", () => {
  it("shows coming-soon models greyed out and never selects them", () => {
    renderDialog();
    const soon = screen.getByRole("option", { name: /Claude Sonnet EU.*(wkrótce|coming soon)/i });
    expect((soon as HTMLOptionElement).disabled).toBe(true);
    const ready = screen.getByRole("option", { name: /GPT EU/ }) as HTMLOptionElement;
    expect(ready.disabled).toBe(false);
    expect(ready.selected).toBe(true);
  });
});

describe("NewRunDialog sample projects", () => {
  const items: Item[] = [
    { id: "mine", name: "Pulsoksymetr – moja wersja", is_sample: false, sample_key: null },
    { id: "s-ecg", name: "[Sample] ECG front-end", is_sample: true, sample_key: "ecg-frontend" },
    { id: "s-ox", name: "[Sample] Pulse oximeter", is_sample: true, sample_key: "pulse-oximeter" },
  ];
  const label = (re: RegExp) => screen.getByLabelText(re) as HTMLInputElement | HTMLSelectElement;
  const project = () => label(/^(project|projekt)/i);

  it("starts from a sample with its files and its device requirements filled in", () => {
    projectItems = items;
    renderDialog(vi.fn(), { projectId: "s-ox", sample: "pulse-oximeter" });
    expect(project().value).toBe("s-ox");
    expect(label(/applied part|część aplikacyjna/i).value).toBe("BF");
    expect(label(/power|zasilanie/i).value).toBe("usb");
    expect(label(/device|urządzeni/i).value).toMatch(/^(Pulsoksymetr|Pulse oximeter)$/);
    expect(screen.getByRole("note").textContent).toMatch(/przykład|sample/i);
  });

  it("fills the requirements when the user picks a sample project in the dialog", () => {
    projectItems = items;
    renderDialog(vi.fn(), {});
    fireEvent.change(project(), { target: { value: "s-ecg" } });
    expect(label(/applied part|część aplikacyjna/i).value).toBe("BF");
    expect((screen.getByRole("checkbox") as HTMLInputElement).checked).toBe(true);
    expect(label(/device|urządzeni/i).value).toMatch(/^(EKG, 3 odprowadzenia|ECG, 3 leads)$/);
  });

  it("leaves the requirements alone for the user's own project", () => {
    projectItems = items;
    renderDialog(vi.fn(), {});
    fireEvent.change(label(/applied part|część aplikacyjna/i), { target: { value: "CF" } });
    fireEvent.change(project(), { target: { value: "mine" } });
    expect(label(/applied part|część aplikacyjna/i).value).toBe("CF");
    expect(screen.queryByRole("note")).toBeNull();
  });
});

describe("NewRunDialog version picker", () => {
  const picker = () => screen.getByLabelText(/^(version|wersja)/i) as HTMLSelectElement;

  it("defaults to the latest ready version and shows a not-ready one disabled", () => {
    renderDialog();
    expect(picker().value).toBe("r2");
    const notReady = screen.getByRole("option", { name: /(version|wersja) 3/i });
    expect((notReady as HTMLOptionElement).disabled).toBe(true);
    expect(notReady.textContent).toMatch(/not ready|niegotowa/i);
    expect(screen.getByRole("option", { name: "rev B" })).toBeTruthy();
  });

  it("sends the default revision_id", async () => {
    post.mockResolvedValueOnce(ok("run-a"));
    renderDialog();
    fireEvent.click(screen.getByRole("button", { name: /^(start run|uruchom)/i }));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(bodyOf(post.mock.calls[0] as unknown[]).revision_id).toBe("r2");
  });

  it("sends the chosen revision_id, the same one for both variants", async () => {
    post.mockResolvedValueOnce(ok("run-a")).mockResolvedValueOnce(ok("run-b"));
    renderDialog();
    fireEvent.change(picker(), { target: { value: "r1" } });
    fireEvent.click(screen.getByRole("radio", { name: /both|oba/i }));
    fireEvent.click(screen.getByRole("button", { name: /^(start run|uruchom)/i }));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    expect(bodyOf(post.mock.calls[0] as unknown[]).revision_id).toBe("r1");
    expect(bodyOf(post.mock.calls[1] as unknown[]).revision_id).toBe("r1");
  });

  it("cannot start when no version is ready", () => {
    revisionItems = [rev("r1", "v1", false)];
    renderDialog();
    const submit = screen.getByRole("button", { name: /^(start run|uruchom)/i });
    expect((submit as HTMLButtonElement).disabled).toBe(true);
  });
});

describe("NewRunDialog while the newest draft is being checked", () => {
  const draft = { ...rev("r3", "v3", false), status: "draft" };
  const submitButton = () =>
    screen.getByRole("button", { name: /^(start run|uruchom)/i }) as HTMLButtonElement;
  const version = () =>
    screen.getByRole("combobox", { name: /^(version|wersja)/i }) as HTMLSelectElement;

  it("keeps it selected and waits instead of picking an older version", () => {
    revisionItems = [draft, rev("r2", "rev B", true)];
    renderDialog();
    expect(version().value).toBe("r3");
    expect(submitButton().disabled).toBe(true);
  });

  it("still lets the user pick the older version", () => {
    revisionItems = [draft, rev("r2", "rev B", true)];
    renderDialog();
    fireEvent.change(version(), { target: { value: "r2" } });
    expect(version().value).toBe("r2");
    expect(submitButton().disabled).toBe(false);
  });

  it("ignores an empty draft", () => {
    revisionItems = [{ ...draft, files: 0 }, rev("r2", "rev B", true)];
    renderDialog();
    expect(version().value).toBe("r2");
  });
});

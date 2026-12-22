import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "../lib/i18n";
import type { BomItem } from "../lib/provenance";
import { ToastProvider } from "../lib/toast";

const get = vi.fn();
const patch = vi.fn();
vi.mock("../lib/api", async (orig) => ({
  ...(await orig<typeof import("../lib/api")>()),
  api: { GET: (...a: unknown[]) => get(...a), PATCH: (...a: unknown[]) => patch(...a) },
}));
vi.mock("../lib/session", () => ({ useSession: () => ({ orgId: "org" }) }));
vi.mock("../lib/queries", () => ({ useModelLabel: () => (id: string) => id }));

const { ItemPanel } = await import("./ItemPanel");

const ok = (data: unknown) => ({ data, response: new Response(null, { status: 200 }) });
const user = (sub: string) => ({ kind: "user", user_id: sub, rationale: "stock" });
const item = (provenance: unknown = {}) =>
  ({ line: 1, refdes: ["R1"], quantity: 1, mpn: "OLD", provenance }) as unknown as BomItem;

function view(provenance?: unknown) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ToastProvider>
        <ItemPanel runId="r" item={item(provenance)} findings={[]} onClose={() => {}} />
      </ToastProvider>
    </QueryClientProvider>,
  );
}

function openForm() {
  fireEvent.click(screen.getByRole("button", { name: "Change MPN" }));
  fireEvent.change(screen.getByLabelText("MPN"), { target: { value: "NEW" } });
}
const giveReason = () =>
  fireEvent.change(screen.getByLabelText("Reason for the change"), { target: { value: "why" } });
const saveButton = () => screen.getByRole("button", { name: "Save correction" });

beforeEach(async () => {
  await i18n.changeLanguage("en");
  get.mockReset();
  patch.mockReset();
  get.mockResolvedValue(
    ok({ items: [{ user_sub: "sub-ola", email: "ola@x.eu", display_name: "Ola", roles: [] }] }),
  );
});
afterEach(cleanup);

describe("correction form (FE-8, TP-12)", () => {
  it("sends one PATCH for a double submit", async () => {
    patch.mockReturnValue(new Promise(() => {}));
    view();
    openForm();
    giveReason();
    const form = saveButton().closest("form") as HTMLFormElement;
    fireEvent.submit(form);
    fireEvent.submit(form);
    await waitFor(() => expect((saveButton() as HTMLButtonElement).disabled).toBe(true));
    expect(patch).toHaveBeenCalledTimes(1);
  });

  it("clears an earlier error after a successful save", async () => {
    patch.mockResolvedValueOnce({
      error: { type: "about:blank", title: "Conflict", status: 409, detail: "boom" },
      response: new Response(null, { status: 409 }),
    });
    patch.mockResolvedValueOnce(ok({ version: 2 }));
    view();
    openForm();
    giveReason();
    fireEvent.click(saveButton());
    expect((await screen.findByRole("alert")).textContent).toBe("boom");
    fireEvent.click(saveButton());
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  });

  it("says why the save button is disabled until a reason is given", () => {
    view();
    openForm();
    const hint = "Give a reason for the change to save the correction.";
    expect(screen.getByText(hint)).toBeTruthy();
    giveReason();
    expect(screen.queryByText(hint)).toBeNull();
  });
});

describe("who changed a field (TP-6, TP-8)", () => {
  it("names the member instead of the subject id", async () => {
    view({ manufacturer: user("sub-ola") });
    expect(await screen.findByText(/Changed by Ola/)).toBeTruthy();
    expect(document.body.textContent).not.toContain("sub-ola");
  });

  it("says 'manually' for an id the members list does not have", async () => {
    view({ manufacturer: user("sub-gone") });
    await waitFor(() => expect(get).toHaveBeenCalled());
    expect(screen.getByText(/Changed manually/)).toBeTruthy();
    expect(document.body.textContent).not.toContain("sub-gone");
  });

  it("labels the normalized value field", () => {
    view({ value_normalized: { kind: "rule", rule_id: "x", rule_pack: "p" } });
    expect(screen.getByText("Normalized value")).toBeTruthy();
    expect(document.body.textContent).not.toContain("value_normalized");
  });
});

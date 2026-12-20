import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import i18n from "../lib/i18n";
import { BomTable } from "./BomTable";

const mk = (line: number, value: string, mpn = "X") => ({
  line,
  refdes: [`R${line}`],
  quantity: 1,
  value,
  footprint: "R_0603",
  manufacturer: "Acme",
  mpn,
  dnp: false,
  provenance: {},
});
const bom = {
  items: [mk(1, "10k", "B"), mk(2, "1k", "C"), mk(3, "100k", "A")],
  findings: [{ rule_id: "r", line: 2, message: "m", severity: "warning" }],
} as never;

afterEach(cleanup);

const dataRows = () =>
  screen.getAllByRole("row").filter((r) => r.getAttribute("data-line") !== null);
const lines = () => dataRows().map((r) => r.getAttribute("data-line"));

describe("BomTable", () => {
  it("sorts by a column on header click and exposes aria-sort", async () => {
    await i18n.changeLanguage("en");
    render(<BomTable bom={bom} onSelect={() => undefined} />);
    expect(lines()).toEqual(["1", "2", "3"]);
    fireEvent.click(screen.getByRole("button", { name: /MPN/ }));
    expect(lines()).toEqual(["3", "1", "2"]);
    expect(screen.getByRole("columnheader", { name: /MPN/ }).getAttribute("aria-sort")).toBe(
      "ascending",
    );
    fireEvent.click(screen.getByRole("button", { name: /MPN/ }));
    expect(lines()).toEqual(["2", "1", "3"]);
  });

  it("filters by text and by findings", async () => {
    await i18n.changeLanguage("en");
    render(<BomTable bom={bom} onSelect={() => undefined} />);
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "100k" } });
    expect(lines()).toEqual(["3"]);
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: /With findings/ }));
    expect(lines()).toEqual(["2"]);
  });

  it("hides a column from the column menu", async () => {
    await i18n.changeLanguage("en");
    render(<BomTable bom={bom} onSelect={() => undefined} />);
    expect(screen.queryByRole("columnheader", { name: /Manufacturer/ })).not.toBeNull();
    fireEvent.click(screen.getByRole("checkbox", { name: "Manufacturer" }));
    expect(screen.queryByRole("columnheader", { name: /Manufacturer/ })).toBeNull();
  });

  it("copies the visible lines as CSV", async () => {
    await i18n.changeLanguage("en");
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    render(<BomTable bom={bom} onSelect={() => undefined} />);
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "100k" } });
    fireEvent.click(screen.getByRole("button", { name: /Copy CSV/ }));
    expect(writeText).toHaveBeenCalledOnce();
    const csv = writeText.mock.calls[0]?.[0] as string;
    expect(csv.split("\n")).toHaveLength(2);
    expect(csv).toContain("100k");
  });

  it("renders only a window of a very large BOM", async () => {
    await i18n.changeLanguage("en");
    const big = { items: Array.from({ length: 5000 }, (_, i) => mk(i + 1, `v${i}`)), findings: [] };
    render(<BomTable bom={big as never} onSelect={() => undefined} />);
    expect(dataRows().length).toBeGreaterThan(0);
    expect(dataRows().length).toBeLessThan(100);
    expect(within(screen.getByRole("table")).getAllByRole("columnheader").length).toBeGreaterThan(
      3,
    );
  });

  describe("keyboard navigation", () => {
    const five = {
      items: [1, 2, 3, 4, 5].map((n) => mk(n, `v${n}`)),
      findings: [],
    } as never;
    const selectedLines = () =>
      dataRows()
        .filter((r) => r.getAttribute("aria-selected") === "true")
        .map((r) => r.getAttribute("data-line"));
    const press = (key: string, init: Partial<KeyboardEventInit> = {}) =>
      fireEvent.keyDown(document.activeElement ?? document.body, { key, ...init });

    it("j three times selects the fourth line", async () => {
      await i18n.changeLanguage("en");
      render(<BomTable bom={five} onSelect={() => undefined} />);
      dataRows()[0]?.focus();
      press("j");
      press("j");
      press("j");
      expect(selectedLines()).toEqual(["4"]);
      expect(document.activeElement?.getAttribute("data-line")).toBe("4");
    });

    it("ArrowDown and ArrowUp move the selection like j and k", async () => {
      await i18n.changeLanguage("en");
      render(<BomTable bom={five} onSelect={() => undefined} />);
      dataRows()[0]?.focus();
      press("ArrowDown");
      press("ArrowDown");
      expect(selectedLines()).toEqual(["3"]);
      press("ArrowUp");
      expect(selectedLines()).toEqual(["2"]);
    });

    it("k does not go above the first line, j does not pass the last", async () => {
      await i18n.changeLanguage("en");
      render(<BomTable bom={five} onSelect={() => undefined} />);
      dataRows()[0]?.focus();
      press("k");
      press("k");
      expect(selectedLines()).toEqual(["1"]);
      for (let i = 0; i < 9; i++) press("j");
      expect(selectedLines()).toEqual(["5"]);
    });

    it("Enter opens the panel for the selected line", async () => {
      await i18n.changeLanguage("en");
      const onSelect = vi.fn();
      render(<BomTable bom={five} onSelect={onSelect} />);
      dataRows()[0]?.focus();
      press("j");
      press("Enter");
      expect(onSelect).toHaveBeenCalledTimes(1);
      expect(onSelect).toHaveBeenCalledWith(2);
    });

    it("keys are ignored while typing in an input", async () => {
      await i18n.changeLanguage("en");
      const onSelect = vi.fn();
      render(<BomTable bom={five} onSelect={onSelect} />);
      dataRows()[0]?.focus();
      const box = screen.getByRole("searchbox");
      box.focus();
      fireEvent.keyDown(box, { key: "j" });
      fireEvent.keyDown(box, { key: "Enter" });
      fireEvent.keyDown(box, { key: "?" });
      expect(selectedLines()).toEqual([]);
      expect(onSelect).not.toHaveBeenCalled();
      expect(screen.queryByRole("dialog")).toBeNull();
    });

    it("ignores keys pressed with Ctrl, Meta or Alt", async () => {
      await i18n.changeLanguage("en");
      render(<BomTable bom={five} onSelect={() => undefined} />);
      dataRows()[0]?.focus();
      press("j", { ctrlKey: true });
      press("j", { metaKey: true });
      press("j", { altKey: true });
      expect(selectedLines()).toEqual([]);
    });

    it("? opens an accessible shortcuts help and Escape closes it", async () => {
      await i18n.changeLanguage("en");
      render(<BomTable bom={five} onSelect={() => undefined} />);
      dataRows()[0]?.focus();
      press("?");
      const dialog = screen.getByRole("dialog", { name: "Keyboard shortcuts" });
      expect(within(dialog).getByText(/next line/i)).not.toBeNull();
      press("Escape");
      expect(screen.queryByRole("dialog")).toBeNull();
    });
  });
});

describe("BomTable review queue", () => {
  const rev = [
    mk(1, "10k", "B"), // complete
    mk(2, "1k", "C"), // warning finding
    { ...mk(3, "100k", ""), manufacturer: "" }, // empty mpn and manufacturer
    mk(4, "", "D"), // empty value
    mk(5, "2k", "E"), // complete
  ];
  const queue = {
    items: rev,
    findings: [{ rule_id: "r", line: 2, message: "m", severity: "warning" }],
  } as never;
  const press = (key: string) => {
    const el = document.activeElement ?? document.body;
    fireEvent.keyDown(el, { key });
  };

  it("filters to the lines that need review and shows their count on the button", async () => {
    await i18n.changeLanguage("en");
    render(<BomTable bom={queue} onSelect={() => undefined} />);
    const button = screen.getByRole("button", { name: /Needs review/ });
    expect(within(button).getByText("3")).toBeTruthy();
    fireEvent.click(button);
    expect(button.getAttribute("aria-pressed")).toBe("true");
    expect(lines()).toEqual(["2", "3", "4"]);
  });

  it("j and k move within the filtered lines only", async () => {
    await i18n.changeLanguage("en");
    render(<BomTable bom={queue} onSelect={() => undefined} />);
    fireEvent.click(screen.getByRole("button", { name: /Needs review/ }));
    dataRows()[0]?.focus();
    press("j");
    expect(document.activeElement?.getAttribute("data-line")).toBe("3");
    press("j");
    expect(document.activeElement?.getAttribute("data-line")).toBe("4");
    press("j"); // line 5 is complete: not part of the queue
    expect(document.activeElement?.getAttribute("data-line")).toBe("4");
    press("k");
    expect(document.activeElement?.getAttribute("data-line")).toBe("3");
  });
});

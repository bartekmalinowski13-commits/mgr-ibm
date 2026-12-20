import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import i18n from "../lib/i18n";
import { ParseReport } from "./ParseReport";

afterEach(cleanup);

const parsed = {
  design: "ecg",
  format: "kicad",
  components: 120,
  confidence: 0.9,
  limitations: ["Hierarchical sheet power.kicad_sch not found", "Fields were not resolved"],
};

describe("ParseReport", () => {
  it("shows format, components, confidence and the limitations of a parsed file", async () => {
    await i18n.changeLanguage("en");
    render(<ParseReport status="parsed" summary={parsed} />);
    const details = screen.getByTestId("parse-report");
    expect(details.hasAttribute("open")).toBe(false); // collapsed by default
    fireEvent.click(within(details).getByText(/Parse report/));
    expect(within(details).getByText("kicad")).toBeTruthy();
    expect(within(details).getByText("120")).toBeTruthy();
    expect(within(details).getByText("0.9")).toBeTruthy();
    expect(within(details).getAllByRole("listitem")).toHaveLength(2);
    expect(within(details).getByText(/power.kicad_sch not found/)).toBeTruthy();
  });

  it("lists at most 20 limitations and says how many were left out", async () => {
    await i18n.changeLanguage("en");
    const many = Array.from({ length: 25 }, (_, i) => `limit ${i}`);
    render(<ParseReport status="parsed" summary={{ ...parsed, limitations: many }} />);
    expect(screen.getAllByRole("listitem")).toHaveLength(20);
    expect(screen.getByText(/5 more/)).toBeTruthy();
  });

  it("says there are no limitations when the list is empty", async () => {
    await i18n.changeLanguage("en");
    render(<ParseReport status="parsed" summary={{ ...parsed, limitations: [] }} />);
    expect(screen.getByText(/No limitations reported/)).toBeTruthy();
  });

  it("shows the generic message for a failed file, never the raw parser text", async () => {
    await i18n.changeLanguage("en");
    render(
      <ParseReport
        status="failed"
        summary={{ error: "parse_error", message: "Traceback: secret internals" }}
      />,
    );
    expect(screen.getByText(/could not be read/i)).toBeTruthy();
    expect(screen.queryByText(/Traceback/)).toBeNull();
    expect(screen.getByText("parse_error")).toBeTruthy();
  });

  it("is absent while the file is still being checked", async () => {
    const { container } = render(<ParseReport status="uploaded" summary={{}} />);
    expect(container.firstChild).toBeNull();
  });

  it("copes with a summary of unexpected shape", async () => {
    await i18n.changeLanguage("en");
    render(<ParseReport status="parsed" summary={{ components: "many", limitations: "x" }} />);
    expect(screen.getByTestId("parse-report")).toBeTruthy();
  });
});

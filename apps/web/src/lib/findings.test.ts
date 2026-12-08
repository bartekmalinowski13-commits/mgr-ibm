import i18n from "i18next";
import { beforeAll, describe, expect, it } from "vitest";
import "./i18n";
import { fieldLabel, findingMessage, rationaleText } from "./findings";

const t = (lng: string) => i18n.getFixedT(lng);
const f = (rule_id: string, message: string, params?: Record<string, unknown>) => ({
  rule_id,
  message,
  severity: "warning" as const,
  refdes: [],
  ...(params ? { params } : {}),
});

beforeAll(async () => {
  await i18n.loadLanguages(["pl", "en"]);
});

describe("findingMessage", () => {
  it("renders a rule message in Polish from its params", () => {
    const text = findingMessage(
      f("quantity.matches_refdes", "quantity 3 but 1 designators", { quantity: 3, count: 1 }),
      t("pl"),
    );
    expect(text).toContain("3");
    expect(text).not.toContain("designators");
  });

  it("renders messages without params from the rule id alone", () => {
    expect(findingMessage(f("mpn.present", "no manufacturer part number"), t("pl"))).not.toMatch(
      /manufacturer part number/,
    );
  });

  it("adds the defibrillation clause only when the device needs it", () => {
    const base = { applied_part: "BF" };
    const plain = findingMessage(
      f("iec60601.patient_connector", "x", { ...base, defib: false }),
      t("pl"),
    );
    const defib = findingMessage(
      f("iec60601.patient_connector", "x", { ...base, defib: true }),
      t("pl"),
    );
    expect(plain).toContain("BF");
    expect(defib.length).toBeGreaterThan(plain.length);
  });

  it("keeps the stored text when the message needs params an older run did not save", () => {
    const old = "quantity 3 but 1 designators";
    expect(findingMessage(f("quantity.matches_refdes", old), t("pl"))).toBe(old);
  });

  it("keeps the text of findings written by an agent (already in the run's language)", () => {
    const llm = "Kondensatory w obwodzie pacjenta";
    expect(findingMessage(f("agent", llm), t("pl"))).toBe(llm);
  });

  it("reads the same in English as the backend wrote it", () => {
    expect(
      findingMessage(
        f("quantity.matches_refdes", "quantity 3 but 1 designators", { quantity: 3, count: 1 }),
        t("en"),
      ),
    ).toBe("Quantity 3, but 1 designators.");
  });
});

describe("fieldLabel", () => {
  it("names BOM fields in the UI language", () => {
    expect(fieldLabel("quantity", t("pl"))).toBe("Ilość");
    expect(fieldLabel("mpn", t("pl"))).toBe("MPN");
    expect(fieldLabel("unknown_field", t("pl"))).toBe("unknown_field");
  });
});

describe("rationaleText", () => {
  const rule = {
    kind: "rule",
    rule_id: "bom.normalize_group",
    rationale: "grouped by kind, value, footprint, MPN, DNP",
  };

  it("shows a rule's fixed rationale in the UI language", () => {
    expect(rationaleText(rule, t("pl"))).not.toMatch(/grouped by/);
    expect(rationaleText(rule, t("en"))).toBe("Grouped by kind, value, footprint, MPN and DNP.");
  });

  it("keeps an agent's rationale and an unknown rule's text as written", () => {
    expect(rationaleText({ kind: "agent", rationale: "Wybrano X7R" }, t("pl"))).toBe("Wybrano X7R");
    expect(rationaleText({ ...rule, rule_id: "new.rule" }, t("pl"))).toBe(rule.rationale);
  });
});

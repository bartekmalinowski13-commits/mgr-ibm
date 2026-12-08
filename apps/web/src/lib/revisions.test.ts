import { describe, expect, it } from "vitest";
import i18n from "./i18n";
import { revisionName } from "./revisions";

describe("revisionName", () => {
  it("spells a default label as a version", async () => {
    await i18n.changeLanguage("en");
    expect(revisionName("v3", i18n.t)).toBe("version 3");
    await i18n.changeLanguage("pl");
    expect(revisionName("v1", i18n.t)).toBe("wersja 1");
  });

  it("keeps a custom label verbatim", async () => {
    await i18n.changeLanguage("en");
    expect(revisionName("rev C", i18n.t)).toBe("rev C");
    expect(revisionName("v1.2", i18n.t)).toBe("v1.2");
    expect(revisionName("v3b", i18n.t)).toBe("v3b");
  });

  it("says 'before versions' when the run has no version", async () => {
    await i18n.changeLanguage("en");
    expect(revisionName(null, i18n.t)).toBe("before versions");
    await i18n.changeLanguage("pl");
    expect(revisionName(undefined, i18n.t)).toBe("sprzed wersji");
  });
});

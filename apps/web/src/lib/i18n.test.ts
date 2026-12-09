import { afterEach, describe, expect, it, vi } from "vitest";
import de from "../locales/de.json";
import en from "../locales/en.json";
import pl from "../locales/pl.json";
import i18n from "./i18n";

type Tree = { [key: string]: string | Tree };

function leaves(node: Tree, prefix = ""): Map<string, string> {
  const out = new Map<string, string>();
  for (const [key, value] of Object.entries(node)) {
    const path = prefix + key;
    if (typeof value === "string") out.set(path, value);
    else for (const [p, v] of leaves(value, `${path}.`)) out.set(p, v);
  }
  return out;
}

const placeholders = (text: string) =>
  [...new Set([...text.matchAll(/\{\{\s*([^}\s]+)\s*\}\}/g)].map((m) => m[1]))].sort().join(",");

const EN = leaves(en as Tree);
const LOCALES = { pl: leaves(pl as Tree), de: leaves(de as Tree) };

afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage("pl"); // writes the choice to storage, so clear afterwards
  localStorage.clear();
});

describe("locale key parity", () => {
  it.each(Object.entries(LOCALES))("every English key exists in %s", (_name, keys) => {
    const missing = [...EN.keys()].filter((k) => !keys.has(k));
    expect(missing).toEqual([]);
  });

  it.each(Object.entries(LOCALES))("%s uses the same {{placeholders}} as English", (_n, keys) => {
    const mismatched = [...EN].filter(
      ([k, text]) => keys.has(k) && placeholders(text) !== placeholders(keys.get(k) as string),
    );
    expect(mismatched.map(([k]) => k)).toEqual([]);
  });

  it("German has no keys English lacks and no empty strings", () => {
    expect([...LOCALES.de.keys()].filter((k) => !EN.has(k))).toEqual([]);
    expect([...LOCALES.de].filter(([, v]) => v.trim() === "").map(([k]) => k)).toEqual([]);
  });
});

describe("German UI", () => {
  it("can be selected and renders a known string", async () => {
    await i18n.changeLanguage("de");
    expect(i18n.t("nav.signOut")).toBe((de as Tree & { nav: Tree }).nav.signOut);
    expect(i18n.t("nav.signOut")).not.toBe(en.nav.signOut);
    expect(document.documentElement.lang).toBe("de");
    expect(localStorage.getItem("bomagent.lang")).toBe("de");
  });

  it("interpolates and pluralises", async () => {
    await i18n.changeLanguage("de");
    expect(i18n.t("projects.components", { count: 1 })).toContain("1");
    expect(i18n.t("projects.components", { count: 5 })).toContain("5");
  });

  it("is picked for German browsers and restored from storage", async () => {
    vi.stubGlobal("navigator", { language: "de-AT" });
    vi.resetModules();
    const fresh = (await import("./i18n")).default;
    expect(fresh.language).toBe("de");

    localStorage.clear();
    vi.stubGlobal("navigator", { language: "fr-FR" });
    localStorage.setItem("bomagent.lang", "de");
    vi.resetModules();
    expect((await import("./i18n")).default.language).toBe("de");
  });

  it("keeps English for other browsers and Polish for Polish ones", async () => {
    vi.stubGlobal("navigator", { language: "fr-FR" });
    vi.resetModules();
    expect((await import("./i18n")).default.language).toBe("en");
    localStorage.clear(); // the previous load stored its own choice
    vi.stubGlobal("navigator", { language: "pl-PL" });
    vi.resetModules();
    expect((await import("./i18n")).default.language).toBe("pl");
  });

  it("cycles pl -> en -> de -> pl", async () => {
    const { nextLanguage } = await import("./i18n");
    expect([
      nextLanguage("pl"),
      nextLanguage("en"),
      nextLanguage("de"),
      nextLanguage("xx"),
    ]).toEqual(["en", "de", "pl", "pl"]);
  });
});

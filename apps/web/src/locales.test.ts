import { readdirSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import en from "./locales/en.json";
import pl from "./locales/pl.json";

const sources = readdirSync(__dirname, { recursive: true, encoding: "utf8" }).filter(
  (f) => /\.tsx?$/.test(f) && !/\.test\.tsx?$/.test(f),
);
const literal = /(?<![\w.])(?:i18n\.)?t\(\s*"([^"]+)"/g;
const used = [
  ...new Set(
    sources.flatMap((f) =>
      [...readFileSync(resolve(__dirname, f), "utf8").matchAll(literal)].map((m) => m[1] as string),
    ),
  ),
];

function has(catalogue: unknown, key: string): boolean {
  const parts = key.split(".");
  const leaf = parts.pop() as string;
  let node = catalogue as Record<string, unknown> | undefined;
  for (const p of parts) node = node?.[p] as Record<string, unknown> | undefined;
  return [leaf, `${leaf}_other`].some((k) => typeof node?.[k] === "string");
}

describe("translation keys", () => {
  it('finds the literal t("...") calls of the app', () => {
    expect(used.length).toBeGreaterThan(200);
  });

  it.each([
    ["pl", pl],
    ["en", en],
  ])("every literal key exists in %s", (_lang, catalogue) => {
    expect(used.filter((k) => !has(catalogue, k))).toEqual([]);
  });
});

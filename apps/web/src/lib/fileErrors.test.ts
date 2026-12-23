import { readdirSync, readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { describe, expect, it } from "vitest";
import en from "../locales/en.json";
import pl from "../locales/pl.json";

const repo = resolve(__dirname, "../../../..");
const python = (dir: string): string[] =>
  readdirSync(join(repo, dir), { recursive: true, encoding: "utf8" })
    .filter((f) => f.endsWith(".py"))
    .map((f) => join(repo, dir, f));

/** Every way the parsers, the ingest worker and the maintenance sweep name a file error. */
const PATTERNS = [
  /\bcode(?:: str)?\s*=\s*"([a-z0-9]+\.[a-z0-9_]+)"/g,
  /"code": "([a-z0-9]+\.[a-z0-9_]+)"/g,
  /_ERROR = "([a-z0-9]+\.[a-z0-9_]+)"/g,
  /"(unsupported\.[a-z0-9_]+)"/g,
];
const codes = [
  ...new Set(
    [
      ...python("packages/py/cad-parsers/src"),
      ...python("services/ingest-worker/src"),
      join(repo, "services/api/src/bomagent_api/maintenance.py"),
    ].flatMap((file) => {
      const source = readFileSync(file, "utf8");
      return PATTERNS.flatMap((p) => [...source.matchAll(p)].map((m) => m[1] as string));
    }),
  ),
].sort();

const message = (catalogue: typeof pl | typeof en, code: string): unknown =>
  code
    .split(".")
    .reduce<unknown>(
      (node, part) => (node as Record<string, unknown> | undefined)?.[part],
      (catalogue.projects as Record<string, unknown>).fileErrors,
    );

describe("rejected file reasons (TP-4)", () => {
  it("reads the codes from the Python sources", () => {
    for (const known of [
      "file.rejected",
      "file.scan_failed",
      "ingest.timeout",
      "unsupported.unknown",
      "parse.failed",
      "parse.resource_limit",
      "kicad.ambiguous_root",
    ])
      expect(codes).toContain(known);
  });

  it.each([
    ["pl", pl],
    ["en", en],
  ])("every code has a message in %s", (_lang, catalogue) => {
    expect(codes.filter((c) => typeof message(catalogue, c) !== "string")).toEqual([]);
  });
});

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const web = resolve(__dirname, "..");

describe("favicon (TP-12)", () => {
  it("is the BMP mark, so the browser does not ask for a missing /favicon.ico", () => {
    const html = readFileSync(resolve(web, "index.html"), "utf8");
    expect(html).toContain('<link rel="icon" type="image/svg+xml" href="/favicon.svg" />');
    expect(readFileSync(resolve(web, "public/favicon.svg"), "utf8")).toContain("BMP");
    // biome (noSvgWithoutTitle) and assistive technology want the mark named
    expect(readFileSync(resolve(web, "public/favicon.svg"), "utf8")).toContain(
      "<title>BMP</title>",
    );
  });
});

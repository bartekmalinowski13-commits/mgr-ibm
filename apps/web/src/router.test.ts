import { describe, expect, it } from "vitest";
import { router, runRoute } from "./router";

const root = router.routeTree;

describe("run route (M-1)", () => {
  it("remounts the run screen when the run id changes (no stale live state after Rerun)", () => {
    const deps = runRoute.options.remountDeps as
      | ((opts: { params: { runId: string } }) => unknown)
      | undefined;
    expect(deps).toBeTypeOf("function");
    const a = deps?.({ params: { runId: "a" } });
    const b = deps?.({ params: { runId: "b" } });
    expect(JSON.stringify(a)).not.toBe(JSON.stringify(b));
  });
});

describe("unknown address (FE-9)", () => {
  it("has its own not-found screen instead of the router's English default", () => {
    expect(root.options.notFoundComponent).toBeTypeOf("function");
  });
});

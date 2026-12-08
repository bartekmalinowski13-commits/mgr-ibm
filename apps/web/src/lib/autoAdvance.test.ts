import { describe, expect, it } from "vitest";
import { nextAfterFinish } from "./autoAdvance";

const a = (status: string) => ({ id: "run-a", variant: "A", status });
const b = (status: string) => ({ id: "run-b", variant: "B", status });

describe("nextAfterFinish", () => {
  it("opens the comparison once both variants the user watched are completed", () => {
    expect(
      nextAfterFinish({
        watched: true,
        siblingsKnown: true,
        runs: [b("completed"), a("completed")],
      }),
    ).toEqual({ to: "compare", a: "run-a", b: "run-b" });
  });

  it("waits while one variant of the pair is still going", () => {
    expect(
      nextAfterFinish({ watched: true, siblingsKnown: true, runs: [a("completed"), b("running")] }),
    ).toBeUndefined();
  });

  it("stays on the run when a variant failed or ran out of budget", () => {
    for (const st of ["failed", "budget_exceeded"])
      expect(
        nextAfterFinish({ watched: true, siblingsKnown: true, runs: [a("completed"), b(st)] }),
      ).toBeUndefined();
  });

  it("opens the BOM of a single run the user watched finish", () => {
    expect(nextAfterFinish({ watched: true, siblingsKnown: true, runs: [a("completed")] })).toEqual(
      {
        to: "bom",
        runId: "run-a",
      },
    );
  });

  it("does not open the BOM before it is known that the run has no sibling", () => {
    expect(
      nextAfterFinish({ watched: true, siblingsKnown: false, runs: [a("completed")] }),
    ).toBeUndefined();
  });

  it("never moves the user away from a run that was already finished when opened", () => {
    expect(
      nextAfterFinish({
        watched: false,
        siblingsKnown: true,
        runs: [a("completed"), b("completed")],
      }),
    ).toBeUndefined();
    expect(
      nextAfterFinish({ watched: false, siblingsKnown: true, runs: [a("completed")] }),
    ).toBeUndefined();
  });
});

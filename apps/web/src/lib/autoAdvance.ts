/** Where the live run view takes the user once the runs they were watching finish. */
export type Advance = { to: "compare"; a: string; b: string } | { to: "bom"; runId: string };

type RunState = { id: string; variant: string; status: string };

/**
 * The next screen after a run the user watched has finished.
 *
 * - "Both and compare": both variants completed -> the A/B comparison.
 * - One variant completed -> its BOM, but only once the project's runs are loaded, so a pair
 *   whose sibling is not known yet is not mistaken for a single run.
 * - A failed, cancelled or over-budget run keeps the user on the run view to read why.
 * - A run that was already finished when the user opened it never moves them anywhere.
 */
export function nextAfterFinish(input: {
  watched: boolean;
  siblingsKnown: boolean;
  runs: RunState[];
}): Advance | undefined {
  const { watched, siblingsKnown, runs } = input;
  if (!watched || !runs.every((r) => r.status === "completed")) return undefined;
  const a = runs.find((r) => r.variant === "A");
  const b = runs.find((r) => r.variant === "B");
  if (runs.length === 2 && a && b) return { to: "compare", a: a.id, b: b.id };
  const only = runs[0];
  if (runs.length === 1 && only && siblingsKnown) return { to: "bom", runId: only.id };
  return undefined;
}

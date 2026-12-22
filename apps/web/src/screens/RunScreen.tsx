import {
  Button,
  buttonClass,
  cn,
  ProvenanceGlyph,
  TitleBlock,
  VariantChip,
  ViaTimeline,
  type ViaTrack,
} from "@bomagent/ui";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  ApiError,
  api,
  call,
  problemMessage,
  type RunProgress,
  type Schemas,
  streamRun,
} from "../lib/api";
import { currentStatus, isTerminal, nextAfterFinish, overallStatus } from "../lib/autoAdvance";
import { formatDate, formatDuration, formatNumber } from "../lib/format";
import { useIntentKeys } from "../lib/idempotency";
import { SheetSlot, usePageTitle } from "../lib/layout";
import { formatEur } from "../lib/provenance";
import { useModelLabel, useProjects, useRuns } from "../lib/queries";
import { revisionName } from "../lib/revisions";
import { useSession } from "../lib/session";
import {
  collapseTrace,
  currentStage,
  executorKey,
  nodeName,
  type StageState,
  stageStates,
  stageTime,
  type TraceStep,
} from "../lib/stages";
import { useToast } from "../lib/toast";
import { runRoute } from "../router";
import { LoadError, RunStatus, Skeleton } from "./common";

/** The API marks a cancelled run as failed with this error text. */
const CANCELLED = "cancelled by user";
/** Runs of "both and compare" are created one after the other for the same project. */
const SIBLING_WINDOW_MS = 120_000;
/**
 * Poll intervals of a run that is not over. While its event stream is healthy the polls are
 * only a safety net; once the stream ended early they are how the view follows the run. They
 * share the API's limit of requests per minute and user with every other tab.
 */
const POLL = {
  live: { run: 10_000, list: 10_000, trace: 10_000 },
  dropped: { run: 3_000, list: 5_000, trace: 5_000 },
} as const;

type Run = Schemas["Run"];

/** Live state of one run: SSE progress while it runs, the step trace (polled while running);
 * ``dropped``: the stream ended although the run may still be going. */
function useLiveRun(run: Run | undefined) {
  const { orgId } = useSession();
  const queryClient = useQueryClient();
  const [live, setLive] = useState<RunProgress>();
  const [seen, setSeen] = useState<{ step: string; at: number }[]>([]);
  const [droppedId, setDroppedId] = useState<string>();
  const id = run?.id;
  const dropped = !!id && droppedId === id;
  const terminal = !run || isTerminal(run.status);
  useEffect(() => {
    if (!id || terminal) return;
    const ctrl = new AbortController();
    void streamRun(
      id,
      (p) => {
        setLive(p);
        const step = p.step ? nodeName(p.step) : undefined;
        if (step)
          setSeen((prev) =>
            prev.some((e) => e.step === step) ? prev : [...prev, { step, at: Date.now() }],
          );
      },
      ctrl.signal,
    )
      .then((final) => {
        // the stream ends with the run's final status: without it the last progress event
        // ("running") stays, and the sibling of a pair (read from the runs list) looked
        // unfinished for good, so "both" never reached the comparison. "shutdown" and
        // "forbidden" only say why the stream ended, not what happened to the run.
        if (final && isTerminal(final))
          setLive((prev) => ({ ...(prev ?? {}), status: final }) as RunProgress);
        else setDroppedId(id);
        void queryClient.invalidateQueries({ queryKey: ["run", orgId, id] });
        void queryClient.invalidateQueries({ queryKey: ["runs"] });
      })
      .catch(() => {
        if (!ctrl.signal.aborted) setDroppedId(id);
      });
    return () => ctrl.abort();
  }, [id, terminal, orgId, queryClient]);
  const status = currentStatus(run?.status, live?.status);
  const trace = useQuery({
    queryKey: ["trace", orgId, id],
    queryFn: () =>
      call(api.GET("/v1/runs/{run_id}/trace", { params: { path: { run_id: id ?? "" } } })),
    enabled: !!id,
    refetchInterval: status === "running" ? POLL[dropped ? "dropped" : "live"].trace : false,
  });
  // one last read once the run is over: the last poll may predate the final steps
  const finished = !!status && isTerminal(status);
  const wasUnfinished = useRef(false);
  useEffect(() => {
    if (!finished) wasUnfinished.current = !!status;
    else if (wasUnfinished.current) {
      wasUnfinished.current = false;
      void queryClient.invalidateQueries({ queryKey: ["trace", orgId, id] });
    }
  }, [finished, status, orgId, id, queryClient]);
  return { status, live, seen, dropped, trace: (trace.data ?? []) as TraceStep[] };
}

export function RunScreen() {
  const { runId } = runRoute.useParams();
  const { t, i18n } = useTranslation();
  const { orgId } = useSession();
  const toast = useToast();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const keys = useIntentKeys();
  const modelLabel = useModelLabel();
  const [rerunning, setRerunning] = useState(false);
  const [dropped, setDropped] = useState({ main: false, any: false });
  const run = useQuery({
    queryKey: ["run", orgId, runId],
    queryFn: () => call(api.GET("/v1/runs/{run_id}", { params: { path: { run_id: runId } } })),
    // the event stream can end early (deploy, timeout, network): poll until the run is over
    refetchInterval: (q) =>
      q.state.data && !isTerminal(q.state.data.status)
        ? POLL[dropped.main ? "dropped" : "live"].run
        : false,
  });
  const projects = useProjects();
  const projectRuns = useRuns(
    run.data?.project_id,
    POLL[dropped.any ? "dropped" : "live"].list,
  );
  const project = projects.data?.items.find((p) => p.id === run.data?.project_id);
  // the other variant started together with this run ("both and compare")
  const sibling = useMemo(() => {
    const me = run.data;
    if (!me) return undefined;
    const at = Date.parse(me.created_at);
    const gap = (r: Run) => Math.abs(Date.parse(r.created_at) - at);
    // the closest run of the other variant, with the same model, design version and
    // knowledge-base snapshot: only then is "same project, same knowledge, same model" a true statement
    return (projectRuns.data?.items ?? [])
      .filter(
        (r) =>
          r.id !== me.id &&
          r.variant !== me.variant &&
          r.model_id === me.model_id &&
          (r.revision_id ?? null) === (me.revision_id ?? null) &&
          (r.kb_snapshot_id ?? null) === (me.kb_snapshot_id ?? null) &&
          gap(r) < SIBLING_WINDOW_MS,
      )
      .sort((x, y) => gap(x) - gap(y))[0];
  }, [run.data, projectRuns.data]);
  const main = useLiveRun(run.data);
  const other = useLiveRun(sibling);
  useEffect(() => {
    setDropped({ main: main.dropped, any: main.dropped || other.dropped });
  }, [main.dropped, other.dropped]);
  // a run the user watched finish moves them on: "both" -> the comparison, one variant -> its BOM
  const watched = useRef(false);
  const advanced = useRef(false);
  const statusMain = main.status ?? run.data?.status;
  const statusOther = other.status ?? sibling?.status;
  const siblingsKnown = projectRuns.isSuccess;
  // only the live stream proves the run was still going while this view was open: the query
  // cache can still say "running" after Back from the BOM, which must not redirect again
  const liveMain = main.live?.status;
  const liveOther = other.live?.status;
  useEffect(() => {
    const me = run.data;
    if (!me || !statusMain || advanced.current) return;
    const watching = [
      { id: me.id, variant: me.variant, status: statusMain },
      ...(sibling && statusOther
        ? [{ id: sibling.id, variant: sibling.variant, status: statusOther }]
        : []),
    ];
    if ([liveMain, liveOther].some((s) => s && !isTerminal(s))) watched.current = true;
    const next = nextAfterFinish({ watched: watched.current, siblingsKnown, runs: watching });
    if (!next) return;
    advanced.current = true;
    if (next.to === "compare") {
      toast(t("run.autoCompare"));
      void navigate({
        to: "/projects/$projectId/compare",
        params: { projectId: me.project_id },
        search: { a: next.a, b: next.b },
      });
    } else {
      toast(t("run.autoBom"));
      void navigate({ to: "/runs/$runId/bom", params: { runId: next.runId } });
    }
  }, [
    run.data,
    sibling,
    statusMain,
    statusOther,
    liveMain,
    liveOther,
    siblingsKnown,
    navigate,
    toast,
    t,
  ]);
  const short = runId.slice(0, 8);
  usePageTitle(t("run.heading", { id: short }));

  const lang = i18n.language;
  if (run.isPending) return <Skeleton rows={4} />;
  // a failed poll keeps the last known run on screen
  if (run.isError && !run.data)
    return <LoadError error={run.error} onRetry={() => void run.refetch()} />;

  const pairs = [
    { run: run.data, live: main },
    ...(sibling ? [{ run: sibling, live: other }] : []),
  ].sort((a, b) => a.run.variant.localeCompare(b.run.variant));
  const status = main.status ?? run.data.status;
  // the chip and the actions speak for both runs: "both" is not done while one still goes
  const overall = overallStatus(
    status,
    pairs.map((p) => p.live.status ?? p.run.status),
  );
  const active = !isTerminal(overall);
  const cancelled = status === "failed" && run.data.error === CANCELLED;

  const states = new Map(
    pairs.map((p) => [
      p.run.id,
      stageStates(p.live.status ?? p.run.status, p.live.trace, p.live.live?.step),
    ]),
  );

  const cancel = async () => {
    if (!window.confirm(t("run.confirmCancel"))) return;
    // "both and compare" is one intent: stopping it stops every run of the pair still going
    const going = pairs.filter((p) => {
      const st = p.live.status ?? p.run.status;
      return st === "queued" || st === "running";
    });
    // each on its own: a run that has just finished (409) must not keep the other one going
    const results = await Promise.allSettled(
      going.map((p) =>
        call(api.POST("/v1/runs/{run_id}/cancel", { params: { path: { run_id: p.run.id } } })),
      ),
    );
    for (const p of going)
      await queryClient.invalidateQueries({ queryKey: ["run", orgId, p.run.id] });
    await queryClient.invalidateQueries({ queryKey: ["runs"] });
    const failed = results.find(
      (r): r is PromiseRejectedResult =>
        r.status === "rejected" && !(r.reason instanceof ApiError && r.reason.status === 409),
    );
    if (failed) toast(problemMessage(failed.reason), "error");
    else if (results.some((r) => r.status === "fulfilled")) toast(t("run.cancelled"));
  };

  const rerun = async () => {
    if (rerunning) return;
    setRerunning(true);
    try {
      const next = await call(
        api.POST("/v1/runs/{run_id}/rerun", {
          params: { path: { run_id: runId } },
          // a retry after an error replays the same rerun instead of starting another one
          headers: { "Idempotency-Key": keys.keyFor(`rerun:${runId}`, runId) },
        }),
      );
      keys.done(`rerun:${runId}`);
      await queryClient.invalidateQueries({ queryKey: ["runs"] });
      // a run freezes the version it reads (ADR-0021): refresh versions and their files
      await queryClient.invalidateQueries({ queryKey: ["revisions"] });
      await queryClient.invalidateQueries({ queryKey: ["files"] });
      toast(t("run.rerunStarted"));
      await navigate({ to: "/runs/$runId", params: { runId: next.id } });
    } catch (err) {
      toast(problemMessage(err), "error");
    } finally {
      setRerunning(false);
    }
  };

  const tracks: ViaTrack[] = pairs.map(({ run: r }) => ({
    label: t(`variants.${r.variant}`, { defaultValue: r.variant }),
    tone: r.variant === "A" ? "llm" : "rule",
    steps: (states.get(r.id) ?? []).map((s) => ({
      name: t(`run.stages.${s.stage}`),
      state: s.state,
      time: stageTime(s, t("run.via.running")),
      executor: t(`run.executors.${executorKey(r.variant, s)}`),
    })),
  }));

  const bothDone =
    pairs.length === 2 && pairs.every((p) => (p.live.status ?? p.run.status) === "completed");
  const runA = pairs.find((p) => p.run.variant === "A")?.run;
  const runB = pairs.find((p) => p.run.variant === "B")?.run;

  return (
    <>
      <SheetSlot name="crumbs">
        <Link to="/runs" className="hover:text-ink hover:underline">
          {t("nav.runs")}
        </Link>
        <span aria-hidden>/</span>
        {project ? (
          <>
            <Link
              to="/projects/$projectId"
              params={{ projectId: project.id }}
              className="hover:text-ink hover:underline"
            >
              {project.name}
            </Link>
            <span className="text-muted">{revisionName(run.data.revision_label, t)}</span>
            <span aria-hidden>/</span>
          </>
        ) : null}
      </SheetSlot>
      <SheetSlot name="chips">
        {pairs.map((p) => (
          <VariantChip
            key={p.run.id}
            variant={p.run.variant}
            label={t(`variants.${p.run.variant}`, { defaultValue: p.run.variant })}
          />
        ))}
        <RunStatus status={overall} />
      </SheetSlot>
      <SheetSlot name="actions">
        {active ? (
          <Button variant="secondary" onClick={() => void cancel()}>
            {t("run.stop")}
          </Button>
        ) : null}
        {!active ? (
          <Button variant="secondary" disabled={rerunning} onClick={() => void rerun()}>
            {t("run.rerun")}
          </Button>
        ) : null}
        {bothDone && runA && runB ? (
          <Link
            to="/projects/$projectId/compare"
            params={{ projectId: run.data.project_id }}
            search={{ a: runA.id, b: runB.id }}
            className={buttonClass("secondary")}
          >
            {t("compare.open")}
          </Link>
        ) : null}
        {status === "completed" || status === "budget_exceeded" ? (
          <Link to="/runs/$runId/bom" params={{ runId }} className={buttonClass("primary")}>
            {t("run.openBom")}
          </Link>
        ) : null}
      </SheetSlot>
      <SheetSlot name="titleBlock">
        <TitleBlock
          label={t("sheet.titleBlock")}
          name={t("run.blockName", { id: short })}
          sheetLabel={t("sheet.number", { n: 2, m: 4 })}
          cells={[
            {
              label: t("titleBlock.project"),
              value: `${project?.name ?? "—"} · ${revisionName(run.data.revision_label, t)}`,
            },
            { label: t("titleBlock.variant"), value: pairs.map((p) => p.run.variant).join(" + ") },
            { label: t("titleBlock.model"), value: modelLabel(run.data.model_id) },
            { label: t("titleBlock.runtime"), value: run.data.runtime },
            {
              label: t("titleBlock.kb"),
              value: run.data.kb_snapshot_id ? run.data.kb_snapshot_id.slice(0, 16) : "—",
            },
            {
              label: t("titleBlock.start"),
              value: formatDate(run.data.started_at ?? run.data.created_at, lang),
            },
          ]}
        />
      </SheetSlot>

      <div className="grid grid-cols-[minmax(0,1fr)] gap-10 xl:grid-cols-[minmax(0,1fr)_minmax(280px,30%)]">
        <div className="flex min-w-0 flex-col gap-10">
          <div>
            <h2 className="max-w-[22ch] font-display text-[34px] sm:text-[44px]">
              {headline(
                t,
                pairs.map((p) => ({
                  variant: p.run.variant,
                  status: p.live.status ?? p.run.status,
                  error: p.run.error,
                  states: states.get(p.run.id) ?? [],
                })),
              )}
            </h2>
            <p className="mt-4 max-w-[62ch] text-[17px] text-muted">
              {pairs.length === 2
                ? t("run.leadBoth")
                : t("run.leadOne", { model: modelLabel(run.data.model_id) })}
            </p>
            {status === "queued" ? <p className="mt-2 text-muted">{t("run.waiting")}</p> : null}
            {cancelled ? (
              <p role="status" className="mt-2 text-muted">
                {t("run.cancelledHelp")}
              </p>
            ) : status === "failed" ? (
              <p role="alert" className="mt-2 text-error">
                {t("run.failedHelp", { error: run.data.error ?? "" })}
              </p>
            ) : null}
          </div>

          <section aria-labelledby="timeline-title">
            <h2 id="timeline-title" className="sr-only">
              {t("run.timeline")}
            </h2>
            <ViaTimeline
              label={t("run.timeline")}
              tracks={tracks}
              stateLabels={{
                done: t("run.via.done"),
                current: t("run.via.current"),
                todo: t("run.via.todo"),
              }}
            />
            <p aria-live="polite" className="sr-only">
              {pairs
                .map((p) => {
                  const now = currentStage(states.get(p.run.id) ?? []);
                  return now ? `${p.run.variant}: ${t(`run.stages.${now}`)}` : "";
                })
                .filter(Boolean)
                .join("; ")}
            </p>
          </section>

          <InputFiles files={run.data.input_files ?? []} />

          <Counters
            rows={pairs.map((p) => ({
              variant: p.run.variant,
              usage:
                (isTerminal(p.live.status ?? p.run.status) ? p.run.usage : p.live.live?.usage) ??
                p.run.usage ??
                {},
            }))}
          />
        </div>

        <Events
          pairs={pairs.map((p) => ({
            run: p.run,
            trace: p.live.trace,
            seen: p.live.seen,
            status: p.live.status ?? p.run.status,
          }))}
        />
      </div>
    </>
  );
}

/** The manifest of design files the run reads (ADR-0021): name and the start of the sha256. */
function InputFiles({ files }: { files: Schemas["RunInputFile"][] }) {
  const { t } = useTranslation();
  if (!files.length) return null;
  return (
    <details className="rounded-control border border-line bg-sheet">
      <summary className="cursor-pointer px-4 py-3 font-medium focus-visible:outline-2 focus-visible:outline-ink">
        {t("revisions.inputFiles", { count: files.length })}
      </summary>
      <ul className="divide-y divide-line border-t border-line">
        {files.map((f) => (
          <li key={f.name} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-2">
            <span className="min-w-0 flex-1 break-all font-mono text-sm">{f.name}</span>
            <span className="font-mono text-sm text-muted" title={f.sha256}>
              {f.sha256.slice(0, 8)}
            </span>
          </li>
        ))}
      </ul>
    </details>
  );
}

type TFn = ReturnType<typeof useTranslation>["t"];

/** The sheet title is a conclusion about where the run(s) are, never a section name. */
function headline(
  t: TFn,
  runs: { variant: string; status: string; error: string | null; states: StageState[] }[],
): string {
  const key = (r: (typeof runs)[number]) => {
    if (r.status === "completed") return "done";
    if (r.status === "queued") return "queued";
    if (r.status === "running") return currentStage(r.states) ?? "finishing";
    if (r.status === "failed") return r.error === CANCELLED ? "cancelled" : "failed";
    return "stopped";
  };
  if (runs.length === 1) {
    const [r] = runs;
    if (!r) return "";
    if (r.status === "failed" && r.error === CANCELLED) return t("run.headline.cancelled");
    if (r.status === "completed") return t("run.headline.completed");
    if (r.status === "failed") return t("run.headline.failed");
    if (r.status === "budget_exceeded") return t("run.headline.budget");
    if (r.status === "queued") return t("run.headline.queued");
    return t("run.headline.one", { variant: r.variant, phrase: t(`run.phrase.${key(r)}`) });
  }
  const rank = (r: (typeof runs)[number]) =>
    r.status === "completed" ? 10 : r.states.filter((s) => s.state === "done").length;
  const [lead, lag] = [...runs].sort((a, b) => rank(b) - rank(a)) as [
    (typeof runs)[number],
    (typeof runs)[number],
  ];
  if (lead.status === "completed" && lag.status === "completed") return t("run.headline.bothDone");
  // two runs that are over alike share a sentence however far each of them got
  if (key(lead) === key(lag) && (rank(lead) === rank(lag) || isTerminal(lag.status)))
    return t("run.headline.same", {
      a: runs[0]?.variant,
      b: runs[1]?.variant,
      phrase: t(`run.phraseBoth.${key(lead)}`),
    });
  // "still" only fits a run that goes on
  return t(`run.headline.${isTerminal(lag.status) ? "split" : "lead"}`, {
    lead: lead.variant,
    leadPhrase: t(`run.phrase.${key(lead)}`),
    lag: lag.variant,
    lagPhrase: t(`run.phrase.${key(lag)}`),
  });
}

function Counters({ rows }: { rows: { variant: string; usage: Record<string, unknown> }[] }) {
  const { t, i18n } = useTranslation();
  const lang = i18n.language;
  const n = (u: Record<string, unknown>, k: string) => Number(u[k] ?? 0);
  return (
    <section aria-labelledby="counters-title">
      <h2 id="counters-title" className="sr-only">
        {t("run.counters")}
      </h2>
      <div className="flex flex-col">
        {rows.map((r) => {
          const cells = [
            { label: t("run.time"), value: formatDuration(n(r.usage, "wall_time_s")) },
            {
              label: t("run.tokens"),
              value: formatNumber(n(r.usage, "input_tokens") + n(r.usage, "output_tokens"), lang),
            },
            { label: t("run.llmCalls"), value: formatNumber(n(r.usage, "llm_calls"), lang) },
            { label: t("run.cost"), value: formatEur(n(r.usage, "cost_eur"), lang) },
          ];
          // phones: variant on its own line, then the four figures 2 by 2
          return (
            <div
              key={r.variant}
              className="grid grid-cols-2 border-t border-line-soft sm:grid-cols-[22%_repeat(4,minmax(0,1fr))]"
            >
              <h3
                className={cn(
                  "col-span-2 py-3 pr-4 text-[17px] font-semibold sm:col-span-1 sm:py-4",
                  r.variant === "A" ? "text-llm" : r.variant === "B" ? "text-rule" : "",
                )}
              >
                <span className="inline-flex items-center gap-2">
                  <ProvenanceGlyph kind={r.variant === "A" ? "agent" : "rule"} />
                  {t("run.variant", { variant: r.variant })}
                </span>
              </h3>
              {cells.map((c) => (
                <dl
                  key={c.label}
                  className="border-line-soft py-2 pr-4 sm:border-l sm:px-4 sm:py-3"
                >
                  <dt className="text-[14px] text-muted">{c.label}</dt>
                  <dd className="font-data text-[17px]">{c.value}</dd>
                </dl>
              ))}
            </div>
          );
        })}
      </div>
    </section>
  );
}

interface EventRow {
  key: string;
  /** real time of the event (live SSE, run end); trace steps have none */
  at?: number;
  /** order inside the run (trace index) for rows without a time */
  seq: number;
  /** what the time column shows */
  label: string;
  variant: string;
  text: string;
}

/**
 * Finished steps, newest first. Live events (SSE) and the run end carry their real time; steps
 * known only from the trace show how long they took, because the trace has no timestamps and
 * parallel steps make any summed clock wrong.
 */
function Events({
  pairs,
}: {
  pairs: { run: Run; trace: TraceStep[]; seen: { step: string; at: number }[]; status: string }[];
}) {
  const { t, i18n } = useTranslation();
  const time = new Intl.DateTimeFormat(i18n.language, {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
  const rows: EventRow[] = [];
  const text = (run: Run, node: string, calls: number) =>
    t(`run.events.${node}`, {
      defaultValue: t("run.events.other", { node }),
      count: calls,
      context: run.variant === "A" ? "a" : undefined,
    });
  for (const { run, trace, seen, status } of pairs) {
    const steps = collapseTrace(trace);
    const nodes = new Set(steps.map((s) => s.node));
    steps.forEach((s, i) => {
      rows.push({
        key: `${run.id}-${i}`,
        seq: i,
        label: formatDuration(s.duration_s),
        variant: run.variant,
        text: text(run, s.node, s.llm_calls),
      });
    });
    for (const e of seen)
      if (!nodes.has(e.step))
        rows.push({
          key: `${run.id}-live-${e.step}`,
          at: e.at,
          seq: steps.length,
          label: time.format(e.at),
          variant: run.variant,
          text: text(run, e.step, 0),
        });
    if (isTerminal(status) && run.finished_at)
      rows.push({
        key: `${run.id}-end`,
        at: Date.parse(run.finished_at),
        seq: Number.MAX_SAFE_INTEGER,
        label: time.format(Date.parse(run.finished_at)),
        variant: run.variant,
        text: t(`run.events.end_${status === "completed" ? "ok" : "stopped"}`, {
          variant: run.variant,
        }),
      });
  }
  // timed rows first (newest first), then trace steps from the latest back
  rows.sort((a, b) =>
    a.at !== undefined || b.at !== undefined
      ? (b.at ?? Number.NEGATIVE_INFINITY) - (a.at ?? Number.NEGATIVE_INFINITY)
      : b.seq - a.seq || a.variant.localeCompare(b.variant),
  );
  return (
    <section
      aria-labelledby="events-title"
      className="xl:-my-8 xl:border-l xl:border-line-soft xl:py-8 xl:pl-8"
    >
      <h2 id="events-title" className="text-[19px] font-semibold">
        {t("run.eventsTitle")}
      </h2>
      {rows.length ? (
        <ol className="mt-4 flex flex-col">
          {rows.map((r) => (
            <li
              key={r.key}
              className="grid grid-cols-[92px_auto_1fr] gap-x-3 border-b border-line-soft py-3 text-[15px]"
            >
              <span className="font-data text-[12.5px] leading-6 text-muted">
                {r.at === undefined ? <span className="sr-only">{t("run.stepTook")} </span> : null}
                {r.label}
              </span>
              <ProvenanceGlyph
                kind={r.variant === "A" ? "agent" : "rule"}
                label={t("run.variant", { variant: r.variant })}
                className="mt-[7px]"
              />
              <span>{r.text}</span>
            </li>
          ))}
        </ol>
      ) : (
        <p className="mt-3 text-muted">{t("run.eventsEmpty")}</p>
      )}
    </section>
  );
}

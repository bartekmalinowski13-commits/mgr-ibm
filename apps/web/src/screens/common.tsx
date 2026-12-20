import { Button, type Status, StatusBadge, VariantChip } from "@bomagent/ui";
import { useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import type { Schemas } from "../lib/api";
import { api, call, problemMessage } from "../lib/api";
import { formatDate } from "../lib/format";
import { useModelLabel, useResearchMode } from "../lib/queries";
import { useToast } from "../lib/toast";

const RUN_STATUS: Record<string, Status> = {
  queued: "pending",
  running: "running",
  completed: "ok",
  failed: "error",
  budget_exceeded: "warn",
};

export function RunStatus({ status }: { status: string }) {
  const { t } = useTranslation();
  return (
    <StatusBadge
      status={RUN_STATUS[status] ?? "pending"}
      label={t(`run.status.${status}`, status)}
    />
  );
}

/**
 * Runs of the organisation or a project. A table from the md breakpoint; below it a list of
 * cards, so a phone shows every field without scrolling sideways.
 */
export function RunTable({
  runs,
  projects,
}: {
  runs: Schemas["Run"][];
  projects?: Map<string, string>;
}) {
  const { t, i18n } = useTranslation();
  const modelLabel = useModelLabel();
  const researchMode = useResearchMode();
  const number = (r: Schemas["Run"]) => (
    <Link
      to="/runs/$runId"
      params={{ runId: r.id }}
      className="inline-flex min-h-10 items-center font-data font-medium underline-offset-4 hover:underline"
    >
      #{r.id.slice(0, 8)}
    </Link>
  );
  const variant = (r: Schemas["Run"]) =>
    researchMode ? (
      <VariantChip
        variant={r.variant === "A" ? "A" : "B"}
        label={t(`variants.${r.variant}`, { defaultValue: r.variant })}
      />
    ) : null;
  return (
    <>
      <ul className="flex flex-col gap-3 md:hidden">
        {runs.map((r) => (
          <li key={r.id} className="rounded-control border border-line bg-sheet p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              {number(r)}
              <RunStatus status={r.status} />
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-2">
              {variant(r)}
              {projects ? (
                <span className="font-semibold">{projects.get(r.project_id) ?? "–"}</span>
              ) : null}
            </div>
            <p className="mt-2 text-sm text-muted">
              {modelLabel(r.model_id)} · {formatDate(r.created_at, i18n.language)}
            </p>
          </li>
        ))}
      </ul>
      <div className="hidden overflow-x-auto rounded-control border border-line bg-sheet md:block">
        <table className="w-full text-left">
          <thead className="border-b border-line text-sm text-muted">
            <tr>
              <th className="px-4 py-2.5 font-medium">{t("run.title")}</th>
              {projects ? <th className="px-4 py-2.5 font-medium">{t("newRun.project")}</th> : null}
              <th className="px-4 py-2.5 font-medium">{t("newRun.model")}</th>
              <th className="px-4 py-2.5 font-medium">{t("audit.when")}</th>
              <th className="px-4 py-2.5 font-medium">{t("run.statusColumn")}</th>
            </tr>
          </thead>
          <tbody>
            {runs.map((r) => (
              <tr key={r.id} className="border-b border-line last:border-0 hover:bg-vellum/50">
                <td className="px-4 py-2">
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                    {number(r)}
                    {variant(r)}
                  </div>
                </td>
                {projects ? (
                  <td className="px-4 py-2 font-semibold">{projects.get(r.project_id) ?? "–"}</td>
                ) : null}
                <td className="px-4 py-2">{modelLabel(r.model_id)}</td>
                <td className="whitespace-nowrap px-4 py-2 text-muted">
                  {formatDate(r.created_at, i18n.language)}
                </td>
                <td className="px-4 py-2">
                  <RunStatus status={r.status} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

export function LoadError({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const { t } = useTranslation();
  return (
    <div role="alert" className="rounded-control border border-error/30 bg-error/5 p-4">
      <p>{problemMessage(error) || t("common.unknownError")}</p>
      {onRetry ? (
        <button
          type="button"
          onClick={onRetry}
          className="mt-2 font-medium underline underline-offset-4"
        >
          {t("common.retry")}
        </button>
      ) : null}
    </div>
  );
}

export function Skeleton({ rows = 3 }: { rows?: number }) {
  const { t } = useTranslation();
  return (
    <div
      role="status"
      aria-busy="true"
      aria-label={t("common.loading")}
      className="flex flex-col gap-2"
    >
      {Array.from({ length: rows }, (_, i) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: placeholders
        <div key={i} className="h-12 rounded-control bg-line/50 motion-safe:animate-pulse" />
      ))}
    </div>
  );
}

export function SampleBadge() {
  const { t } = useTranslation();
  return (
    <span className="ml-2 rounded-control border border-line px-1.5 py-0.5 align-middle text-xs font-medium text-muted">
      {t("samples.badge")}
    </span>
  );
}

/** Adds the platform's sample projects to the organisation (owner only, idempotent). */
export function AddSamplesButton() {
  const { t } = useTranslation();
  const toast = useToast();
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState(false);
  const add = async () => {
    setBusy(true);
    try {
      const result = await call(api.POST("/v1/samples"));
      await queryClient.invalidateQueries({ queryKey: ["projects"] });
      toast(t("samples.added", { count: result.added.length }));
    } catch (err) {
      toast(problemMessage(err), "error");
    } finally {
      setBusy(false);
    }
  };
  return (
    <Button type="button" variant="secondary" disabled={busy} onClick={() => void add()}>
      {t("samples.add")}
    </Button>
  );
}

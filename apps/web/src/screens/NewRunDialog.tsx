import {
  Button,
  cn,
  Dialog,
  DialogContent,
  DialogFooter,
  Field,
  Input,
  Select,
} from "@bomagent/ui";
import { useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { type FormEvent, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, call, problemMessage, type Schemas } from "../lib/api";
import { useIntentKeys } from "../lib/idempotency";
import type { NewRunPreset } from "../lib/layout";
import { useModels, useProjects, useResearchMode, useRevisions } from "../lib/queries";
import { revisionName } from "../lib/revisions";
import { useToast } from "../lib/toast";
import { isSampleKey, SAMPLE_DEVICES } from "./samples";

type Choice = "A" | "B" | "both";

/** Pipeline sketch in provenance colours: violet = LLM step, green = rule step. */
function PipelineSketch({ steps }: { steps: ("llm" | "rule")[] }) {
  return (
    <svg viewBox={`0 0 ${steps.length * 28} 16`} aria-hidden className="h-4">
      <line
        x1="8"
        y1="8"
        x2={steps.length * 28 - 20}
        y2="8"
        className="stroke-line"
        strokeWidth="2"
      />
      {steps.map((s, i) => (
        <circle
          // biome-ignore lint/suspicious/noArrayIndexKey: fixed decorative sequence
          key={i}
          cx={8 + i * 28}
          cy="8"
          r="6"
          className={s === "llm" ? "fill-llm" : "fill-rule"}
        />
      ))}
    </svg>
  );
}

const VARIANTS: { id: Choice; steps: ("llm" | "rule")[] }[] = [
  { id: "A", steps: ["llm", "llm", "llm", "llm"] },
  { id: "B", steps: ["rule", "rule", "llm", "rule"] },
  { id: "both", steps: ["llm", "rule", "llm", "rule"] },
];

export function NewRunDialog({ preset, onClose }: { preset: NewRunPreset; onClose: () => void }) {
  const { t, i18n } = useTranslation();
  const toast = useToast();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const projects = useProjects();
  const models = useModels();
  // outside research mode there is no A/B choice: runs use the hybrid variant B
  const researchMode = useResearchMode();
  const start = preset.sample ? SAMPLE_DEVICES[preset.sample] : undefined;
  const [projectId, setProjectId] = useState(preset.projectId ?? "");
  const [variant, setVariant] = useState<Choice>("B");
  const [modelId, setModelId] = useState("");
  const [device, setDevice] = useState(
    preset.sample ? t(`start.samples.${preset.sample}.title`) : "",
  );
  const [appliedPart, setAppliedPart] = useState<string>(start?.appliedPart ?? "none");
  const [power, setPower] = useState<string>(start?.power ?? "battery");
  const [defib, setDefib] = useState(start?.defib ?? false);
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);
  const pending = useRef(false);
  const keys = useIntentKeys();
  /** Runs this dialog already started, per variant, with the request that started them. */
  const created = useRef(new Map<"A" | "B", { payload: string; run: Schemas["Run"] }>());
  const [pickedRevision, setPickedRevision] = useState("");
  const revisions = useRevisions(projectId);
  const versions = projectId ? (revisions.data?.items ?? []) : [];
  // newest first: the default is the latest version that is ready to run
  const latestReady = versions.find((v) => v.ready);
  const revisionId =
    versions.find((v) => v.id === pickedRevision && v.ready)?.id ?? latestReady?.id ?? "";
  const model = modelId || models.data?.find((m) => m.available)?.id || "";
  const list = projects.data?.items ?? [];
  const sampleKey = list.find((p) => p.id === projectId)?.sample_key;
  const sample = isSampleKey(sampleKey) ? sampleKey : undefined;

  /** A sample project brings its device: picking one fills in the requirements it describes. */
  const pickProject = (id: string) => {
    setProjectId(id);
    setPickedRevision("");
    const key = list.find((p) => p.id === id)?.sample_key;
    if (!isSampleKey(key)) return;
    const d = SAMPLE_DEVICES[key];
    setDevice(t(`start.samples.${key}.title`));
    setAppliedPart(d.appliedPart);
    setPower(d.power);
    setDefib(d.defib);
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    setError(undefined);
    const requirements = {
      device_name: device,
      applied_part: appliedPart as "none" | "B" | "BF" | "CF",
      power_source: power as "battery" | "usb" | "mains" | "external_psu",
      defibrillation_proof: defib,
      notes: "",
      // the agents write their rationale and findings in the language the user works in
      output_language: (i18n.language.startsWith("pl") ? "pl" : "en") as "pl" | "en",
    };
    const variants: ("A" | "B")[] = !researchMode
      ? ["B"]
      : variant === "both"
        ? ["A", "B"]
        : [variant];
    try {
      const runs = [];
      for (const v of variants) {
        // both variants of "compare" read the same version
        const body = {
          project_id: projectId,
          variant: v,
          model_id: model,
          requirements,
          ...(revisionId ? { revision_id: revisionId } : {}),
        };
        const payload = JSON.stringify(body);
        // "Both": a variant that already started for this exact form is not started again
        const already = created.current.get(v);
        if (already && already.payload === payload) {
          runs.push(already.run);
          continue;
        }
        const run = await call(
          api.POST("/v1/runs", {
            body,
            headers: { "Idempotency-Key": keys.keyFor(`run:${v}`, body) },
          }),
        );
        created.current.set(v, { payload, run });
        runs.push(run);
      }
      keys.done();
      created.current.clear();
      await queryClient.invalidateQueries({ queryKey: ["runs"] });
      // a run freezes the version it reads (ADR-0021): refresh versions and their files
      await queryClient.invalidateQueries({ queryKey: ["revisions"] });
      await queryClient.invalidateQueries({ queryKey: ["files"] });
      toast(t("newRun.started"));
      onClose();
      // the live run view; for "both" it shows variant B next to A (sibling run)
      const first = runs[0];
      if (first) await navigate({ to: "/runs/$runId", params: { runId: first.id } });
    } catch (err) {
      const started = variants.filter((v) => created.current.has(v));
      const message = problemMessage(err);
      setError(
        started.length
          ? `${t("newRun.partlyStarted", { variants: started.join(", ") })} ${message}`
          : message,
      );
    } finally {
      pending.current = false;
      setBusy(false);
    }
  };

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent
        title={t("newRun.title")}
        description={t(researchMode ? "newRun.lead" : "newRun.leadSimple")}
        closeLabel={t("common.close")}
      >
        <form onSubmit={submit}>
          <Field label={t("newRun.project")} required>
            {(id) =>
              list.length ? (
                <Select
                  id={id}
                  required
                  value={projectId}
                  onChange={(e) => pickProject(e.target.value)}
                >
                  <option value="">{t("newRun.pickProject")}</option>
                  {list.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}
                    </option>
                  ))}
                </Select>
              ) : (
                <p className="pt-2 text-muted">
                  {t("newRun.noProjects")}{" "}
                  <Link
                    to="/projects"
                    onClick={onClose}
                    className="font-medium text-ink underline underline-offset-4"
                  >
                    {t("projects.new")}
                  </Link>
                </p>
              )
            }
          </Field>

          {sample ? (
            <p role="note" className="pb-2 text-sm text-muted sm:pl-[204px]">
              {t("newRun.sampleNote")}
            </p>
          ) : null}

          {projectId && versions.length ? (
            <Field label={t("newRun.version")} hint={t("newRun.versionHint")}>
              {(id) => (
                <Select
                  id={id}
                  value={revisionId}
                  onChange={(e) => setPickedRevision(e.target.value)}
                >
                  {versions.map((v) => (
                    <option key={v.id} value={v.id} disabled={!v.ready}>
                      {revisionName(v.label, t)}
                      {v.ready ? "" : ` · ${t("newRun.notReady")}`}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
          ) : null}

          {researchMode ? (
            <fieldset className="grid gap-2 py-2 sm:grid-cols-[180px_1fr] sm:gap-6">
              <legend className="sr-only">{t("newRun.variant")}</legend>
              <span aria-hidden className="pt-2 text-[15px] font-medium">
                {t("newRun.variant")}
              </span>
              <div className="grid gap-3 sm:grid-cols-3">
                {VARIANTS.map((v) => (
                  <label
                    key={v.id}
                    className={cn(
                      "flex cursor-pointer flex-col gap-2 rounded-control border p-3",
                      "has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-ink",
                      variant === v.id
                        ? "border-ink bg-vellum/60"
                        : "border-line hover:border-ink/40",
                    )}
                  >
                    <input
                      type="radio"
                      name="variant"
                      value={v.id}
                      checked={variant === v.id}
                      onChange={() => setVariant(v.id)}
                      className="sr-only"
                    />
                    <PipelineSketch steps={v.steps} />
                    <span className="font-medium">
                      {t(`newRun.variant${v.id === "both" ? "Both" : v.id}`)}
                    </span>
                    <span className="text-sm text-muted">
                      {t(`newRun.variant${v.id === "both" ? "Both" : v.id}Hint`)}
                    </span>
                  </label>
                ))}
              </div>
            </fieldset>
          ) : null}

          <Field label={t("newRun.model")} required>
            {(id) => (
              <Select id={id} value={model} onChange={(e) => setModelId(e.target.value)}>
                {(models.data ?? []).map((m) => (
                  <option key={m.id} value={m.id} disabled={!m.available}>
                    {m.display_name} ·{" "}
                    {m.license_class === "closed" ? t("newRun.closed") : t("newRun.openWeight")}
                    {m.available ? "" : ` · ${t("newRun.comingSoon")}`}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field label={t("newRun.device")}>
            {(id) => (
              <Input
                id={id}
                maxLength={200}
                value={device}
                onChange={(e) => setDevice(e.target.value)}
              />
            )}
          </Field>
          <Field label={t("newRun.appliedPart")}>
            {(id) => (
              <Select id={id} value={appliedPart} onChange={(e) => setAppliedPart(e.target.value)}>
                {["none", "B", "BF", "CF"].map((p) => (
                  <option key={p} value={p}>
                    {t(`newRun.appliedParts.${p}`)}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field label={t("newRun.power")}>
            {(id) => (
              <Select id={id} value={power} onChange={(e) => setPower(e.target.value)}>
                {["battery", "usb", "mains", "external_psu"].map((p) => (
                  <option key={p} value={p}>
                    {t(`newRun.powers.${p}`)}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <div className="py-2 sm:pl-[204px]">
            <label className="inline-flex items-center gap-2">
              <input
                type="checkbox"
                checked={defib}
                onChange={(e) => setDefib(e.target.checked)}
                className="size-4 accent-ink"
              />
              {t("newRun.defib")}
            </label>
          </div>
          {error ? (
            <p role="alert" className="mt-2 text-error">
              {error}
            </p>
          ) : null}
          <DialogFooter>
            <Button variant="secondary" onClick={onClose}>
              {t("common.cancel")}
            </Button>
            <Button
              type="submit"
              disabled={busy || !projectId || !model || (versions.length > 0 && !revisionId)}
            >
              {t("newRun.submit")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

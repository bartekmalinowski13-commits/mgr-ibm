import {
  Button,
  Dialog,
  DialogContent,
  DialogFooter,
  Field,
  Input,
  StatusBadge,
} from "@bomagent/ui";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { Lock, Pencil, Trash2, UploadCloud } from "lucide-react";
import { type DragEvent, type FormEvent, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, call, problemMessage } from "../lib/api";
import { formatBytes, formatDate } from "../lib/format";
import { usePageTitle, useShell } from "../lib/layout";
import {
  type Revision,
  useCreateRevision,
  useDeleteRevisionFile,
  useIsAdmin,
  useRevisionFiles,
  useRevisions,
  useRuns,
  useUploadRevisionFiles,
} from "../lib/queries";
import { revisionName } from "../lib/revisions";
import { useSession } from "../lib/session";
import { useToast } from "../lib/toast";
import { projectRoute } from "../router";
import { LoadError, RunTable, Skeleton } from "./common";

const FILE_STATUS = { uploaded: "running", parsed: "ok", failed: "error" } as const;

export function ProjectScreen() {
  const { projectId } = projectRoute.useParams();
  const { t, i18n } = useTranslation();
  const { orgId } = useSession();
  const { openNewRun } = useShell();
  const toast = useToast();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const isAdmin = useIsAdmin();
  const input = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [selectedId, setSelectedId] = useState<string>();
  const project = useQuery({
    queryKey: ["project", orgId, projectId],
    queryFn: () =>
      call(api.GET("/v1/projects/{project_id}", { params: { path: { project_id: projectId } } })),
  });
  const revisions = useRevisions(projectId);
  const versions = revisions.data?.items ?? [];
  // default: the latest version (the list is newest first)
  const selected = versions.find((v) => v.id === selectedId) ?? versions[0];
  const draft = versions.find((v) => v.status === "draft");
  const files = useRevisionFiles(projectId, selected?.id);
  const uploadFiles = useUploadRevisionFiles(projectId, selected?.id);
  const deleteFile = useDeleteRevisionFile(projectId, selected?.id);
  const createRevision = useCreateRevision(projectId);
  const sample = !!project.data?.is_sample;
  const editable = !sample && selected?.status === "draft";
  const busy = uploadFiles.isPending;
  const runs = useRuns(projectId);
  usePageTitle(project.data?.name ?? t("projects.title"));

  const removeProject = async () => {
    const sample = project.data?.is_sample;
    if (!window.confirm(t(sample ? "samples.confirmDelete" : "projects.confirmDelete"))) return;
    try {
      await call(
        api.DELETE("/v1/projects/{project_id}", { params: { path: { project_id: projectId } } }),
      );
      await queryClient.invalidateQueries({ queryKey: ["projects"] });
      toast(t(sample ? "samples.deleted" : "projects.deleted"));
      await navigate({ to: "/projects" });
    } catch (err) {
      toast(problemMessage(err), "error");
    }
  };

  const removeFile = async (fileId: string, name: string) => {
    if (!window.confirm(t("projects.confirmDeleteFile", { name }))) return;
    try {
      await deleteFile.mutateAsync(fileId);
      toast(t("projects.fileDeleted"));
    } catch (err) {
      toast(problemMessage(err), "error");
    }
  };

  const upload = async (list: FileList | null) => {
    if (!list?.length) return;
    try {
      await uploadFiles.mutateAsync(Array.from(list));
      toast(t("projects.uploaded", { count: list.length }));
    } catch (err) {
      toast(problemMessage(err), "error");
    }
  };

  /** A frozen version cannot change: a new draft copies its files, then the user replaces some. */
  const newVersion = async () => {
    if (draft) {
      setSelectedId(draft.id);
      return;
    }
    try {
      const created = await createRevision.mutateAsync({ note: "" });
      setSelectedId(created.id);
      toast(t("revisions.created"));
    } catch (err) {
      toast(problemMessage(err), "error");
    }
  };
  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    setDragging(false);
    void upload(e.dataTransfer.files);
  };

  /** Why a file was rejected: by the worker's error code, else its own message. */
  const rejection = ({ error, message }: Record<string, unknown>) => {
    const key = `projects.fileErrors.${String(error)}`;
    if (typeof error === "string" && i18n.exists(key)) return t(key);
    return typeof message === "string" ? message : undefined;
  };

  if (project.isError) return <LoadError error={project.error} />;
  // the shown files count too: the version list refreshes only after they are parsed
  const shownReady = !!files.data?.length && files.data.every((f) => f.status === "parsed");
  const ready = shownReady || versions.some((v) => v.ready);
  const finished = new Set(
    (runs.data?.items ?? []).filter((r) => r.status === "completed").map((r) => r.variant),
  );
  const comparable = finished.has("A") && finished.has("B");

  return (
    <div className="flex flex-col gap-8">
      {project.data?.is_sample ? (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-control border border-line bg-sheet p-4">
          <p className="max-w-[70ch] text-muted">{t("samples.projectNote")}</p>
          {isAdmin ? (
            <Button type="button" variant="danger" size="sm" onClick={() => void removeProject()}>
              {t("samples.delete")}
            </Button>
          ) : null}
        </div>
      ) : project.data ? (
        <div className="flex flex-wrap items-center gap-2 sm:justify-end">
          <Button type="button" variant="secondary" size="sm" onClick={() => setRenaming(true)}>
            <Pencil size={16} aria-hidden /> {t("projects.rename")}
          </Button>
          {isAdmin ? (
            <Button type="button" variant="danger" size="sm" onClick={() => void removeProject()}>
              <Trash2 size={16} aria-hidden /> {t("projects.delete")}
            </Button>
          ) : null}
        </div>
      ) : null}
      {project.data && !project.data.is_sample ? (
        <RenameDialog
          open={renaming}
          onOpenChange={setRenaming}
          projectId={projectId}
          name={project.data.name}
          description={project.data.description}
        />
      ) : null}
      <section aria-labelledby="versions-title" className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 id="versions-title" className="text-[24px] font-semibold leading-tight">
            {t("revisions.title")}
          </h2>
          <Button onClick={() => openNewRun({ projectId })} disabled={!ready}>
            {t("projects.startRun")}
          </Button>
        </div>
        {revisions.isPending ? (
          <Skeleton rows={2} />
        ) : versions.length ? (
          <ul className="divide-y divide-line rounded-control border border-line bg-sheet">
            {versions.map((v) => (
              <VersionRow
                key={v.id}
                version={v}
                current={v.id === selected?.id}
                onSelect={() => setSelectedId(v.id)}
              />
            ))}
          </ul>
        ) : (
          <p className="text-muted">{t("revisions.noRevisions")}</p>
        )}
      </section>

      <section aria-labelledby="files-title" className="flex flex-col gap-3">
        <h2 id="files-title" className="text-[24px] font-semibold leading-tight">
          {selected
            ? t("revisions.filesOf", { name: revisionName(selected.label, t) })
            : t("projects.files")}
        </h2>
        {!sample && selected?.status === "frozen" ? (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-control border border-line bg-sheet p-4">
            <p className="flex max-w-[70ch] items-start gap-2 text-muted">
              <Lock size={16} aria-hidden className="mt-1 shrink-0" />
              {t("revisions.frozenNote")}
            </p>
            <Button
              type="button"
              disabled={createRevision.isPending}
              onClick={() => void newVersion()}
            >
              <UploadCloud size={16} aria-hidden /> {t("revisions.newVersion")}
            </Button>
          </div>
        ) : null}
        {editable ? (
          <>
            <p className="max-w-[70ch] text-sm text-muted">{t("revisions.draftNote")}</p>
            {/* biome-ignore lint/a11y/noStaticElementInteractions: drop target only; the "choose from disk" button is the keyboard path */}
            <div
              onDragOver={(e) => {
                e.preventDefault();
                setDragging(true);
              }}
              onDragLeave={() => setDragging(false)}
              onDrop={onDrop}
              className={`flex flex-col items-center gap-2 rounded-control border-2 border-dashed p-8 text-center ${
                dragging ? "border-llm bg-llm/5" : "border-line bg-sheet"
              }`}
            >
              <UploadCloud size={28} aria-hidden className="text-muted" />
              <p>
                {t("projects.drop")}{" "}
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => input.current?.click()}
                  className="font-medium underline underline-offset-4"
                >
                  {t("projects.browse")}
                </button>
              </p>
              <p className="text-sm text-muted">{t("projects.dropHint")}</p>
              <input
                ref={input}
                type="file"
                multiple
                className="sr-only"
                aria-label={t("projects.browse")}
                onChange={(e) => void upload(e.target.files)}
                data-testid="file-input"
              />
            </div>
          </>
        ) : null}
        {files.isPending && selected ? (
          <Skeleton rows={2} />
        ) : files.data?.length ? (
          <ul className="divide-y divide-line rounded-control border border-line bg-sheet">
            {files.data.map((f) => (
              <li key={f.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-3">
                <span
                  title={f.name}
                  className="w-full min-w-0 truncate font-mono text-sm sm:w-auto sm:flex-1"
                >
                  {f.name}
                </span>
                <span className="text-sm text-muted">
                  {f.detected_format ?? ""}
                  {typeof f.summary.components === "number"
                    ? ` – ${t("projects.components", { count: f.summary.components as number })}`
                    : ""}
                </span>
                <span className="text-sm text-muted">
                  {formatBytes(f.size_bytes, i18n.language)}
                </span>
                <StatusBadge
                  status={FILE_STATUS[f.status as keyof typeof FILE_STATUS] ?? "pending"}
                  label={t(`projects.fileStatus.${f.status}`)}
                />
                {editable ? (
                  <button
                    type="button"
                    onClick={() => void removeFile(f.id, f.name)}
                    aria-label={t("projects.deleteFile", { name: f.name })}
                    className="ml-auto grid size-10 place-items-center rounded-control text-muted hover:bg-vellum/60 hover:text-error focus-visible:outline-2 focus-visible:outline-ink sm:ml-0 sm:size-8"
                  >
                    <Trash2 size={16} aria-hidden />
                  </button>
                ) : null}
                {f.status === "failed" && rejection(f.summary) ? (
                  <p className="w-full max-w-[70ch] text-sm text-error">{rejection(f.summary)}</p>
                ) : null}
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-muted">{t("projects.noFiles")}</p>
        )}
      </section>

      <section aria-labelledby="runs-title" className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 id="runs-title" className="text-[24px] font-semibold leading-tight">
            {t("projects.runs")}
          </h2>
          {comparable ? (
            <Link
              to="/projects/$projectId/compare"
              params={{ projectId }}
              search={{}}
              className="font-medium underline underline-offset-4"
            >
              {t("compare.open")}
            </Link>
          ) : null}
        </div>
        {runs.data?.items.length ? (
          <RunTable runs={runs.data.items} />
        ) : (
          <p className="text-muted">{t("projects.noRuns")}</p>
        )}
      </section>
    </div>
  );
}

function VersionRow({
  version,
  current,
  onSelect,
}: {
  version: Revision;
  current: boolean;
  onSelect: () => void;
}) {
  const { t, i18n } = useTranslation();
  const name = revisionName(version.label, t);
  return (
    <li>
      <button
        type="button"
        onClick={onSelect}
        aria-pressed={current}
        className={`flex w-full flex-wrap items-center gap-x-4 gap-y-1 px-4 py-3 text-left focus-visible:outline-2 focus-visible:outline-ink ${
          current ? "bg-vellum/60" : "hover:bg-vellum/30"
        }`}
      >
        {/* a line of its own on a phone: squeezed beside the badges it wraps letter by letter */}
        <span className="w-full min-w-0 break-words font-medium sm:w-auto sm:flex-1">{name}</span>
        <StatusBadge
          status={version.status === "draft" ? "pending" : "ok"}
          label={t(`revisions.${version.status}`)}
        />
        <span className="text-sm text-muted">{t("revisions.files", { count: version.files })}</span>
        <span className="text-sm text-muted">
          {version.ready ? t("revisions.ready") : t("revisions.notReady")}
        </span>
        <span className="text-sm text-muted">{formatDate(version.created_at, i18n.language)}</span>
      </button>
    </li>
  );
}

function RenameDialog({
  open,
  onOpenChange,
  projectId,
  name,
  description,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  projectId: string;
  name: string;
  description: string;
}) {
  const { t } = useTranslation();
  const { orgId } = useSession();
  const toast = useToast();
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState({ name, description });
  const [error, setError] = useState<string>();

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(undefined);
    try {
      await call(
        api.PATCH("/v1/projects/{project_id}", {
          params: { path: { project_id: projectId } },
          body: { name: draft.name.trim(), description: draft.description },
        }),
      );
      await queryClient.invalidateQueries({ queryKey: ["project", orgId, projectId] });
      await queryClient.invalidateQueries({ queryKey: ["projects"] });
      toast(t("projects.renamed"));
      onOpenChange(false);
    } catch (err) {
      setError(problemMessage(err));
    }
  };

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (next) setDraft({ name, description });
        onOpenChange(next);
      }}
    >
      <DialogContent title={t("projects.rename")} closeLabel={t("common.close")}>
        <form onSubmit={submit}>
          <Field label={t("projects.name")} required error={error}>
            {(id, describedBy) => (
              <Input
                id={id}
                required
                maxLength={200}
                value={draft.name}
                aria-describedby={describedBy}
                aria-invalid={!!error}
                onChange={(e) => setDraft({ ...draft, name: e.target.value })}
              />
            )}
          </Field>
          <Field label={t("projects.description")}>
            {(id) => (
              <Input
                id={id}
                maxLength={4000}
                value={draft.description}
                onChange={(e) => setDraft({ ...draft, description: e.target.value })}
              />
            )}
          </Field>
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              {t("common.cancel")}
            </Button>
            <Button type="submit">{t("common.save")}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { api, call, type Schemas, uploadFile } from "./api";
import { runtimeInfo } from "./oidc";
import { useSession } from "./session";

/** Demo deployment (fake model): the UI must say that BOMs are illustrative. */
export function useRuntime() {
  return useQuery({ queryKey: ["runtime"], queryFn: runtimeInfo, staleTime: Infinity });
}

export function useMe() {
  const { session } = useSession();
  return useQuery({
    queryKey: ["me", session?.sub],
    queryFn: () => call(api.GET("/v1/me")),
    enabled: !!session,
  });
}

/** The signed-in user owns the current organisation (may add the sample projects). */
export function useIsOwner(): boolean {
  const { orgId } = useSession();
  const me = useMe();
  return !!me.data?.organizations.find((o) => o.org_id === orgId)?.roles.includes("owner");
}

/** Owners and admins may delete sample projects. */
export function useIsAdmin(): boolean {
  const { orgId } = useSession();
  const me = useMe();
  const roles = me.data?.organizations.find((o) => o.org_id === orgId)?.roles ?? [];
  return roles.includes("owner") || roles.includes("admin");
}

export function useProjects() {
  const { orgId } = useSession();
  return useQuery({
    queryKey: ["projects", orgId],
    queryFn: () => call(api.GET("/v1/projects", { params: { query: { limit: 100 } } })),
    enabled: !!orgId,
  });
}

export function useRuns(projectId?: string, activeEvery = 2000) {
  const { orgId } = useSession();
  return useQuery({
    queryKey: ["runs", orgId, projectId ?? "all"],
    queryFn: () =>
      call(
        api.GET("/v1/runs", {
          params: { query: { limit: 100, ...(projectId ? { project_id: projectId } : {}) } },
        }),
      ),
    enabled: !!orgId,
    refetchInterval: (q) =>
      q.state.data?.items.some((r) => r.status === "queued" || r.status === "running")
        ? activeEvery
        : false,
  });
}

export function useUsage(enabled: boolean) {
  const { orgId } = useSession();
  return useQuery({
    queryKey: ["usage", orgId],
    queryFn: () => call(api.GET("/v1/usage")),
    enabled: !!orgId && enabled,
    retry: false,
  });
}

/** Model id -> human-readable name ("Mistral Large EU"); ids the catalogue no longer
 * offers are shown as they are. */
export function useModelLabel(): (id: string) => string {
  const models = useModels();
  return (id) => models.data?.find((m) => m.id === id)?.display_name ?? id;
}

export function useModels() {
  const { orgId } = useSession();
  return useQuery({
    queryKey: ["models", orgId],
    queryFn: () => call(api.GET("/v1/models")),
    enabled: !!orgId,
    staleTime: 5 * 60_000,
  });
}

export type Revision = Schemas["Revision"];

/** How often the versions are read while one is not ready, by time since the last change.
 * The API does not tell "still being checked" from "a file was rejected" (never ready), so
 * the poll gives up after the last step. */
const REVISION_POLL = [
  { until: 30_000, every: 1_500 },
  { until: 2 * 60_000, every: 5_000 },
  { until: 10 * 60_000, every: 15_000 },
];
/** Bumped by every upload/delete/create: the poll starts over. */
let revisionChanges = 0;

/** Versions of a project's design files, newest first (ADR-0021). */
export function useRevisions(projectId: string) {
  const { orgId } = useSession();
  const poll = useRef({ state: "", since: 0 });
  return useQuery({
    queryKey: ["revisions", orgId, projectId],
    queryFn: () =>
      call(
        api.GET("/v1/projects/{project_id}/revisions", {
          params: { path: { project_id: projectId } },
        }),
      ),
    enabled: !!orgId && !!projectId,
    // the ingest worker is still reading files: "ready" turns true without any user action
    refetchInterval: (q) => {
      const items = q.state.data?.items ?? [];
      if (!items.some((v) => v.files > 0 && !v.ready)) {
        poll.current.state = "";
        return false;
      }
      const state = JSON.stringify([
        revisionChanges,
        projectId,
        items.map((v) => [v.id, v.files, v.ready]),
      ]);
      if (poll.current.state !== state) poll.current = { state, since: Date.now() };
      const age = Date.now() - poll.current.since;
      return REVISION_POLL.find((step) => age < step.until)?.every ?? false;
    },
  });
}

/** Files of one version. Polls while any file is still being checked; when the last one is
 *  checked the versions are refreshed too (their `ready` flag drives "Start run"). */
export function useRevisionFiles(projectId: string, revisionId: string | undefined) {
  const { orgId } = useSession();
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: ["files", orgId, projectId, revisionId],
    queryFn: () =>
      call(
        api.GET("/v1/projects/{project_id}/revisions/{revision_id}/files", {
          params: { path: { project_id: projectId, revision_id: revisionId as string } },
        }),
      ),
    enabled: !!orgId && !!revisionId,
    refetchInterval: (q) => (q.state.data?.some((f) => f.status === "uploaded") ? 1500 : false),
  });
  const pending = query.data?.some((f) => f.status === "uploaded") ?? false;
  const wasPending = useRef(false);
  useEffect(() => {
    if (wasPending.current && !pending) {
      void queryClient.invalidateQueries({ queryKey: ["revisions", orgId, projectId] });
    }
    wasPending.current = pending;
  }, [pending, queryClient, orgId, projectId]);
  return query;
}

/** Refresh what a change of versions or of their files affects. */
function useInvalidateRevisions() {
  const queryClient = useQueryClient();
  return async () => {
    revisionChanges += 1;
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["revisions"] }),
      queryClient.invalidateQueries({ queryKey: ["files"] }),
      queryClient.invalidateQueries({ queryKey: ["runs"] }),
      queryClient.invalidateQueries({ queryKey: ["project"] }),
    ]);
  };
}

export function useCreateRevision(projectId: string) {
  const invalidate = useInvalidateRevisions();
  return useMutation({
    mutationFn: (body: Schemas["RevisionCreate"] = { note: "" }) =>
      call(
        api.POST("/v1/projects/{project_id}/revisions", {
          params: { path: { project_id: projectId } },
          body,
          headers: { "Idempotency-Key": crypto.randomUUID() },
        }),
      ),
    onSuccess: invalidate,
  });
}

export function useRenameRevision(projectId: string) {
  const invalidate = useInvalidateRevisions();
  return useMutation({
    mutationFn: ({ revisionId, label }: { revisionId: string; label: string }) =>
      call(
        api.PATCH("/v1/projects/{project_id}/revisions/{revision_id}", {
          params: { path: { project_id: projectId, revision_id: revisionId } },
          body: { label },
        }),
      ),
    onSuccess: invalidate,
  });
}

export function useUploadRevisionFiles(projectId: string, revisionId: string | undefined) {
  const invalidate = useInvalidateRevisions();
  return useMutation({
    mutationFn: async (files: File[]) => {
      if (!revisionId) throw new Error("no version");
      for (const file of files) await uploadFile(projectId, file, revisionId);
    },
    onSettled: invalidate,
  });
}

export function useDeleteRevisionFile(projectId: string, revisionId: string | undefined) {
  const invalidate = useInvalidateRevisions();
  return useMutation({
    mutationFn: (fileId: string) =>
      call(
        api.DELETE("/v1/projects/{project_id}/revisions/{revision_id}/files/{file_id}", {
          params: {
            path: { project_id: projectId, revision_id: revisionId as string, file_id: fileId },
          },
        }),
      ),
    onSuccess: invalidate,
  });
}

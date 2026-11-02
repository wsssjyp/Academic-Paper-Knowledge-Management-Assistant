import type {
  ToolOperation,
  ContextStatus,
  ContextRead,
  ProjectDraft,
  DraftImport,
  ApprovalDecision,
  AuthUser,
  GraphResponse,
  HealthResponse,
  MessagePage,
  ThreadState,
  Paper,
  ProfileResponse,
  RecommendationResponse,
  Run,
  RunEvent,
  RunKind,
  ResumeRunPayload,
  Thread,
  WorkspaceRunOptions,
  WorkspaceProject,
  WorkspaceFile,
  WorkspaceMaterial,
  WorkspaceCandidate,
  WorkspaceVersion,
  WorkspaceSkill,
  WorkspaceProjectSkill,
  WorkNote,
  WorkNoteRevision,
  MemoryEntry,
  MemoryEntryPage,
  MemoryEntryEdit,
  MemoryEntryAction,
  MemorySources,
  MemorySyncStatus,
  ProfileMutation,
  ProfileSaveResult,
} from "@/lib/types";

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL ?? "/api/v2";

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export function isUnauthorizedError(error: unknown): boolean {
  return error instanceof ApiError && error.status === 401;
}

async function request<T>(
  path: string,
  init?: RequestInit,
): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    cache: "no-store",
    ...init,
    credentials: "include",
    headers: {
      ...(init?.body instanceof FormData
        ? {}
        : { "Content-Type": "application/json" }),
      ...init?.headers,
    },
  });
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    try {
      const payload = (await response.json()) as { detail?: string | Record<string, unknown> };
      detail = typeof payload.detail === "string" ? payload.detail : String(payload.detail?.message ?? detail);
    } catch {
      // Keep the status text when the server did not return JSON.
    }
    if (response.status === 401 && typeof window !== "undefined") {
      window.dispatchEvent(new Event("paper-assistant:auth-required"));
    }
    throw new ApiError(detail, response.status);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

async function requestAuthUser(
  path: string,
  init?: RequestInit,
): Promise<AuthUser> {
  const response = await request<AuthUser | { user: AuthUser }>(path, init);
  return "user" in response ? response.user : response;
}

export const api = {
  contextStatus: (thread: string) => request<ContextStatus>(`/threads/${encodeURIComponent(thread)}/context`),
  compactContext: (thread: string, key: string) => request<Run>(`/threads/${encodeURIComponent(thread)}/context/compact`, { method: "POST", body: JSON.stringify({ idempotency_key: key }) }),
  restoreContextBranch: (thread: string, branch: string, key: string) => request<ContextStatus>(`/threads/${encodeURIComponent(thread)}/context/branches/${encodeURIComponent(branch)}/restore`, { method: "POST", body: JSON.stringify({ idempotency_key: key }) }),
  readContext: (thread: string, reference: string, cursor?: string | null) => request<ContextRead>(`/threads/${encodeURIComponent(thread)}/context/read?${new URLSearchParams({ reference, ...(cursor ? { cursor } : {}) })}`),
  sandboxStatus: () => request<SandboxStatus>("/sandbox"),
  sandboxSubtasks: (project: string) => request<Array<{ id: string; parent_run_id: string; status: string; summary: string }>>(`/sandbox/projects/${project}/subtasks`),
  prepareSandbox: () => request<SandboxStatus>("/sandbox/prepare", { method: "POST" }),
  sandboxAction: (action: "recycle" | "reconcile") => request<SandboxStatus>(`/sandbox/${action}`, { method: "POST" }),
  sharedFiles: () => request<SharedFile[]>("/sandbox/files"),
  uploadShared: (file: File, path: string, version?: string) => {
    const body = new FormData(); body.set("file", file); body.set("path", path); if (version) body.set("version", version);
    return request<SharedFile>("/sandbox/files/upload", { method: "POST", body });
  },
  sharedDownload: (path: string) => `${API_BASE}/sandbox/files/download?path=${encodeURIComponent(path)}`,
  renameShared: (file: SharedFile, target: string) => request<SharedFile>("/sandbox/files/rename", { method: "POST", body: JSON.stringify({ ...file, target }) }),
  deleteShared: (file: SharedFile) => request(`/sandbox/files?path=${encodeURIComponent(file.path)}&version=${file.version}`, { method: "DELETE" }),
  projectInstructions: (project: string) => request<ProjectInstructions>(`/sandbox/projects/${project}/instructions`),
  saveInstructions: (project: string, content: string, revision: string | null) => request<ProjectInstructions>(`/sandbox/projects/${project}/instructions`, { method: "PUT", body: JSON.stringify({ content, revision }) }),
  publishInstructions: (project: string, revision: string) => request<ProjectInstructions>(`/sandbox/projects/${project}/instructions/publish`, { method: "POST", body: JSON.stringify({ revision, confirmed: true }) }),
  health: () => request<HealthResponse>("/health"),
  register: (username: string, password: string, displayName: string) =>
    requestAuthUser("/auth/register", {
      method: "POST",
      body: JSON.stringify({
        username,
        password,
        display_name: displayName,
      }),
    }),
  login: (username: string, password: string) =>
    requestAuthUser("/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    }),
  logout: () =>
    request<void>("/auth/logout", {
      method: "POST",
    }),
  getCurrentUser: () => requestAuthUser("/auth/me"),
  listPapers: () => request<Paper[]>("/papers"),
  getPaper: (paperId: string) =>
    request<Paper>(`/papers/${encodeURIComponent(paperId)}`),
  uploadPaper: (file: File) => {
    const body = new FormData();
    body.append("file", file);
    return request<{ upload_id: string; paper_id: string; status: string }>(
      "/papers/upload",
      { method: "POST", body },
    );
  },
  deletePaper: (paperId: string) =>
    request<void>(`/papers/${encodeURIComponent(paperId)}`, {
      method: "DELETE",
    }),
  getGraph: (paperId: string) =>
    request<GraphResponse>(
      `/papers/${encodeURIComponent(paperId)}/graph?depth=2`,
    ),
  listThreads: (archived = false) => request<Thread[]>(`/threads${archived ? "?archived=true" : ""}`),
  updateThread: (id: string, updates: { title?: string; archived?: boolean }) => request<Thread>(`/threads/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(updates) }),
  deleteThread: (id: string) => request<void>(`/threads/${encodeURIComponent(id)}`, { method: "DELETE" }),
  createThread: (title: string, projectId?: string) =>
    request<Thread>("/threads", {
      method: "POST",
      body: JSON.stringify({ title, metadata: {}, project_id: projectId ?? null }),
    }),
  listMessages: (threadId: string, cursor?: string, latest = false) =>
    request<MessagePage>(`/threads/${encodeURIComponent(threadId)}/messages${cursor ? `?cursor=${encodeURIComponent(cursor)}` : latest ? "?latest=true" : ""}`),
  getThreadState: (threadId: string) => request<ThreadState>(`/threads/${encodeURIComponent(threadId)}/state`),
  runStreamUrl: (runId: string, afterSeq = 0) => `${API_BASE}/runs/${encodeURIComponent(runId)}/events/stream?after_seq=${afterSeq}`,
  createRun: (
    threadId: string,
    goal: string,
    mode: string,
    kind: RunKind | boolean = "async",
    options: WorkspaceRunOptions = {},
  ) => {
    const resolvedKind: RunKind =
      typeof kind === "boolean" ? (kind ? "sync" : "async") : kind;
    return request<Run>(`/threads/${encodeURIComponent(threadId)}/runs`, {
      method: "POST",
      body: JSON.stringify({
        goal,
        mode,
        kind: resolvedKind,
        sync: typeof kind === "boolean" ? kind : undefined,
        ...options,
      }),
    });
  },
  getRun: (runId: string) =>
    request<Run>(`/runs/${encodeURIComponent(runId)}`),
  listRunEvents: (runId: string) =>
    request<RunEvent[]>(`/runs/${encodeURIComponent(runId)}/events`),
  listToolOperations: (runId: string) => request<ToolOperation[]>(`/runs/${encodeURIComponent(runId)}/tool-operations`),
  getToolOperation: (id: string) => request<ToolOperation>(`/tool-operations/${encodeURIComponent(id)}`),
  resumeRun: (runId: string, payload: ResumeRunPayload) =>
    request<Run>(`/runs/${encodeURIComponent(runId)}/resume`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  artifactDownloadUrl: (artifactId: string) =>
    `${API_BASE}/artifacts/${encodeURIComponent(artifactId)}?download=1`,
  artifactPreviewUrl: (artifactId: string) => `${API_BASE}/artifacts/${encodeURIComponent(artifactId)}`,
  listWorkspaces: () => request<WorkspaceProject[]>("/workspaces"),
  getWorkNote: (projectId?: string) => request<WorkNote>(`/memory/achievement${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ""}`),
  saveChapterProgress: (projectId: string, chapterId: string, payload: import("./types").ChapterProgressEdit) => request<{ revision: number; chapter: import("./types").ChapterProgress }>(`/memory/projects/${encodeURIComponent(projectId)}/chapters/${encodeURIComponent(chapterId)}`, { method: "PUT", body: JSON.stringify(payload) }),
  saveWorkNote: (projectId: string, baseRevision: number, content: string) => request<WorkNote>("/memory/achievement", { method: "PUT", body: JSON.stringify({ project_id: projectId, base_revision: baseRevision, content }) }),
  listWorkNoteRevisions: (projectId: string) => request<WorkNoteRevision[]>(`/memory/achievement/revisions?project_id=${encodeURIComponent(projectId)}`),
  retryWorkNoteJob: (id: string) => request<{ id: string; status: string }>(`/memory/update-jobs/${encodeURIComponent(id)}/retry`, { method: "POST" }),
  listMemoryEntries: (projectId: string, options: { status?: string; kind?: string; cursor?: string } = {}) => {
    const query = new URLSearchParams({ project_id: projectId, include_global: "true", limit: "50" });
    for (const [key, value] of Object.entries(options)) if (value) query.set(key, value);
    return request<MemoryEntryPage>(`/memory/entries?${query}`);
  },
  getMemoryEntry: (id: string) => request<MemoryEntry>(`/memory/entries/${encodeURIComponent(id)}`),
  createMemoryEntry: (payload: MemoryEntryEdit) => request<MemoryEntry>("/memory/entries", { method: "POST", body: JSON.stringify(payload) }),
  editMemoryEntry: (id: string, payload: MemoryEntryEdit) => request<MemoryEntry>(`/memory/entries/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(payload) }),
  memoryEntrySources: (id: string) => request<MemorySources>(`/memory/entries/${encodeURIComponent(id)}/sources`),
  memoryEntryAction: (id: string, action: MemoryEntryAction, baseRevision: number, key: string) => request<MemoryEntry>(`/memory/entries/${encodeURIComponent(id)}/${action}`, { method: "POST", body: JSON.stringify({ base_revision: baseRevision, idempotency_key: key }) }),
  memorySyncStatus: (projectId: string) => request<MemorySyncStatus>(`/memory/projects/${encodeURIComponent(projectId)}/status`),
  retryMemorySourceJob: (id: string, revision: number, idempotencyKey: string) => request<{ id: string; status: string }>(`/memory/source-jobs/${encodeURIComponent(id)}/retry`, { method: "POST", body: JSON.stringify({ base_revision: revision, idempotency_key: idempotencyKey }) }),
  createWorkspace: (name: string) => request<WorkspaceProject>("/workspaces", { method: "POST", body: JSON.stringify({ name }) }),
  prepareWorkspace: (id: string) => request<Record<string, unknown>>(`/workspaces/${encodeURIComponent(id)}/prepare`, { method: "POST" }),
  reconcileWorkspace: (id: string) => request<Record<string, unknown>>(`/workspaces/${encodeURIComponent(id)}/reconcile`, { method: "POST" }),
  listWorkspaceFiles: (id: string) => request<WorkspaceFile[]>(`/workspaces/${encodeURIComponent(id)}/files`),
  saveWorkspaceFile: (id: string, file: WorkspaceFile) => {
    if (!file.version_id) throw new Error("请先加载项目基础版本后保存。");
    return request<WorkspaceVersion>(`/workspaces/${encodeURIComponent(id)}/files`, { method: "PUT", body: JSON.stringify({ path: file.path, content: file.content, base_version_id: file.version_id }) });
  },
  getProjectDraft: (id: string) => request<ProjectDraft>(`/workspaces/${encodeURIComponent(id)}/draft`),
  saveProjectDraft: (id: string, payload: { base_revision: number; files: Record<string, string>; main_file: string; assets?: ProjectDraft["assets"]; candidate_ids?: string[] }) => request<ProjectDraft>(`/workspaces/${encodeURIComponent(id)}/draft`, { method: "PUT", body: JSON.stringify(payload) }),
  acceptProjectDraft: (id: string, baseRevision: number, baseVersionId: string | null) => request<{ version_id: string; draft: ProjectDraft }>(`/workspaces/${encodeURIComponent(id)}/draft/accept`, { method: "POST", body: JSON.stringify({ base_revision: baseRevision, base_version_id: baseVersionId }) }),
  rebaseProjectDraft: (id: string, baseRevision: number) => request<ProjectDraft>(`/workspaces/${encodeURIComponent(id)}/draft/rebase`, { method: "POST", body: JSON.stringify({ base_revision: baseRevision }) }),
  discardProjectDraft: (id: string, baseRevision: number) => request<ProjectDraft>(`/workspaces/${encodeURIComponent(id)}/draft/discard`, { method: "POST", body: JSON.stringify({ base_revision: baseRevision }) }),
  mergeDraftCandidate: (id: string, baseRevision: number, candidateId: string) => request<ProjectDraft>(`/workspaces/${encodeURIComponent(id)}/draft/merge-candidate`, { method: "POST", body: JSON.stringify({ base_revision: baseRevision, candidate_id: candidateId }) }),
  getDraftRevision: (id: string, revision: number) => request<ProjectDraft>(`/workspaces/${encodeURIComponent(id)}/draft/revisions/${revision}`),
  previewDraftImport: (id: string, files: File[]) => { const body = new FormData(); for (const file of files) body.append("files", file, file.webkitRelativePath || file.name); return request<DraftImport>(`/workspaces/${encodeURIComponent(id)}/draft/imports`, { method: "POST", body }); },
  confirmDraftImport: (id: string, importId: string, payload: { base_revision: number; main_file: string; overwrite: boolean; replace_defaults?: boolean }) => request<ProjectDraft>(`/workspaces/${encodeURIComponent(id)}/draft/imports/${encodeURIComponent(importId)}/confirm`, { method: "POST", body: JSON.stringify(payload) }),
  createCompilation: (id: string, payload: { draft_revision: number; main_file: string; idempotency_key: string; confirmed: true; thread_id?: string }) => request<Run>(`/workspaces/${encodeURIComponent(id)}/compilations`, { method: "POST", body: JSON.stringify(payload) }),
  latestCompilation: (id: string) => request<{ latest: Run | null; last_successful: Run | null }>(`/workspaces/${encodeURIComponent(id)}/compilations/latest`),
  getCompilation: (id: string, runId: string) => request<Run>(`/workspaces/${encodeURIComponent(id)}/compilations/${encodeURIComponent(runId)}`),
  listWorkspaceMaterials: (id: string) => request<WorkspaceMaterial[]>(`/workspaces/${encodeURIComponent(id)}/materials`),
  uploadWorkspaceMaterial: (id: string, file: File) => {
    const body = new FormData(); body.append("file", file);
    return request<WorkspaceMaterial>(`/workspaces/${encodeURIComponent(id)}/materials`, { method: "POST", body });
  },
  addWorkspaceSource: (id: string, paperId: string) => request<Record<string, unknown>>(`/workspaces/${encodeURIComponent(id)}/sources`, { method: "POST", body: JSON.stringify({ paper_id: paperId }) }),
  listWorkspaceCandidates: (id: string) => request<WorkspaceCandidate[]>(`/workspaces/${encodeURIComponent(id)}/candidates`),
  decideWorkspaceCandidate: (id: string, candidateId: string, action: "accept" | "reject") => request<Record<string, unknown>>(`/workspaces/${encodeURIComponent(id)}/candidates/${encodeURIComponent(candidateId)}/${action}`, { method: "POST" }),
  listWorkspaceVersions: (id: string) => request<WorkspaceVersion[]>(`/workspaces/${encodeURIComponent(id)}/versions`),
  getWorkspaceVersionFiles: (id: string, versionId: string) => request<WorkspaceFile[]>(`/workspaces/${encodeURIComponent(id)}/versions/${encodeURIComponent(versionId)}/files`),
  restoreWorkspaceVersion: (id: string, versionId: string, baseVersionId: string | null) => {
    if (!baseVersionId) throw new Error("请先加载项目当前版本后恢复。");
    return request<WorkspaceVersion>(`/workspaces/${encodeURIComponent(id)}/versions/${encodeURIComponent(versionId)}/restore`, { method: "POST", body: JSON.stringify({ base_version_id: baseVersionId }) });
  },
  listWorkspaceSkills: () => request<WorkspaceSkill[]>("/workspace-skills"),
  uploadWorkspaceSkill: (file: File) => {
    const body = new FormData(); body.append("file", file);
    return request<WorkspaceSkill>("/workspace-skills/upload", { method: "POST", body });
  },
  activateWorkspaceSkill: (id: string) => request<WorkspaceSkill>(`/workspace-skills/${encodeURIComponent(id)}/activate`, { method: "POST", body: JSON.stringify({ confirmed: true }) }),
  listProjectSkills: (id: string) => request<WorkspaceProjectSkill[]>(`/workspace-skills/projects/${encodeURIComponent(id)}`),
  changeProjectSkill: (id: string, skillId: string, action: "enable" | "rollback") => request<Record<string, unknown>>(`/workspace-skills/projects/${encodeURIComponent(id)}/${action}`, { method: "POST", body: JSON.stringify({ skill_id: skillId, confirmed: true }) }),
  cancelRun: (runId: string) =>
    request<Run>(`/runs/${encodeURIComponent(runId)}/cancel`, {
      method: "POST",
    }),
  retryRun: (runId: string, payload?: import("@/lib/types").BudgetRetry) =>
    request<Run>(`/runs/${encodeURIComponent(runId)}/retry`, {
      method: "POST",
      ...(payload ? { body: JSON.stringify(payload) } : {}),
    }),
  recommend: (query: string, topK: number) =>
    request<RecommendationResponse>("/recommendations", {
      method: "POST",
      body: JSON.stringify({ query, top_k: topK }),
    }),
  getProfile: (threadId?: string) =>
    request<ProfileResponse>(
      `/profile${threadId ? `?thread_id=${encodeURIComponent(threadId)}` : ""}`,
    ),
  saveProfile: (
    profile: Record<string, unknown>,
    scope: "global" | "thread",
    threadId?: string,
    mutation?: ProfileMutation,
  ) =>
    request<ProfileSaveResult>("/profile", {
      method: "PUT",
      body: JSON.stringify({
        profile,
        scope,
        thread_id: threadId ?? null,
        ...mutation,
      }),
    }),
  listProfileSuggestions: (threadId?: string) =>
    request<{ suggestions: import("@/lib/types").ProfileSuggestion[] }>(
      `/profile/suggestions${
        threadId ? `?thread_id=${encodeURIComponent(threadId)}` : ""
      }`,
    ),
  applyProfileSuggestion: (
    suggestionId: string,
    threadId?: string,
    mutation?: ProfileMutation,
  ) =>
    request<ProfileSaveResult>(
      `/profile/suggestions/${encodeURIComponent(suggestionId)}/apply`,
      {
        method: "POST",
        body: JSON.stringify({ thread_id: threadId ?? "", ...mutation }),
      },
    ),
  ignoreProfileSuggestion: (
    suggestionId: string,
    threadId?: string,
    mutation?: ProfileMutation,
  ) =>
    request<ProfileSaveResult>(
      `/profile/suggestions/${encodeURIComponent(suggestionId)}/ignore`,
      {
        method: "POST",
        body: JSON.stringify({ thread_id: threadId ?? "", ...mutation }),
      },
    ),
  getModelProfiles: () =>
    request<import("@/lib/types").ModelProfilesResponse>("/settings/models"),
  testModelProfile: (role: string) =>
    request<{
      ok: boolean;
      role: string;
      model: string;
      response?: string;
      error?: string;
    }>("/settings/models/test", {
      method: "POST",
      body: JSON.stringify({ role }),
    }),
};

export type SharedFile = { path: string; version: string; size_bytes: number };
export type SandboxStatus = { status: string; enabled?: boolean; logical_id?: string; generation?: number; [key: string]: unknown };
export type ProjectInstructions = { content: string; revision: string | null; published: { version: string } | null; notice: string };


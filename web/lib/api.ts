import type {
  GraphResponse,
  HealthResponse,
  Message,
  Paper,
  ProfileResponse,
  RecommendationResponse,
  Run,
  RunEvent,
  Thread,
} from "@/lib/types";

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL ?? "/api/v2";

async function request<T>(
  path: string,
  init?: RequestInit,
): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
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
      const payload = (await response.json()) as { detail?: string };
      detail = payload.detail ?? detail;
    } catch {
      // Keep the status text when the server did not return JSON.
    }
    throw new Error(detail);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

export const api = {
  health: () => request<HealthResponse>("/health"),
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
  listThreads: () => request<Thread[]>("/threads"),
  createThread: (title: string) =>
    request<Thread>("/threads", {
      method: "POST",
      body: JSON.stringify({ title, metadata: {} }),
    }),
  listMessages: (threadId: string) =>
    request<Message[]>(`/threads/${encodeURIComponent(threadId)}/messages`),
  createRun: (threadId: string, goal: string, mode: string, sync = false) =>
    request<Run>(`/threads/${encodeURIComponent(threadId)}/runs`, {
      method: "POST",
      body: JSON.stringify({ goal, mode, sync }),
    }),
  getRun: (runId: string) =>
    request<Run>(`/runs/${encodeURIComponent(runId)}`),
  listRunEvents: (runId: string) =>
    request<RunEvent[]>(`/runs/${encodeURIComponent(runId)}/events`),
  resumeRun: (runId: string, approved: boolean, reason = "") =>
    request<Run>(`/runs/${encodeURIComponent(runId)}/resume`, {
      method: "POST",
      body: JSON.stringify({ approved, reason }),
    }),
  cancelRun: (runId: string) =>
    request<Run>(`/runs/${encodeURIComponent(runId)}/cancel`, {
      method: "POST",
    }),
  retryRun: (runId: string) =>
    request<Run>(`/runs/${encodeURIComponent(runId)}/retry`, {
      method: "POST",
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
  ) =>
    request<{ status: string }>("/profile", {
      method: "PUT",
      body: JSON.stringify({
        profile,
        scope,
        thread_id: threadId ?? null,
      }),
    }),
  listProfileSuggestions: (threadId?: string, userId = "default_user") =>
    request<{ suggestions: import("@/lib/types").ProfileSuggestion[] }>(
      `/profile/suggestions?user_id=${encodeURIComponent(userId)}${
        threadId ? `&thread_id=${encodeURIComponent(threadId)}` : ""
      }`,
    ),
  applyProfileSuggestion: (
    suggestionId: string,
    threadId?: string,
    userId = "default_user",
  ) =>
    request<{ status: string }>(
      `/profile/suggestions/${encodeURIComponent(suggestionId)}/apply`,
      {
        method: "POST",
        body: JSON.stringify({ thread_id: threadId ?? "", user_id: userId }),
      },
    ),
  ignoreProfileSuggestion: (
    suggestionId: string,
    threadId?: string,
    userId = "default_user",
  ) =>
    request<{ status: string }>(
      `/profile/suggestions/${encodeURIComponent(suggestionId)}/ignore`,
      {
        method: "POST",
        body: JSON.stringify({ thread_id: threadId ?? "", user_id: userId }),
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


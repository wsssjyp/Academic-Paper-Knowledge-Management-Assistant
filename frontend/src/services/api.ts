import type {
  ProfileSuggestion,
  RecommendationRequest,
  RecommendationResponse,
  RecommendationTurnResponse,
  ResearchProfile,
  ResearchProfilePatch,
  SubgraphResponse,
  ThreadDetailResponse,
  ThreadMessageRequest,
  ThreadProfile,
  ThreadRecord,
  UploadedPaper,
} from '@/types'

const BASE_URL = import.meta.env.VITE_API_BASE_URL ?? ''

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${BASE_URL}${path}`, {
    ...init,
    headers: {
      ...(init?.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
      ...init?.headers,
    },
  })

  if (!response.ok) {
    const rawDetail = await response.text().catch(() => response.statusText)
    let detail = rawDetail
    try {
      const parsed = JSON.parse(rawDetail) as { detail?: string }
      detail = parsed.detail ?? rawDetail
    } catch {
      // Keep the raw text when it is not JSON.
    }
    throw new Error(detail || `Request failed: ${response.status}`)
  }

  if (response.status === 204) {
    return undefined as T
  }

  const rawBody = await response.text()
  if (!rawBody.trim()) {
    return undefined as T
  }

  return JSON.parse(rawBody) as T
}

export async function listPapers() {
  return request<UploadedPaper[]>('/api/papers')
}

export function uploadPaper(file: File) {
  const body = new FormData()
  body.append('file', file)
  return request<UploadedPaper>('/api/papers/upload', {
    method: 'POST',
    body,
  })
}

export function getSubgraph(paperId: string) {
  return request<SubgraphResponse>(
    `/api/graph/subgraph/${encodeURIComponent(paperId)}`,
  )
}

export function createRecommendations(payload: RecommendationRequest) {
  return request<RecommendationResponse>('/api/recommendations', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function listRecommendationThreads() {
  return request<ThreadRecord[]>('/api/recommendation-threads')
}

export function createRecommendationThread(payload: { title?: string } = {}) {
  return request<ThreadRecord>('/api/recommendation-threads', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function getRecommendationThread(threadId: string) {
  return request<ThreadDetailResponse>(
    `/api/recommendation-threads/${encodeURIComponent(threadId)}`,
  )
}

export function updateRecommendationThread(
  threadId: string,
  payload: { title: string },
) {
  return request<ThreadRecord>(
    `/api/recommendation-threads/${encodeURIComponent(threadId)}`,
    {
      method: 'PATCH',
      body: JSON.stringify(payload),
    },
  )
}

export function deleteRecommendationThread(threadId: string) {
  return request<void>(
    `/api/recommendation-threads/${encodeURIComponent(threadId)}`,
    { method: 'DELETE' },
  )
}

export function sendRecommendationMessage(
  threadId: string,
  payload: ThreadMessageRequest,
) {
  return request<RecommendationTurnResponse>(
    `/api/recommendation-threads/${encodeURIComponent(threadId)}/messages`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  )
}

export function patchRecommendationThreadProfile(
  threadId: string,
  payload: ThreadProfile,
) {
  return request<ThreadRecord>(
    `/api/recommendation-threads/${encodeURIComponent(threadId)}/profile`,
    {
      method: 'PATCH',
      body: JSON.stringify(payload),
    },
  )
}

export function getResearchProfile() {
  return request<ResearchProfile>('/api/research-profile')
}

export function updateResearchProfile(payload: ResearchProfilePatch) {
  return request<ResearchProfile>('/api/research-profile', {
    method: 'PATCH',
    body: JSON.stringify(payload),
  })
}

export function resetResearchProfile() {
  return request<ResearchProfile>('/api/research-profile/reset', {
    method: 'POST',
  })
}

export function listProfileSuggestions() {
  return request<ProfileSuggestion[]>('/api/research-profile/suggestions')
}

export function applyProfileSuggestion(suggestionId: string) {
  return request<ProfileSuggestion>(
    `/api/research-profile/suggestions/${encodeURIComponent(suggestionId)}/apply`,
    { method: 'POST' },
  )
}

export function ignoreProfileSuggestion(suggestionId: string) {
  return request<ProfileSuggestion>(
    `/api/research-profile/suggestions/${encodeURIComponent(suggestionId)}/ignore`,
    { method: 'POST' },
  )
}

export async function healthCheck() {
  const response = await fetch(`${BASE_URL}/api/health`)
  if (!response.ok) {
    throw new Error('backend unavailable')
  }
  return true
}

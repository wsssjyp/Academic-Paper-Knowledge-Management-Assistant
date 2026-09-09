import type {
  RecommendationRequest,
  RecommendationResponse,
  SubgraphResponse,
  UploadedPaper,
} from '@/types'

export async function listPapers() {
  return request<UploadedPaper[]>('/api/papers')
}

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

  return response.json() as Promise<T>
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

export async function healthCheck() {
  const response = await fetch(`${BASE_URL}/api/health`)
  if (!response.ok) {
    throw new Error('backend unavailable')
  }
  return true
}

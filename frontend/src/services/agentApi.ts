import type {
  AgentApproval,
  AgentConversationDetail,
  AgentRunDetail,
  AgentRunEvent,
} from '@/types'

const BASE_URL = import.meta.env.VITE_API_BASE_URL ?? ''

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${BASE_URL}${path}`, {
    ...init,
    headers: {
      'Content-Type': 'application/json',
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
      // Keep the response text when it is not JSON.
    }
    throw new Error(detail || `Request failed: ${response.status}`)
  }
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

export function listAgentConversations() {
  return request<AgentConversationDetail[]>('/api/agent/conversations')
}

export function createAgentConversation(legacyThreadId?: string | null) {
  return request<AgentConversationDetail>('/api/agent/conversations', {
    method: 'POST',
    body: JSON.stringify({ legacy_thread_id: legacyThreadId ?? null }),
  })
}

export function createAgentRun(payload: {
  goal: string
  mode?: string
  conversation_id?: string
}) {
  return request<AgentRunDetail>('/api/agent/runs', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function getAgentRun(runId: string) {
  return request<AgentRunDetail>(
    `/api/agent/runs/${encodeURIComponent(runId)}`,
  )
}

export function resumeAgentRun(runId: string) {
  return request<AgentRunDetail>(
    `/api/agent/runs/${encodeURIComponent(runId)}/resume`,
    { method: 'POST' },
  )
}

export function cancelAgentRun(runId: string) {
  return request<AgentRunDetail>(
    `/api/agent/runs/${encodeURIComponent(runId)}/cancel`,
    { method: 'POST' },
  )
}

export function retryAgentRun(runId: string) {
  return request<AgentRunDetail>(
    `/api/agent/runs/${encodeURIComponent(runId)}/retry`,
    { method: 'POST' },
  )
}

export function decideAgentApproval(
  runId: string,
  approvalId: string,
  approved: boolean,
  reason?: string,
) {
  return request<AgentRunDetail>(
    `/api/agent/runs/${encodeURIComponent(runId)}/approvals/${encodeURIComponent(approvalId)}`,
    {
      method: 'POST',
      body: JSON.stringify({ approved, reason }),
    },
  )
}

const EVENT_TYPES = [
  'run.created',
  'plan.created',
  'step.started',
  'step.succeeded',
  'tool_call.started',
  'approval_required',
  'tool_call.succeeded',
  'tool_call.failed',
  'tool_call.unknown',
  'plan.replanned',
  'run.waiting_approval',
  'run.waiting_for_input',
  'run.paused',
  'run.succeeded',
  'run.failed',
  'run.cancelled',
]

export function subscribeAgentEvents(
  runId: string,
  onEvent: (event: AgentRunEvent) => void,
  afterSeq = 0,
) {
  const url = `${BASE_URL}/api/agent/runs/${encodeURIComponent(runId)}/events?after_seq=${afterSeq}`
  const source = new EventSource(url)
  const listener = (rawEvent: Event) => {
    const event = rawEvent as MessageEvent<string>
    try {
      onEvent(JSON.parse(event.data) as AgentRunEvent)
    } catch {
      // Ignore malformed SSE payloads and keep the stream alive.
    }
  }
  EVENT_TYPES.forEach((eventType) => {
    source.addEventListener(eventType, listener as EventListener)
  })
  return () => source.close()
}

export function approvalOf(
  approvals: AgentApproval[],
): AgentApproval | null {
  return approvals.find((approval) => approval.status === 'pending') ?? null
}

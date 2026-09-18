export interface ResultItem {
  metric_name: string
  value: string
  dataset: string
}

export interface MethodImprovement {
  improved_method: string
  baseline_method: string
  description: string
}

export interface TagSet {
  raw_keywords: string[]
  directions: string[]
  proposed_methods: string[]
  compared_methods: string[]
  datasets: string[]
  innovations: string[]
  result_summaries: string[]
  results: ResultItem[]
  method_improvements: MethodImprovement[]
}

export interface UploadedPaper {
  paper_id: string
  title: string
  authors: string[]
  year: number | null
  abstract: string
  arxiv_id: string | null
  filename: string
  full_text?: string
  chunks?: string[]
  dedup_key?: string
  file_hash?: string
  tags?: TagSet | null
}

export interface GraphTarget {
  name: string
  paper_count?: number
}

export type GraphRelationType =
  | 'BELONGS_TO'
  | 'PROPOSES'
  | 'COMPARES_WITH'
  | 'IMPROVES_ON'

export interface GraphEdge {
  type: GraphRelationType
  target: GraphTarget
}

export interface GraphPaper {
  paper_id: string
  title: string
  authors: string[]
  year: number | null
  abstract: string
  arxiv_id: string | null
  filename: string
  raw_keywords: string[]
  directions: string[]
  proposed_methods: string[]
  compared_methods: string[]
  innovations: string[]
  datasets: string[]
  result_summaries: string[]
  method_improvements: MethodImprovement[]
}

export interface SubgraphResponse {
  paper: GraphPaper | null
  edges: GraphEdge[]
}

export interface RecommendationRequest {
  query: string
  top_k: number
}

export interface RecommendationExperiment {
  title: string
  objective: string
  rationale: string
  related_papers: string[]
  methods: string[]
  datasets: string[]
  evaluation: string
}

export interface RecommendationSource {
  paper_id: string
  title: string
  abstract: string
  rank: number
  score: number
  graph_context_available: boolean
  retrieval_context: Record<string, unknown>
  context: Record<string, unknown>
}

export interface RecommendationReport {
  summary: string
  experiments: RecommendationExperiment[]
  risks: string[]
  next_steps: string[]
}

export interface RecommendationResponse {
  query: string
  sources: RecommendationSource[]
  report: RecommendationReport
}

export type WorkspaceKey =
  | 'library'
  | 'agent'
  | 'recommendations'
  | 'research'

export type MessageRole = 'user' | 'assistant'
export type MessageStatus = 'pending' | 'completed' | 'failed'

export interface MessageRecord {
  id: string
  thread_id: string
  role: MessageRole
  content: string
  status: MessageStatus
  report?: RecommendationReport | null
  sources: RecommendationSource[]
  memory: Record<string, unknown> | null
  rewritten_query?: string | null
  error?: string | null
  reply_to_message_id?: string | null
  created_at: string
}

export interface ThreadProfile {
  research_directions?: string[]
  resources?: string[]
  data_constraints?: string[]
  method_preferences?: string[]
  fixed_papers?: string[]
  custom_fields?: Record<string, string>
  field_sources?: Record<string, unknown>
}

export interface ThreadRecord {
  id: string
  title: string
  summary: string
  summary_updated_at?: string | null
  thread_profile: ThreadProfile
  created_at: string
  updated_at: string
}

export interface ThreadDetailResponse {
  thread: ThreadRecord
  messages: MessageRecord[]
}

export interface ThreadMessageRequest {
  content?: string
  top_k?: number
  retry_message_id?: string
}

export interface RecommendationTurnResponse {
  thread: ThreadRecord
  user_message: MessageRecord
  assistant_message?: MessageRecord | null
  sources: RecommendationSource[]
  report?: RecommendationReport | null
  memory: Record<string, unknown> | null
  error?: string | null
}

export interface ResearchProfile {
  id?: string
  user_id?: string | null
  research_directions: string[]
  resources: string[]
  data_constraints: string[]
  method_preferences: string[]
  fixed_papers: string[]
  custom_fields: Record<string, string>
  field_sources: Record<string, unknown>
  updated_at?: string | null
}

export type ResearchProfilePatch = Partial<
  Pick<
    ResearchProfile,
    | 'research_directions'
    | 'resources'
    | 'data_constraints'
    | 'method_preferences'
    | 'fixed_papers'
    | 'custom_fields'
  >
>

export interface ProfileSuggestion {
  id: string
  field_key: string
  value: unknown
  value_json?: unknown
  source_thread_id?: string | null
  source_message_id?: string | null
  status: 'pending' | 'applied' | 'ignored'
  created_at: string
}

export type AgentMode =
  | 'fixed'
  | 'react'
  | 'plan_execute'
  | 'needs_clarification'

export type AgentRunStatus =
  | 'RUNNING'
  | 'WAITING_APPROVAL'
  | 'WAITING_FOR_INPUT'
  | 'PAUSED'
  | 'SUCCEEDED'
  | 'FAILED'
  | 'CANCELLED'

export type AgentStepStatus =
  | 'PENDING'
  | 'READY'
  | 'RUNNING'
  | 'WAITING_APPROVAL'
  | 'SUCCEEDED'
  | 'FAILED'
  | 'SKIPPED'
  | 'CANCELLED'

export type AgentToolCallStatus =
  | 'PENDING'
  | 'EXECUTING'
  | 'AWAITING_APPROVAL'
  | 'SUCCEEDED'
  | 'FAILED'
  | 'UNKNOWN'
  | 'CANCELLED'

export interface AgentConversation {
  id: string
  legacy_thread_id: string | null
  created_at: string
  updated_at: string
}

export interface AgentTurn {
  id: string
  conversation_id: string
  parent_turn_id: string | null
  resumes_run_id: string | null
  type: 'user' | 'clarification'
  content: string
  created_at: string
}

export interface AgentJob {
  id: string
  conversation_id: string
  root_turn_id: string
  status: 'QUEUED' | 'RUNNING' | 'SUCCEEDED' | 'FAILED' | 'CANCELLED'
  created_at: string
  updated_at: string
}

export interface AgentRun {
  id: string
  job_id: string
  root_turn_id: string
  plan_id: string | null
  plan_version: number | null
  mode: AgentMode | string
  status: AgentRunStatus
  failure_code: string | null
  control_code: string | null
  actor_id: string
  started_at: string | null
  finished_at: string | null
  created_at: string
  updated_at: string
}

export interface AgentPlan {
  id: string
  turn_id: string
  version: number
  mode: string
  status: string
  summary: string
  expected_outcome: string
  estimated_steps: number
  created_at: string
  finished_at: string | null
}

export interface AgentStep {
  id: string
  plan_id: string
  action_id: string
  tool_name: string
  args_json: Record<string, unknown>
  status: AgentStepStatus
  dependencies_json: string[]
  max_retries: number
  expected_output_schema_json: Record<string, unknown> | null
  evidence_refs_json: string[]
  supersedes_step_id: string | null
  started_at: string | null
  finished_at: string | null
  created_at: string
}

export interface AgentToolCall {
  id: string
  run_id: string
  step_id: string
  action_id: string
  tool_name: string
  args_json: Record<string, unknown>
  arguments_snapshot_json: Record<string, unknown>
  status: AgentToolCallStatus
  attempt: number
  idempotency_key: string
  result_json: Record<string, unknown> | null
  error_json: Record<string, unknown> | null
  evidence_refs_json: string[]
  approval_id: string | null
  actor_id: string
  started_at: string | null
  finished_at: string | null
  created_at: string
}

export interface AgentApproval {
  id: string
  run_id: string
  tool_call_id: string
  status: 'pending' | 'approved' | 'rejected' | 'expired'
  requested_at: string
  decided_at: string | null
  actor_id: string
  decision_reason: string | null
}

export interface AgentEvidence {
  id: string
  run_id: string
  step_id: string | null
  tool_call_id: string | null
  source_type: string
  paper_id: string | null
  chunk_id: string | null
  page: number | null
  excerpt: string
  score: number | null
  graph_path: string[] | null
  content_hash: string
  seq: number
  created_at: string
}

export interface AgentAnswer {
  run_id: string
  status: string
  mode: string
  answer: string
  claims: Array<{
    claim_id: string
    claim: string
    evidence_ids: string[]
    confidence: number
  }>
  citations: Array<{ evidence_id: string }>
  suggested_actions: string[]
  memory_changes_refs: string[]
  usage: {
    tokens: number
    cost: number
    elapsed_ms: number
  }
}

export interface AgentRunDetail {
  run: AgentRun
  conversation: AgentConversation
  job: AgentJob
  plan: AgentPlan | null
  steps: AgentStep[]
  tool_calls: AgentToolCall[]
  approvals: AgentApproval[]
  evidence: AgentEvidence[]
  answer: AgentAnswer | null
  latest_event_seq: number
}

export interface AgentConversationDetail {
  conversation: AgentConversation
  runs: AgentRun[]
}

export interface AgentRunEvent {
  seq: number
  event_type:
    | 'run.created'
    | 'plan.created'
    | 'step.started'
    | 'step.succeeded'
    | 'tool_call.started'
    | 'approval_required'
    | 'tool_call.succeeded'
    | 'tool_call.failed'
    | 'tool_call.unknown'
    | 'plan.replanned'
    | 'run.waiting_approval'
    | 'run.waiting_for_input'
    | 'run.paused'
    | 'run.succeeded'
    | 'run.failed'
    | 'run.cancelled'
    | string
  payload_json: Record<string, unknown>
  created_at: string
}

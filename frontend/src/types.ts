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

export type WorkspaceKey = 'library' | 'recommendations' | 'research'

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

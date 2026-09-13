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

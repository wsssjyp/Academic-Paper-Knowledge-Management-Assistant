export interface TagSet {
  directions: string[]
  proposed_methods: string[]
  compared_methods: string[]
  datasets: string[]
  innovations: string[]
  results: Array<{ metric_name: string; value: string; dataset: string }>
  method_improvements: Array<{
    improved_method: string
    baseline_method: string
    description: string
  }>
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
  [key: string]: unknown
}

export interface GraphEdge {
  type: string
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
  tags?: TagSet | null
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
  rank: number
  score: number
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

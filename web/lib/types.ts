export type HealthResponse = {
  status: string;
  service: string;
  dependencies: Record<string, string>;
};

export type Paper = {
  paper_id: string;
  title: string;
  authors: string[];
  year: number | null;
  abstract: string;
  arxiv_id: string | null;
  filename: string;
  status: string;
  error: string | null;
  tags: {
    directions?: string[];
    proposed_methods?: string[];
    datasets?: string[];
    result_summaries?: string[];
    innovations?: string[];
  };
  created_at: string;
  updated_at: string;
};

export type GraphResponse = {
  paper: Paper | null;
  nodes: Array<Record<string, unknown> & { type?: string; name?: string }>;
  edges: Array<{
    type: string;
    source: string;
    target: string;
    target_type: string;
  }>;
};

export type Thread = {
  id: string;
  title: string;
  user_id: string;
  metadata: Record<string, unknown>;
  created_at: string;
  updated_at: string;
};

export type Message = {
  id: string;
  thread_id: string;
  role: string;
  content: string;
  metadata: Record<string, unknown>;
  created_at: string;
};

export type Run = {
  id: string;
  thread_id: string;
  user_id: string;
  status: string;
  mode: string;
  input: { goal?: string };
  output: {
    summary?: string;
    claims?: Array<Record<string, unknown>>;
    citations?: Array<Record<string, unknown>>;
  } | null;
  state: {
    retry_count?: number;
    checkpoint_thread_id?: string;
    reconcile_reason?: string;
    interrupt?: {
      type?: string;
      tool_name?: string;
      arguments?: Record<string, unknown>;
      tool_call_id?: string;
    };
  };
  error: string | null;
  created_at: string;
  updated_at: string;
};

export type RunEvent = {
  id: number;
  run_id: string;
  seq: number;
  type: string;
  event_key: string | null;
  parent_id: string | null;
  status: string | null;
  payload: Record<string, unknown>;
  created_at: string;
};

export type RecommendationSource = {
  paper_id: string;
  title: string;
  abstract: string;
  rank: number;
  score: number;
};

export type RecommendationResponse = {
  query: string;
  sources: RecommendationSource[];
  report: {
    summary: string;
    experiments: Array<{
      title: string;
      objective: string;
      rationale: string;
      related_papers: string[];
      methods: string[];
      datasets: string[];
      evaluation: string;
    }>;
    risks: string[];
    next_steps: string[];
  };
};

export type ProfileResponse = {
  global_profile: Record<string, unknown>;
  thread_profile: Record<string, unknown>;
  summary: Record<string, unknown>;
  suggestions: ProfileSuggestion[];
};

export type ProfileSuggestion = {
  id: string;
  status: string;
  scope: string;
  field: string;
  value: unknown;
  reason?: string;
  created_at: string;
};

export type ModelProfilesResponse = {
  base_url: string | null;
  profiles: Record<
    string,
    {
      model: string;
      configured: boolean;
    }
  >;
};


export type HealthResponse = {
  status: string;
  service: string;
  dependencies: Record<string, string>;
};

export type AuthUser = {
  id: string;
  username: string;
  display_name: string;
};

export type Paper = {
  ingestion?: { stage: string; batches_total: number; batches_completed: number; error_code?: string | null } | null;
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
    compared_methods?: string[];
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
    source_label?: string;
    target_label?: string;
  }>;
};

export type ResearchOptions = { allow_external_search: boolean; retrieval_top_k: number; selected_paper_ids: string[]; selected_material_ids: string[] };
export type FinalAnswer = { summary: string; claims?: Array<Record<string, unknown>>; citations?: Array<Record<string, unknown>>; artifacts?: Array<Record<string, unknown>>; candidate_versions?: Array<Record<string, unknown>>; missing_facts?: string[]; experiments?: Array<{ id: string; title: string; objective: string; rationale: string; methods: string[]; datasets: string[]; evaluation: string; evidence_ids: string[] }>; risks?: string[]; next_steps?: string[] };


export type Thread = {
  archived_at?: string | null;
  id: string;
  title: string;
  user_id: string;
  project_id: string | null;
  graph_version: string;
  active_run_id?: string | null;
  metadata: Record<string, unknown>;
  created_at: string;
  updated_at: string;
};

export type Message = {
  answer?: FinalAnswer | null;
  id: string;
  thread_id: string;
  role: string;
  content: string | Array<Record<string, unknown>>;
  metadata: Record<string, unknown>;
  created_at: string | null;
  tool_calls?: Array<{ id: string; name: string; args: Record<string, unknown> }>;
  tool_call_id?: string;
  name?: string;
  status?: string;
  artifact?: Record<string, unknown>;
};
export type MessagePage = { messages: Message[]; checkpoint_id: string | null; next_cursor: string | null };
export type HistoryTask = { id: string; name: string; namespace: string; error: string | null; status: string; interrupts: Array<{ id: string; value: RunInterrupt }> };
export type ThreadState = { thread_id: string; project_id: string | null; graph_version: string; checkpoint_id: string | null; active_run: Run | null; queue: Run[]; delivery: Run[]; interrupts: Array<{ id: string; value: RunInterrupt }>; tasks: HistoryTask[]; subagents: Array<{ namespace: string; checkpoint_id: string; next: string[]; tasks: HistoryTask[]; interrupts: Array<{ id: string; value: RunInterrupt }> }>; memory_sync?: Record<string, unknown> };

export type RunKind = "sync" | "async";

export type ContextReference = string | { reference?: string; ref?: string; title?: string; message_id?: string };
export type ContextStatus = {
  enabled: boolean;
  events?: RunEvent[];
  budget?: { input_tokens?: number; budget_tokens?: number; effective_budget?: number; estimated?: boolean; [key: string]: unknown };
  last_result?: { status?: string; reason?: string; before_tokens?: number; after_tokens?: number; [key: string]: unknown };
  coverage?: { complete?: boolean; indexed?: number; total?: number; projected?: number; eligible?: number; keyword?: number; semantic_pending?: number; stale?: number; status?: string; degraded?: boolean; [key: string]: unknown };
  recoverable_error?: string | { message?: string; reason?: string } | null;
  branches?: Array<{ id: string; title?: string; message_ids?: string[]; status?: string; references?: ContextReference[] }>;
  summary?: { version?: number; references?: ContextReference[]; sources?: ContextReference[]; [key: string]: unknown };
};
export type ContextRead = { content: string; reference: string; next_cursor?: string | null; source_time?: string; sha256?: string; [key: string]: unknown };

export type ApprovalDecision = {
  tool_call_id: string;
  action: "approve" | "reject";
};

export type ResumeRunPayload = { interrupt_id: string; checkpoint_id: string } & (
  | { type: "context_recovery" }
  | { type: "intent_recovery" }
  | { type: "workspace_authorization"; approved: boolean }
  | {
      type: "approval";
      decisions: ApprovalDecision[];
    }
  | {
      type: "information_request";
      information: string;
    });

export type InterruptToolCall = {
  tool_call_id: string;
  tool_name: string;
  arguments: Record<string, unknown>;
};

export type RunInterrupt = {
  project_id?: string;
  target_path?: string;
  task_type?: string;
  run_id?: string;
  target_range?: { start_line: number; end_line: number } | null;
  attachment_ids?: string[];
  base_version_id?: string;
  operations?: string[];
  skills?: Array<{ namespace: string; name: string; skill_id: string }>;
  scope?: Record<string, unknown>;
  type?: string;
  interrupt_id?: string;
  tool_name?: string;
  arguments?: Record<string, unknown>;
  tool_call_id?: string;
  tool_calls?: InterruptToolCall[];
  clarification?: string;
  question?: string;
  reason?: string;
  message?: string;
  questions?: Array<{ question: string; suggestion?: string }>;
};

export type ToolErrorDetail = { version: number; code: string; message: string; category: string; next_action: "correct_arguments" | "wait" | "stop" | "reconcile"; retryable: boolean; operation_id?: string | null; attempt?: number; retry_after_ms?: number | null; outcome?: string; budget?: { dimension: string; limit: number; used: number } | null };
export type ToolOperation = { id: string; tool_name: string; status: string; error?: string | null; business_result_id?: string | null; created_at: string; started_at?: string | null; finished_at?: string | null };

export type TaskBudget = {
  max_tokens?: number | null; max_cost?: number | null; max_iterations?: number;
  max_tool_calls?: number; max_time_ms?: number;
};
export type BudgetRetry = { checkpoint_id: string; budget: TaskBudget };
export type ModelCapabilities = {
  model?: string; context_window?: number; max_output_tokens?: number; output_reserve?: number;
  safety_margin?: number; input_budget?: number; source?: string; tokenizer?: string | null;
};
export type ExecutionPolicy = { version: string; models?: Record<string, ModelCapabilities>; limits?: TaskBudget };
export type BudgetState = {
  tokens?: number; cost?: number | null; iterations?: number; tool_calls?: number; elapsed_ms?: number;
  limits?: TaskBudget; [key: string]: unknown;
};
export type Run = {
  id: string;
  thread_id: string;
  user_id: string;
  queue_sequence?: number;
  user_message_id?: string | null;
  checkpoint_id?: string | null;
  status: string;
  mode: string;
  kind: RunKind | string;
  done: boolean;
  delivered: boolean;
  delivery_status: string;
  artifact_id: string | null;
  parent_run_id: string | null;
  input: { goal?: string; budget?: TaskBudget; execution_policy?: ExecutionPolicy };
  output: {
    artifacts?: Array<{ id?: string; artifact_id?: string; name?: string; media_type?: string; missing_facts?: string[]; size_bytes?: number; version_id?: string }>;
    candidate_versions?: Array<Record<string, unknown>>;
    candidate_id?: string;
    summary?: string;
    claims?: Array<Record<string, unknown>>;
    citations?: Array<Record<string, unknown>>;
  } | null;
  state: {
    error_detail?: ToolErrorDetail;
    budget_state?: BudgetState;
    retry_count?: number;
    checkpoint_thread_id?: string;
    checkpoint_id?: string;
    reconcile_reason?: string;
    interrupt?: RunInterrupt;
  };
  error: string | null;
  created_at: string;
  updated_at: string;
  done_at: string | null;
  delivered_at: string | null;
};

export type WorkspaceRunOptions = {
  budget?: TaskBudget;
  draft_revision?: number;
  research_options?: ResearchOptions;
  idempotency_key?: string;
  project_id?: string;
  task_type?: "analysis" | "writing" | "compile";
  target_path?: string;
  target_range?: { start_line: number; end_line: number };
  attachment_ids?: string[];
};
export type WorkNoteJob = { id: string; status: string; source_event_id: string; sources: Record<string, unknown>; attempts: number; error: string | null };
export type ChapterProgress = { id: string; title: string; path: string; line: number; source_revision: number | null; observed_revision: number | null; status: string; confirmed: boolean; removed?: boolean; thinking: string; completed: string; remaining: string; next_action: string };
export type ChapterProgressEdit = Pick<ChapterProgress, "status" | "thinking" | "completed" | "remaining" | "next_action"> & { base_revision: number; draft_revision: number | null };
export type WorkNote = { chapters?: ChapterProgress[]; draft_reference?: { main_file?: string; draft_revision?: number | null; warnings?: string[] }; current_draft_revision?: number | null; chapters_stale?: boolean; path: string; project_id: string | null; revision: number; content: string; content_hash: string; sources: Record<string, unknown>; sync_status: string; update_jobs: WorkNoteJob[]; updated_at?: string };
export type WorkNoteRevision = { revision: number; content: string; content_hash: string; author: string; sources: Record<string, unknown>; status: string; created_at: string };
export type MemoryEntryStatus = "pending" | "active" | "superseded" | "expired" | "archived" | "forgotten" | "rejected";
export type MemoryEntryKind = "fact" | "preference" | "decision" | "todo" | "suggestion" | "legacy_candidate";
export type MemoryEntry = {
  id: string; project_id: string | null; scope: "project" | "global"; kind: MemoryEntryKind;
  content: string; fact_key: string; revision: number; status: MemoryEntryStatus; pinned: boolean;
  source_time?: string | null; valid_from?: string | null; valid_until?: string | null;
  supersedes_id?: string | null; superseded_by_id?: string | null; evidence_ids?: string[];
  metadata?: { correction_quote?: string; target_revision?: number; conflict?: string; [key: string]: unknown };
};
export type MemoryEntryPage = { items: MemoryEntry[]; next_cursor: string | null };
export type MemoryEvidence = { id: string; kind: string; source_id: string; content_hash: string; excerpt: string; locator?: Record<string, unknown> | string | null; source_time?: string | null };
export type MemorySources = { items: MemoryEvidence[]; revisions: Array<{ revision: number; snapshot: MemoryEntry; created_at: string }> };
export type MemoryEntryEdit = {
  project_id?: string; content: string; kind: MemoryEntryKind; fact_key: string; scope?: "project" | "global";
  global_explicit?: boolean; source: { kind: "manual"; excerpt: string }; base_revision: number;
  idempotency_key: string; valid_until?: string | null;
};
export type MemoryEntryAction = "confirm" | "reject" | "pin" | "unpin" | "archive" | "forget" | "restore";
export type MemoryMode = "off" | "shadow" | "on";
export type MemorySyncStatus = {
  mode: MemoryMode; extraction: { pending: number; failed: number }; index: { pending: number; failed: number };
  degraded: boolean; watermark: string | number | Record<string, unknown> | null; constraints_overflow?: boolean; coverage_incomplete?: boolean;
  source_jobs?: Array<{ id: string; status: string; attempts: number; error?: string | null; source_event_id: string; updated_at?: string | null }>;
};
export type WorkspaceProject = { id: string; name: string; template_version: string; current_version_id: string | null; created_at: string };
export type WorkspaceFile = { path: string; content: string; version_id: string | null };
export type WorkspaceMaterial = { id: string; filename: string; media_type?: string; sha256?: string; size_bytes: number; created_at: string };
export type WorkspaceCandidate = { id: string; path: string; content: string; base_version_id: string | null; status: string; missing_facts: string[]; source_ids: string[] };
export type WorkspaceVersion = { id: string; created_at: string; reason?: string; missing_facts: string[]; source_ids: string[] };
export type WorkspaceSkill = { id: string; name: string; version: string; status: string; manifest: Record<string, unknown> };
export type WorkspaceProjectSkill = { name: string; skill_id: string; history: string[]; pending_operation_id: string | null };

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
  memory_meta?: Partial<Record<"global" | "thread", { entry_id: string | null; revision: number; mode: MemoryMode }>>;
};

export type ProfileMutation = { base_revision?: number; base_entry_id?: string | null; idempotency_key?: string };
export type ProfileSaveResult = { status: string; memory_entry?: MemoryEntry; revision?: number; entry_id?: string | null };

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
      capabilities?: ModelCapabilities;
      configuration_error?: string | null;
    }
  >;
};

export type DraftAsset = { sha256: string; size_bytes: number; media_type: string };
export type ProjectDraft = { revision: number; revision_id: string; base_version_id: string | null; files: Record<string, string>; assets: Record<string, DraftAsset>; main_file: string; candidate_ids: string[]; conflicts: Array<Record<string, unknown>> };
export type DraftImport = { replaceable_defaults?: string[]; import_id: string; files: Array<{ path: string; kind: string; size_bytes: number; overwrite: boolean }>; tex_files: string[]; requires_main_file: boolean; font_corrections?: Array<{ path: string; original: string; replacement: string }> };

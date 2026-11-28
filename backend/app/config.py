"""Application configuration via Pydantic Settings."""

from pathlib import Path
from typing import Annotated, Literal
from pydantic import Field, model_validator
import math

from pydantic_settings import BaseSettings, SettingsConfigDict


BACKEND_DIR = Path(__file__).resolve().parent.parent
GRAPH_GENERATION_PATTERN = r"^[a-z][a-z0-9_]{0,31}$"
GraphGeneration = Annotated[str, Field(pattern=GRAPH_GENERATION_PATTERN, max_length=32)]


class Settings(BaseSettings):
    """Central configuration loaded from .env file."""

    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # OpenAI
    openai_api_key: str | None = None
    openai_base_url: str | None = None

    # Embeddings (OpenAI-compatible providers such as Alibaba Cloud Bailian)
    embedding_api_key: str | None = None
    embedding_base_url: str = (
        "https://dashscope.aliyuncs.com/compatible-mode/v1"
    )
    embedding_model: str = "qwen3.7-text-embedding-flash"
    embedding_dim: int | None = None

    # Optional second-stage ranking; never generates or replaces dense vectors.
    rerank_enabled: bool = False
    retrieval_mode: Literal["hybrid", "sparse_only"] = "hybrid"
    crosspaper_evidence_enabled: bool = False
    crosspaper_latency_optimization_enabled: bool = False
    crosspaper_latency_strategy: Literal["parallel-v1", "excerpts-v2", "incremental-v2"] = "incremental-v2"
    rerank_model: str = "qwen3.7-text-rerank"
    rerank_url: str | None = None
    rerank_api_key: str | None = None
    rerank_timeout_seconds: float = Field(default=8, gt=0, le=30, allow_inf_nan=False)
    rerank_candidate_limit: int = Field(default=40, ge=1, le=100)
    rerank_max_document_chars: int = Field(default=8000, ge=256, le=30000)
    rerank_max_request_chars: int = Field(default=120000, ge=1000, le=300000)

    # Chat model (OpenAI-compatible providers such as DeepSeek)
    chat_api_key: str | None = None
    chat_base_url: str | None = None
    chat_model: str = "gpt-4o"
    search_model: str | None = None
    read_model: str | None = None
    analyse_model: str | None = None
    writing_model: str | None = None

    # Qdrant
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: str | None = None
    qdrant_collection: str = "papers"
    graph_rag_enabled: bool = False
    graph_rag_mode: Literal["off", "shadow", "on"] | None = None
    graph_shadow_sample_rate: float = Field(default=0.1, ge=0, le=1)
    graph_shadow_project_ids: list[str] = Field(default_factory=list)
    graph_read_generation: GraphGeneration = "legacy"
    graph_mirror_generation: GraphGeneration | None = None
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_database: str = "neo4j"
    neo4j_user: str = "neo4j"
    neo4j_password: str = ""

    @property
    def effective_graph_rag_mode(self) -> str:
        return self.graph_rag_mode or ("on" if self.graph_rag_enabled else "off")

    @property
    def graph_projection_enabled(self) -> bool:
        return self.effective_graph_rag_mode != "off"

    # Storage
    upload_dir: str = "./uploads"
    artifact_dir: str = "./artifacts"
    artifact_ttl_seconds: int = 7 * 24 * 60 * 60
    artifact_inline_max_chars: int = 12_000
    agent_delivery_poll_seconds: float = 2.0
    agent_max_steps: int = 8
    agent_max_iterations: int = 12
    agent_max_tool_calls: int = 20
    agent_max_replans: int = 1
    agent_max_time_ms: int = 120_000
    agent_max_tokens: int = 20_000
    agent_max_cost: float = 1.0
    agent_context_char_budget: int = 16_000
    intent_router_mode: Literal["off", "on"] = "off"
    intent_router_model: str | None = None
    intent_router_timeout_seconds: float = Field(default=20, gt=0, le=120, allow_inf_nan=False)
    intent_router_input_char_budget: int = Field(default=16_000, ge=2000, le=64_000)
    # Context rollout is independent of memory and Run cumulative token limits.
    model_budget_enabled: bool = False
    model_capabilities_json: str = "{}"
    model_budget_max_time_ms: int = 600_000
    model_budget_max_iterations: int = 32
    model_budget_max_tool_calls: int = 64
    context_management_enabled: bool = False
    context_work_budget: int = 64_000
    context_model_window: int | None = None
    context_output_reserve: int = 8192
    context_trigger_ratio: float = 0.75
    context_target_ratio: float = 0.5
    context_min_turn_interval: int = 4
    context_min_reduction: float = 0.2
    context_max_batches: int = 3
    context_branch_similarity: float = 0.35
    context_branch_confidence: float = 0.9
    context_tokenizer_encoding: str | None = None
    memory_recent_rounds: int = 6
    memory_summary_interval: int = 4
    agent_clarification_min_chars: int = 0

    # Infrastructure
    postgres_url: str = (
        "postgresql+asyncpg://paper:paper@localhost:5432/paper_assistant"
    )
    postgres_schema: str = "app"
    langgraph_schema: str = "langgraph"
    auto_create_tables: bool = False
    enable_workers: bool = True
    redis_url: str = "redis://localhost:6379/0"
    # Optional read cache. PostgreSQL remains authoritative on every cache hit.
    checkpoint_cache_enabled: bool = False
    checkpoint_cache_redis_url: str | None = None
    checkpoint_cache_key_prefix: str = Field(default="paper-assistant:checkpoint:v1", min_length=1)
    checkpoint_cache_ttl_seconds: int = Field(default=300, ge=1)
    checkpoint_cache_timeout_seconds: float = Field(default=0.1, gt=0, allow_inf_nan=False)
    checkpoint_cache_max_entry_bytes: int = Field(default=4 * 1024 * 1024, ge=1)
    # Paper-library parsing; project materials retain their existing parser.
    pdf_preprocess_strategy: Literal["compress_then_split", "split_only"] = "compress_then_split"
    ghostscript_executable: str = "gs"
    ghostscript_timeout: float = Field(default=120, gt=0, allow_inf_nan=False)
    mineru_base_url: str = "https://mineru.net"
    mineru_max_bytes: int = Field(default=10_000_000, ge=1, le=10_000_000)
    mineru_max_pages: int = Field(default=20, ge=1, le=20)
    mineru_poll_interval: float = Field(default=3, gt=0, le=60, allow_inf_nan=False)
    mineru_batch_timeout: float = Field(default=900, gt=0, allow_inf_nan=False)
    mineru_language: str = "ch"
    mineru_concurrency: int = Field(default=2, ge=1)
    paper_worker_enabled: bool = False
    parser_uploads: int = Field(default=2, ge=1)
    parser_unfinished: int = Field(default=4, ge=1)
    parser_documents: int = Field(default=2, ge=1)
    parser_cpu_processes: int = Field(default=2, ge=1)
    parser_remote_batches: int = Field(default=4, ge=1)
    parser_batches_per_document: int = Field(default=2, ge=1)
    parser_batch_window: int = Field(default=4, ge=1)
    parser_max_pages: int = Field(default=5000, ge=1)
    parser_max_batches: int = Field(default=1024, ge=1)
    parser_batch_markdown_bytes: int = Field(default=4 * 1024**2, ge=1)
    parser_markdown_bytes: int = Field(default=16 * 1024**2, ge=1)
    parser_image_bytes: int = Field(default=32 * 1024**2, ge=1)
    parser_images_bytes: int = Field(default=2 * 1024**3, ge=1)
    parser_workspace_bytes: int = Field(default=8 * 1024**3, ge=1)
    parser_total_workspace_bytes: int = Field(default=32 * 1024**3, ge=1)
    parser_min_free_bytes: int = Field(default=8 * 1024**3, ge=0)
    parser_pdf_timeout: float = Field(default=900, gt=0)
    parser_pdf_rss_bytes: int = Field(default=1536 * 1024**2, ge=1)
    parser_submit_per_minute: float = Field(default=6, gt=0)
    parser_poll_per_second: float = Field(default=2, gt=0)
    semantic_chunk_target_chars: int = Field(default=3000, ge=1, le=6000)
    semantic_chunk_max_chars: int = Field(default=6000, ge=1, le=6000)
    index_max_chars: int = Field(default=8000, ge=1000, le=8000)
    chunk_max_chars: int = 8000
    chunk_overlap: int = 500
    embedding_batch_size: int = Field(default=20, ge=1)
    embedding_max_batch_size: int = Field(default=20, ge=1)
    langgraph_pool_min_size: int = 1
    langgraph_pool_max_size: int = 10
    mcp_servers: str = ""
    mcp_tool_allowlist: str = ""
    mcp_timeout_seconds: float = 10.0
    mcp_internal_url: str = "http://127.0.0.1:8001/mcp"
    mcp_internal_secret: str | None = None
    mcp_result_max_bytes: int = 1024 * 1024
    tool_argument_corrections: int = Field(default=2, ge=0, le=10)
    service_protection_enabled: bool = False
    # JSON map: dependency -> [tokens_per_second, burst]. Required when enabled.
    service_protection_limits: dict[str, tuple[float, float]] = {}
    service_circuit_threshold: int = Field(default=5, ge=1)
    service_circuit_window_seconds: float = Field(default=30, gt=0)
    service_circuit_cooldown_seconds: float = Field(default=15, gt=0)
    accept_new_runs: bool = True
    otel_service_name: str = "paper-assistant"
    otel_exporter_otlp_endpoint: str | None = None
    rabbitmq_url: str = ""
    task_queue_health_timeout_seconds: float = Field(default=3, gt=0, le=10)
    task_queue_backlog_warning_seconds: int = Field(default=900, ge=1)
    accept_new_uploads: bool = True
    run_event_wakeup_channel: str = "agent_run:events:wakeup:v1"
    allow_anonymous_default_user: bool = False
    auth_cookie_name: str = "paper_assistant_session"
    auth_session_ttl_seconds: int = 7 * 24 * 60 * 60
    auth_cookie_secure: bool = False
    max_upload_bytes: int = Field(default=1024**3, ge=1, le=1024**3)
    external_search_timeout_seconds: float = 20.0
    external_search_concurrency: int = 4
    openalex_api_key: str | None = None
    semantic_scholar_api_key: str | None = None

    # Phase 19 is opt-in until isolated real-environment acceptance is complete.
    sandbox_enabled: bool = False
    sandbox_user_enabled: bool = False
    sandbox_api_url: str = "http://127.0.0.1:8090"
    sandbox_api_key: str | None = None
    sandbox_use_server_proxy: bool = False
    sandbox_image: str = "paper-assistant-sandbox:19"
    sandbox_isolation_profile: str = "paper-offline-v1"
    sandbox_storage_root: str = "./workspace_storage"
    workspace_storage_dir: str = "./workspace_storage/projects"
    sandbox_max_instances: int = 2
    sandbox_idle_seconds: int = 900
    sandbox_command_timeout_seconds: int = 60
    sandbox_run_timeout_seconds: int = 600
    workspace_max_material_bytes: int = 50 * 1024 * 1024
    workspace_max_text_chars: int = 1_000_000
    workspace_skill_max_zip_bytes: int = 10 * 1024 * 1024
    workspace_skill_max_unpacked_bytes: int = 50 * 1024 * 1024
    workspace_skill_max_files: int = 200

    @model_validator(mode="after")
    def validate_service_protection(self):
        if self.rerank_enabled and (not self.rerank_url or not self.rerank_url.startswith(("https://", "http://"))):
            raise ValueError("Enabled reranking requires an explicit RERANK_URL")
        if self.semantic_chunk_target_chars > self.semantic_chunk_max_chars:
            raise ValueError("semantic chunk target cannot exceed hard limit")
        if self.semantic_chunk_max_chars + 1000 > self.index_max_chars:
            raise ValueError("index limit must reserve at least 1000 characters for metadata and context")
        if self.service_protection_enabled:
            required = {"mcp:global", "mcp:user", "mcp:client", "mcp:recovery", "embedding",
                "external:arxiv", "external:openalex", "external:semantic_scholar"}
            if self.rerank_enabled:
                required.add("rerank")
            if not required <= self.service_protection_limits.keys():
                raise ValueError("Enabled service protection requires explicit quotas for every dependency")
            for rate, burst in self.service_protection_limits.values():
                if not all(math.isfinite(v) and v > 0 for v in (rate, burst)) or burst < 1:
                    raise ValueError("Service quotas require finite positive rates and burst >= 1")
        return self

    @property
    def upload_path(self) -> Path:
        """Absolute path to the upload directory."""
        return Path(self.upload_dir).resolve()

    @property
    def artifact_path(self) -> Path:
        """Absolute path to the artifact directory."""
        return Path(self.artifact_dir).resolve()

    @property
    def resolved_chat_api_key(self) -> str | None:
        """Use the dedicated chat key, falling back to the OpenAI key."""
        return self.chat_api_key or self.openai_api_key

    @property
    def resolved_embedding_api_key(self) -> str | None:
        """Return the dedicated embedding key."""
        return self.embedding_api_key

    @property
    def resolved_embedding_base_url(self) -> str:
        """Return the dedicated embedding endpoint."""
        return self.embedding_base_url

    def model_for_role(self, role: str) -> str:
        """Return the configured model for a named Agent role."""
        configured = {
            "search": self.search_model,
            "read": self.read_model,
            "analyse": self.analyse_model,
            "writing": self.writing_model,
        }.get(role)
        return configured or self.chat_model


settings = Settings()

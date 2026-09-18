"""Application configuration via Pydantic Settings."""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Central configuration loaded from .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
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

    # Chat model (OpenAI-compatible providers such as DeepSeek)
    chat_api_key: str | None = None
    chat_base_url: str | None = None
    chat_model: str = "gpt-4o"

    # Qdrant
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: str | None = None
    qdrant_collection: str = "papers"

    # BM25 statistics
    bm25_index_path: str = "./data/bm25_index.json"
    bm25_k1: float = 1.5
    bm25_b: float = 0.75

    # Neo4j
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = "password"

    # Storage
    upload_dir: str = "./uploads"
    recommendations_db_path: str = "./data/recommendations.db"
    agent_db_path: str = "./data/agent.db"
    agent_worker_concurrency: int = 1
    agent_worker_poll_interval: float = 0.05
    agent_max_steps: int = 8
    agent_max_iterations: int = 12
    agent_max_tool_calls: int = 20
    agent_max_replans: int = 1
    agent_max_time_ms: int = 120_000
    agent_max_tokens: int = 20_000
    agent_max_cost: float = 1.0
    agent_context_char_budget: int = 16_000
    memory_recent_rounds: int = 6
    memory_summary_interval: int = 4
    recommendation_context_char_budget: int = 16000
    recommendation_workspace_top_k: int = 10
    # Legacy ChromaDB setting kept so existing .env files still load.
    chroma_persist_dir: str = "./chroma_data"

    @property
    def upload_path(self) -> Path:
        """Absolute path to the upload directory."""
        return Path(self.upload_dir).resolve()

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

    @property
    def bm25_path(self) -> Path:
        """Absolute path to the BM25 statistics file."""
        return Path(self.bm25_index_path).resolve()

    @property
    def recommendation_db_path(self) -> Path:
        """Absolute path to the recommendation SQLite database."""
        return Path(self.recommendations_db_path).resolve()

    @property
    def resolved_agent_db_path(self) -> Path:
        """Absolute path to the autonomous Agent SQLite database."""
        return Path(self.agent_db_path).resolve()


settings = Settings()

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

    # Embeddings (OpenAI-compatible providers such as DeepSeek)
    embedding_api_key: str | None = None
    embedding_base_url: str | None = None
    embedding_model: str = "deepseek-embedding"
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
        """Use the dedicated embedding key, falling back to chat/OpenAI keys."""
        return (
            self.embedding_api_key
            or self.chat_api_key
            or self.openai_api_key
        )

    @property
    def resolved_embedding_base_url(self) -> str | None:
        """Use the embedding endpoint, falling back to chat/OpenAI endpoints."""
        return (
            self.embedding_base_url
            or self.chat_base_url
            or self.openai_base_url
        )

    @property
    def bm25_path(self) -> Path:
        """Absolute path to the BM25 statistics file."""
        return Path(self.bm25_index_path).resolve()


settings = Settings()

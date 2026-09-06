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
    openai_api_key: str

    # Neo4j
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = "password"

    # Storage
    upload_dir: str = "./uploads"
    chroma_persist_dir: str = "./chroma_data"

    @property
    def upload_path(self) -> Path:
        """Absolute path to the upload directory."""
        return Path(self.upload_dir).resolve()


settings = Settings()

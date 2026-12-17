from pathlib import Path

from app.config import BACKEND_DIR, settings


def test_settings_load_env_file_relative_to_backend_directory() -> None:
    assert BACKEND_DIR == Path(__file__).resolve().parents[1]
    assert settings.model_config["env_file"] == BACKEND_DIR / ".env"

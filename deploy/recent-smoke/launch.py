"""Run a small, isolated real-service smoke stack without persisting credentials."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from app.config import settings


def main():
    env = os.environ.copy()
    for name, value in {
        "SMOKE_CHAT_API_KEY": settings.resolved_chat_api_key,
        "SMOKE_CHAT_BASE_URL": settings.chat_base_url or "",
        "SMOKE_CHAT_MODEL": settings.chat_model,
        "SMOKE_EMBEDDING_API_KEY": settings.resolved_embedding_api_key,
        "SMOKE_EMBEDDING_BASE_URL": settings.embedding_base_url,
        "SMOKE_EMBEDDING_MODEL": settings.embedding_model,
    }.items():
        env[name] = value or ""
    command = ["docker", "compose", "-f", str(Path(__file__).with_name("compose.json"))]
    subprocess.run(command + sys.argv[1:], cwd=ROOT, env=env, check=True)


if __name__ == "__main__":
    main()

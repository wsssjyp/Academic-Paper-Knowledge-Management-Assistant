"""Read only an explicit allowlist of isolated deployment facts, never credentials."""
from datetime import datetime
import json
from pathlib import Path
import subprocess
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/testing/unified-repair-2026-11-02"
COMPOSE = ROOT / "deploy/repair-evaluation/generated-compose.json"


def main():
    prefix = ["docker", "compose", "-f", str(COMPOSE), "exec", "-T"]
    code = """import json
from app.config import settings
assert settings.postgres_url.endswith('/repair_acceptance')
print(json.dumps({key:getattr(settings,key,None) for key in ['chat_model','embedding_model','agent_max_tokens','context_management_enabled','intent_router_mode','sandbox_enabled','sandbox_user_enabled','checkpoint_cache_enabled','qdrant_collection','qdrant_url']}))
"""
    response = subprocess.run(prefix + ["api", "python", "-c", code], check=True, capture_output=True, timeout=45)
    settings = json.loads(response.stdout.decode("utf-8"))
    response = subprocess.run(prefix + ["postgres", "psql", "-U", "smoke", "-d", "repair_acceptance", "-At", "-c", "SELECT version(); SELECT version_num FROM alembic_version;"], check=True, capture_output=True, timeout=15)
    database = response.stdout.decode("utf-8").splitlines()
    result = {"observed_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
              "project": "paper-repair-evaluation-20261102", "database": "repair_acceptance",
              "source_mount": "current backend/app read-only", "settings": settings,
              "database_version": database[0], "migration_revision": database[1:],
              "ordinary_application_data_accessed": False}
    with (OUT / "environment.json").open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()

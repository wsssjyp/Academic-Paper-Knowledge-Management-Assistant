import os

import pytest

from app.repositories.agent import AgentStore

os.environ.setdefault("OPENAI_API_KEY", "sk-test")
os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")


@pytest.fixture
def agent_store(tmp_path):
    store = AgentStore(tmp_path / "agent.db")
    store.init_schema()
    return store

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


@pytest.fixture
def agent_run_context(agent_store):
    def create(content: str = "Find a research direction."):
        conversation = agent_store.conversations.create()
        turn = agent_store.turns.create(
            conversation.id,
            "user",
            content=content,
        )
        job = agent_store.jobs.create(conversation.id, turn.id)
        run = agent_store.runs.create(job.id, turn.id)
        return conversation, turn, job, run

    return create

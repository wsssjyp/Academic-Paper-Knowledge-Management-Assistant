from app.agent.memory import (
    AgentMemoryService,
    MemoryChange,
    MemoryOperation,
)
from app.models.agent import MemoryScopeType


def test_memory_load_and_versioned_commit(agent_store, agent_run_context):
    conversation, _, _, run = agent_run_context()
    memory = AgentMemoryService(agent_store)

    empty = memory.load(conversation.id, run.id)
    assert empty.version == 0
    assert empty.data == {}

    first = memory.commit(
        run_id=run.id,
        conversation_id=conversation.id,
        changes=[
            MemoryChange(
                memory_key="focus",
                operation=MemoryOperation.ADD,
                value="hybrid retrieval",
                source_refs=["turn-1"],
                scope_type=MemoryScopeType.THREAD,
            )
        ],
    )
    assert first.versions[0].version == 1

    second = memory.commit(
        run_id=run.id,
        conversation_id=conversation.id,
        changes=[
            MemoryChange(
                memory_key="focus",
                operation=MemoryOperation.ADD,
                value="graph retrieval",
                scope_type=MemoryScopeType.THREAD,
            )
        ],
    )
    assert second.versions[0].version == 2
    loaded = memory.load(conversation.id, run.id)
    assert loaded.data["focus"] == ["hybrid retrieval", "graph retrieval"]


def test_profile_memory_stays_pending(agent_store, agent_run_context):
    conversation, _, _, run = agent_run_context()
    memory = AgentMemoryService(agent_store)

    result = memory.commit(
        run_id=run.id,
        conversation_id=conversation.id,
        changes=[
            MemoryChange(
                memory_key="profile.research_directions",
                operation=MemoryOperation.UPDATE,
                value=["RAG"],
                scope_type=MemoryScopeType.GLOBAL,
            )
        ],
    )

    assert result.versions == []
    assert len(result.pending_profile_suggestions) == 1

from langgraph.store.memory import InMemoryStore

from app.v2.agent.memory import MemoryService


async def _service() -> MemoryService:
    return MemoryService(InMemoryStore())


def test_memory_profile_and_summary_round_trip() -> None:
    import asyncio

    async def scenario() -> None:
        service = await _service()
        await service.save_profile(
            user_id="user-1",
            thread_id="thread-1",
            profile={"directions": ["RAG"]},
            scope="global",
        )
        await service.save_summary(
            user_id="user-1",
            thread_id="thread-1",
            summary="用户关注 RAG 和评测。",
            source_refs=["message-1"],
        )
        memory = await service.load("user-1", "thread-1")
        assert memory["global_profile"]["directions"] == ["RAG"]
        assert memory["summary"]["summary"] == "用户关注 RAG 和评测。"
        assert memory["summary"]["source_refs"] == ["message-1"]

    asyncio.run(scenario())


def test_memory_suggestion_apply_and_ignore() -> None:
    import asyncio

    async def scenario() -> None:
        service = await _service()
        created = await service.save_suggestions(
            user_id="user-1",
            thread_id="thread-1",
            suggestions=[
                {
                    "field": "datasets",
                    "value": ["BEIR", "MTEB"],
                    "reason": "用户多次提到检索评测",
                }
            ],
        )
        suggestion_id = created[0]["id"]
        pending = await service.list_suggestions("user-1", "thread-1")
        assert len(pending) == 1

        applied = await service.decide_suggestion(
            user_id="user-1",
            thread_id="thread-1",
            suggestion_id=suggestion_id,
            action="apply",
        )
        assert applied is not None
        memory = await service.load("user-1", "thread-1")
        assert memory["thread_profile"]["datasets"] == ["BEIR", "MTEB"]
        assert await service.list_suggestions("user-1", "thread-1") == []

    asyncio.run(scenario())


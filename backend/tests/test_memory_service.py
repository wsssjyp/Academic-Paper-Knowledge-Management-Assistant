import json
from types import SimpleNamespace

import pytest

from app.models.recommendation import (
    RecommendationReport,
    RecommendationSource,
    SuggestedExperiment,
)
from app.services.conversation_store import ConversationStore
from app.services.memory_service import (
    extract_profile_suggestions,
    load_memory,
    maybe_update_summary,
    update_thread_profile,
)


@pytest.fixture
def store(tmp_path):
    conversation_store = ConversationStore(tmp_path / "recommendations.db")
    conversation_store.init_schema()
    return conversation_store


def make_source(paper_id: str = "p1") -> RecommendationSource:
    return RecommendationSource(
        paper_id=paper_id,
        title=f"Paper {paper_id}",
        retrieval_context={
            "tags": {
                "directions": ["RAG"],
                "proposed_methods": ["Hybrid Retrieval"],
                "datasets": ["HotpotQA"],
            }
        },
    )


def make_report() -> RecommendationReport:
    return RecommendationReport(
        summary="建议测试混合检索。",
        experiments=[
            SuggestedExperiment(
                title="混合检索实验",
                objective="验证效果。",
                rationale="来源于论文。",
                related_papers=["p1"],
                methods=["Hybrid Retrieval", "Cross Encoder"],
                datasets=["HotpotQA", "Natural Questions"],
                evaluation="F1",
            )
        ],
    )


def test_load_memory_excludes_current_message_and_returns_last_sources(store):
    thread = store.create_thread("Memory")
    first_user = store.create_message(
        thread.id,
        role="user",
        content="第一轮",
        status="completed",
    )
    store.create_message(
        thread.id,
        role="assistant",
        content="第一轮报告",
        status="completed",
        sources=[make_source()],
        reply_to_message_id=first_user.id,
    )
    second_user = store.create_message(
        thread.id,
        role="user",
        content="第二轮",
        status="completed",
    )
    store.create_message(
        thread.id,
        role="assistant",
        content="第二轮报告",
        status="completed",
        sources=[make_source("p2")],
        reply_to_message_id=second_user.id,
    )
    current = store.create_message(
        thread.id,
        role="user",
        content="当前问题",
    )
    store.update_thread(thread.id, summary="已有摘要")

    memory = load_memory(thread.id, exclude_message_id=current.id, store=store)

    assert current.id not in [message.id for message in memory["recent_messages"]]
    assert memory["summary"] == "已有摘要"
    assert memory["last_sources"][0].paper_id == "p2"
    assert memory["global_profile"].research_directions == []
    assert memory["thread_profile"].method_preferences == []


def test_update_thread_profile_merges_report_and_source_signals(store):
    thread = store.create_thread("Profile")
    store.update_thread(
        thread.id,
        thread_profile={
            "research_directions": ["Knowledge Graph"],
            "method_preferences": ["Hybrid Retrieval"],
        },
    )

    updated = update_thread_profile(
        thread.id,
        make_report(),
        [make_source()],
        store=store,
    )

    assert updated is not None
    assert updated.thread_profile.research_directions == [
        "Knowledge Graph",
        "RAG",
    ]
    assert updated.thread_profile.method_preferences == [
        "Hybrid Retrieval",
        "Cross Encoder",
    ]
    assert updated.thread_profile.data_constraints == [
        "HotpotQA",
        "Natural Questions",
    ]


def test_maybe_update_summary_only_runs_on_interval_and_preserves_on_failure(
    store,
):
    thread = store.create_thread("Summary")
    for index in range(3):
        store.create_message(
            thread.id,
            role="user",
            content=f"问题 {index}",
            status="completed",
        )

    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=json.dumps({"summary": "新的滚动摘要"})
                    )
                )
            ]
        )

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )

    assert maybe_update_summary(thread.id, client=client, store=store) is False
    assert calls == []

    store.create_message(
        thread.id,
        role="user",
        content="问题 3",
        status="completed",
    )
    assert maybe_update_summary(thread.id, client=client, store=store) is True
    assert len(calls) == 1
    assert store.get_thread(thread.id).summary == "新的滚动摘要"

    for index in range(4, 8):
        store.create_message(
            thread.id,
            role="user",
            content=f"问题 {index}",
            status="completed",
        )

    def fail(**kwargs):
        raise RuntimeError("LLM unavailable")

    failing_client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=fail))
    )

    assert (
        maybe_update_summary(thread.id, client=failing_client, store=store)
        is False
    )
    assert store.get_thread(thread.id).summary == "新的滚动摘要"


def test_extract_profile_suggestions_is_pending_and_deduplicated(store):
    thread = store.create_thread("Suggestions")
    message = store.create_message(
        thread.id,
        role="user",
        content=(
            "研究方向：RAG、GraphRAG\n"
            "资源：A100\n"
            "数据约束：单卡24GB\n"
            "方法偏好：LoRA\n"
            "固定论文：1706.03762"
        ),
    )

    created = extract_profile_suggestions(
        thread.id,
        message,
        report=make_report(),
        sources=[make_source()],
        store=store,
    )

    assert {suggestion.field_key for suggestion in created} == {
        "research_directions",
        "resources",
        "data_constraints",
        "method_preferences",
        "fixed_papers",
    }
    assert all(suggestion.status == "pending" for suggestion in created)
    assert store.get_profile().research_directions == []

    again = extract_profile_suggestions(thread.id, message, store=store)
    assert again == []
    assert len(store.list_profile_suggestions(status="pending")) == 5

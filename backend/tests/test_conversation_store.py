import sqlite3

import pytest

from app.models.conversation import (
    MessageCreateRequest,
    ThreadCreateRequest,
    ThreadUpdateRequest,
)
from app.models.profile import ProfileFieldsPatch
from app.models.recommendation import (
    RecommendationReport,
    RecommendationSource,
    SuggestedExperiment,
)
from app.services.conversation_store import ConversationStore


@pytest.fixture
def store(tmp_path):
    conversation_store = ConversationStore(tmp_path / "recommendations.db")
    conversation_store.init_schema()
    return conversation_store


def test_default_profile_update_and_reset(store):
    profile = store.get_profile()

    assert profile.id == "default"
    assert profile.user_id is None
    assert profile.research_directions == []
    assert profile.custom_fields == {}
    assert profile.field_sources == {}

    updated = store.update_profile(
        ProfileFieldsPatch(
            research_directions=["RAG"],
            custom_fields={"gpu": "A100"},
        )
    )

    assert updated.research_directions == ["RAG"]
    assert updated.custom_fields == {"gpu": "A100"}
    assert updated.field_sources["research_directions"] == "manual"
    assert updated.field_sources["custom_fields"] == "manual"

    reset = store.reset_profile()

    assert reset.research_directions == []
    assert reset.custom_fields == {}
    assert reset.field_sources == {}


def test_thread_crud_and_delete_cascade(store):
    created = store.create_thread(
        ThreadCreateRequest(title="Graph experiments")
    )

    assert created.title == "Graph experiments"
    assert created.message_count == 0
    assert store.get_thread(created.id) == created

    updated = store.update_thread(
        created.id,
        ThreadUpdateRequest(
            title="Updated",
            summary="Summary",
            thread_profile=ProfileFieldsPatch(
                research_directions=["GraphRAG"],
            ),
        ),
    )

    assert updated is not None
    assert updated.title == "Updated"
    assert updated.summary == "Summary"
    assert updated.thread_profile.research_directions == ["GraphRAG"]
    assert [thread.id for thread in store.list_threads()] == [created.id]

    user_message = store.create_message(
        created.id,
        role="user",
        content="Find a direction",
    )
    assert store.get_thread(created.id).message_count == 1

    assert store.delete_thread(created.id) is True
    assert store.get_thread(created.id) is None
    assert store.get_message(user_message.id) is None
    assert store.delete_thread(created.id) is False


def test_message_persistence_recent_and_unique_assistant_reply(store):
    thread = store.create_thread("Message tests")
    source = RecommendationSource(
        paper_id="paper-1",
        title="Paper one",
        rank=1,
        score=0.9,
    )
    report = RecommendationReport(
        summary="A useful direction",
        experiments=[
            SuggestedExperiment(
                title="Experiment",
                objective="Test it",
                rationale="Because",
                evaluation="Accuracy",
            )
        ],
    )

    first_user = store.create_message(
        thread.id,
        role="user",
        content="First question",
    )
    first_assistant = store.create_message(
        thread.id,
        role="assistant",
        content="First answer",
        status="completed",
        report=report,
        sources=[source],
        memory={"used_rounds": 1},
        rewritten_query="rewritten first question",
        reply_to_message_id=first_user.id,
    )
    store.update_message(first_user.id, status="completed")
    second_user = store.create_message(
        thread.id,
        role="user",
        content="Second question",
    )

    loaded = store.get_message(first_assistant.id)
    assert loaded is not None
    assert loaded.report.summary == "A useful direction"
    assert loaded.sources[0].paper_id == "paper-1"
    assert loaded.memory == {"used_rounds": 1}
    assert loaded.rewritten_query == "rewritten first question"
    assert store.get_assistant_reply(first_user.id).id == first_assistant.id
    assert store.count_completed_user_messages(thread.id) == 1

    recent = store.list_recent_messages(
        thread.id,
        exclude_message_id=second_user.id,
        round_limit=1,
    )
    assert [message.id for message in recent] == [
        first_user.id,
        first_assistant.id,
    ]

    with pytest.raises(sqlite3.IntegrityError):
        store.create_message(
            thread.id,
            role="assistant",
            content="Duplicate answer",
            reply_to_message_id=first_user.id,
        )

    request = MessageCreateRequest(
        content=None,
        top_k=10,
        retry_message_id=first_user.id,
    )
    assert request.retry_message_id == first_user.id
    with pytest.raises(ValueError):
        MessageCreateRequest(content=None, retry_message_id=None)


def test_apply_suggestion_preserves_manual_value(store):
    store.update_profile(
        ProfileFieldsPatch(research_directions=["RAG"])
    )
    suggestion = store.create_profile_suggestion(
        field_key="research_directions",
        value=["GraphRAG"],
    )

    applied = store.apply_profile_suggestion(suggestion.id)

    assert applied is not None
    assert applied.status == "applied"
    profile = store.get_profile()
    assert profile.research_directions == ["RAG", "GraphRAG"]
    assert profile.field_sources["research_directions"] == "manual+auto"
    assert store.list_profile_suggestions(status="pending") == []

    custom = store.create_profile_suggestion(
        field_key="custom_fields.gpu",
        value="H100",
    )
    store.apply_profile_suggestion(custom.id)
    profile = store.get_profile()
    assert profile.custom_fields["gpu"] == "H100"
    assert profile.field_sources["custom_fields"] == "auto"

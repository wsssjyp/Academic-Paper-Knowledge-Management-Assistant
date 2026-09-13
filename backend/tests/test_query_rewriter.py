import json
from types import SimpleNamespace

from app.services.query_rewriter import rewrite_query


def make_client(content: str):
    captured = {}

    def create(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
        )

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    return client, captured


def test_rewrite_query_uses_memory_context() -> None:
    client, captured = make_client(
        json.dumps({"query": "GraphRAG retrieval efficiency experiment"})
    )

    rewritten = rewrite_query(
        "那它的效率呢？",
        memory={
            "recent_messages": [
                {"role": "assistant", "content": "讨论了 GraphRAG"}
            ],
            "summary": "用户关注检索效率。",
            "global_profile": {"research_directions": ["RAG"]},
            "thread_profile": {"method_preferences": ["GraphRAG"]},
            "last_sources": [{"title": "Graph Retrieval Paper"}],
        },
        client=client,
    )

    assert rewritten == "GraphRAG retrieval efficiency experiment"
    prompt = captured["messages"][1]["content"]
    assert "那它的效率呢" in prompt
    assert "用户关注检索效率" in prompt
    assert "Graph Retrieval Paper" in prompt


def test_rewrite_query_falls_back_for_invalid_json() -> None:
    client, _ = make_client("not json")

    assert rewrite_query("原始问题", client=client) == "原始问题"


def test_rewrite_query_falls_back_for_empty_response() -> None:
    client, _ = make_client(json.dumps({"query": "   "}))

    assert rewrite_query("原始问题", client=client) == "原始问题"


def test_rewrite_query_falls_back_when_client_raises() -> None:
    def fail(**kwargs):
        raise RuntimeError("LLM unavailable")

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=fail))
    )

    assert rewrite_query("原始问题", client=client) == "原始问题"

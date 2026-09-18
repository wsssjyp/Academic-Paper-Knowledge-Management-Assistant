import pytest
from pydantic import BaseModel

from app.agent.tools.base import (
    BaseTool,
    ToolMetadata,
    ToolNotFoundError,
    ToolResult,
)
from app.agent.tools.registry import ToolRegistry, build_default_registry


def test_default_tool_registry_contains_v1_tools_and_schemas():
    registry = build_default_registry()

    assert registry.names() == [
        "paper_read",
        "qdrant_hybrid_search",
        "neo4j_subgraph_query",
        "neo4j_research_context",
        "list_papers",
        "create_graph_relation",
    ]
    qdrant_schema = registry.schemas()["qdrant_hybrid_search"]
    assert qdrant_schema["properties"]["query"]["type"] == "string"
    assert qdrant_schema["properties"]["k"]["default"] == 10
    assert qdrant_schema["required"] == ["query"]

    create_relation = registry.get("create_graph_relation").metadata
    assert create_relation.side_effect is True
    assert create_relation.requires_approval is True
    assert create_relation.recovery_strategy.value == "RECONCILE"


def test_registry_rejects_duplicate_and_unknown_tools():
    registry = ToolRegistry()

    class DummyTool(BaseTool):
        metadata = ToolMetadata(
            name="dummy",
            description="dummy tool",
            args_model=BaseModel,
            read_only=True,
            side_effect=False,
        )

        async def execute(self, args):
            return ToolResult(data={})

    registry.register(DummyTool())
    with pytest.raises(ValueError, match="already registered"):
        registry.register(DummyTool())
    with pytest.raises(ToolNotFoundError):
        registry.get("missing")

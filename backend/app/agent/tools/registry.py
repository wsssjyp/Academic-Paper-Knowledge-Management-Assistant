"""Registry for code-defined Agent tools."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from app.agent.tools.base import (
    BaseTool,
    ToolMetadata,
    ToolNotFoundError,
)
from app.agent.tools.create_graph_relation import CreateGraphRelationTool
from app.agent.tools.list_papers import ListPapersTool
from app.agent.tools.neo4j_tools import (
    Neo4jResearchContextTool,
    Neo4jSubgraphQueryTool,
)
from app.agent.tools.paper_read import PaperReadTool
from app.agent.tools.qdrant_search import QdrantHybridSearchTool


class ToolRegistry:
    """Lookup registry with generated metadata and JSON schemas."""

    def __init__(self, tools: Iterable[BaseTool] | None = None) -> None:
        self._tools: dict[str, BaseTool] = {}
        for tool in tools or ():
            self.register(tool)

    def register(self, tool: BaseTool, *, replace: bool = False) -> None:
        name = tool.metadata.name
        if name in self._tools and not replace:
            raise ValueError(f"tool already registered: {name}")
        self._tools[name] = tool

    def get(self, name: str) -> BaseTool:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise ToolNotFoundError(f"tool not found: {name}") from exc

    def list(self) -> list[BaseTool]:
        return list(self._tools.values())

    def names(self) -> list[str]:
        return list(self._tools)

    def metadata(self) -> list[ToolMetadata]:
        return [tool.metadata for tool in self._tools.values()]

    def schemas(self) -> dict[str, dict[str, Any]]:
        return {
            name: tool.metadata.parameters_schema
            for name, tool in self._tools.items()
        }


def build_default_registry() -> ToolRegistry:
    """Create the v1 registry without performing external calls."""
    return ToolRegistry(
        [
            PaperReadTool(),
            QdrantHybridSearchTool(),
            Neo4jSubgraphQueryTool(),
            Neo4jResearchContextTool(),
            ListPapersTool(),
            CreateGraphRelationTool(),
        ]
    )


tool_registry = build_default_registry()

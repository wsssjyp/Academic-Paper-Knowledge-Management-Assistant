"""Allowlisted MCP capability adapter."""

from __future__ import annotations

import json
import logging
from typing import Any

from pydantic import BaseModel, create_model

from app.config import settings
from app.agent.tools.capabilities import ToolContext, ToolRegistry, ToolSpec

logger = logging.getLogger(__name__)


class MCPArguments(BaseModel):
    arguments: dict[str, Any]


class MCPClientManager:
    """Load external read-only MCP tools with graceful degradation."""

    def __init__(
        self,
        *,
        servers_json: str = settings.mcp_servers,
        allowlist: str = settings.mcp_tool_allowlist,
    ) -> None:
        self.servers_json = servers_json
        self.allowlist = {
            item.strip()
            for item in allowlist.split(",")
            if item.strip()
        }

    async def load(self, registry: ToolRegistry) -> list[str]:
        if not self.servers_json.strip():
            return []
        try:
            connections = json.loads(self.servers_json)
            if not isinstance(connections, dict):
                raise ValueError("MCP_SERVERS must be a JSON object")
            from langchain_mcp_adapters.client import MultiServerMCPClient

            client = MultiServerMCPClient(connections)
            tools = await client.get_tools()
        except Exception:
            logger.exception("MCP initialization failed; continuing without MCP tools")
            return []

        loaded: list[str] = []
        for tool in tools:
            if self.allowlist and tool.name not in self.allowlist:
                continue
            args_schema = tool.args_schema or MCPArguments

            async def handler(
                args: BaseModel,
                context: ToolContext,
                *,
                external_tool=tool,
            ) -> dict[str, Any]:
                payload = args.model_dump()
                output = await external_tool.ainvoke(payload)
                return {
                    "output": output,
                    "evidence": [],
                    "source": "mcp",
                }

            registry.register(
                ToolSpec(
                    name=tool.name,
                    description=tool.description or f"MCP tool {tool.name}",
                    args_schema=args_schema if isinstance(args_schema, type) else MCPArguments,
                    handler=handler,
                    read_only=True,
                    timeout_seconds=settings.mcp_timeout_seconds,
                    tags=("mcp",),
                )
            )
            loaded.append(tool.name)
        return loaded


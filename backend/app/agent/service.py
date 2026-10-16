"""Process-wide Agent runtime wiring."""

from __future__ import annotations

import asyncio

from app.agent.mcp import MCPClientManager
from app.agent.memory import MemoryService
from app.agent.memory.middleware import (
    MemoryMiddleware,
)
from app.agent.memory.updates import MemoryUpdateMiddleware, notes_service
from app.agent.memory.backends import register_memory_tools
from app.agent.middleware import (
    ClarificationMiddleware,
    ThreadDataMiddleware,
    TodoMiddleware,
    UploadsMiddleware,
)
from app.agent.resources import agent_resources
from app.agent.runtime.core import AgentRuntime
from app.agent.runtime.run_manager import RunManager
from app.agent.subagents import SubagentExecutor, register_subagent_tool
from app.agent.tools import register_internal_tools
from app.agent.tools.capabilities import ToolRegistry
from app.agent.tools.workspace import register_workspace_tools
from app.agent.tools.workspace_request import register_workspace_request_tool
from app.agent.middleware.workspace import WorkspaceTaskMiddleware
from app.workspaces.service import workspace_service


class AgentService:
    def __init__(self) -> None:
        self.runtime: AgentRuntime | None = None
        self.run_manager: RunManager | None = None
        self.resources = agent_resources
        self._lock = asyncio.Lock()

    async def initialize(self) -> None:
        async with self._lock:
            await self._initialize()

    async def _initialize(self) -> None:
        if self.runtime is not None:
            return
        await self.resources.initialize()
        notes_service.bind_store(self.resources.store)
        registry = register_internal_tools(ToolRegistry())
        register_memory_tools(registry, notes_service)
        await MCPClientManager().load(registry)
        workspace_service.bind_store(self.resources.store, backend=self.resources.backend)
        register_workspace_tools(registry)
        register_workspace_request_tool(registry)
        memory_service = MemoryService(self.resources.store)
        self.runtime = AgentRuntime(
            graph_kind="main",
            tools=registry,
            checkpointer=self.resources.checkpointer,
            store=self.resources.store,
            middleware={
                "thread_data": ThreadDataMiddleware(),
                "workspace_task": WorkspaceTaskMiddleware(),
                "uploads": UploadsMiddleware(),
                "memory": MemoryMiddleware(memory_service),
                "memory_update": MemoryUpdateMiddleware(notes_service),
                "clarification": ClarificationMiddleware(),
                "todo": TodoMiddleware(),
            },
        )
        register_subagent_tool(registry, SubagentExecutor(self.runtime))
        self.run_manager = RunManager(self.runtime)

    async def close(self) -> None:
        workspace_service.bind_store(None)
        notes_service.bind_store(None)
        await self.resources.close()
        self.runtime = None
        self.run_manager = None


agent_service = AgentService()

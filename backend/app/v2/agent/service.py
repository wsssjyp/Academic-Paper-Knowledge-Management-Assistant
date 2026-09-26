"""Process-wide v2 Agent runtime wiring."""

from __future__ import annotations

from app.v2.agent.capabilities import ToolRegistry
from app.v2.agent.mcp import MCPClientManager
from app.v2.agent.memory import MemoryService
from app.v2.agent.middleware import (
    ClarificationMiddleware,
    MemoryMiddleware,
    ProfileSuggestionMiddleware,
    SummarizationMiddleware,
    ThreadDataMiddleware,
    TodoMiddleware,
    UploadsMiddleware,
)
from app.v2.agent.resources import agent_resources
from app.v2.agent.run_manager import RunManager
from app.v2.agent.runtime import AgentRuntime
from app.v2.agent.subagents import SubagentExecutor, register_subagent_tool
from app.v2.agent.tools import register_internal_tools


class AgentService:
    def __init__(self) -> None:
        self.runtime: AgentRuntime | None = None
        self.run_manager: RunManager | None = None
        self.resources = agent_resources

    async def initialize(self) -> None:
        if self.runtime is not None:
            return
        await self.resources.initialize()
        registry = register_internal_tools(ToolRegistry())
        memory_service = MemoryService(self.resources.store)
        self.runtime = AgentRuntime(
            tools=registry,
            checkpointer=self.resources.checkpointer,
            store=self.resources.store,
            middleware=[
                ThreadDataMiddleware(),
                UploadsMiddleware(),
                MemoryMiddleware(memory_service),
                ClarificationMiddleware(),
                TodoMiddleware(),
                SummarizationMiddleware(memory_service),
                ProfileSuggestionMiddleware(memory_service),
            ],
        )
        register_subagent_tool(registry, SubagentExecutor(self.runtime))
        await MCPClientManager().load(registry)
        self.run_manager = RunManager(self.runtime)

    async def close(self) -> None:
        await self.resources.close()
        self.runtime = None
        self.run_manager = None


agent_service = AgentService()

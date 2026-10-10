"""Process-wide Agent runtime wiring."""

from __future__ import annotations

from app.agent.mcp import MCPClientManager
from app.agent.memory import MemoryService
from app.agent.memory.middleware import (
    MemoryMiddleware,
    ProfileSuggestionMiddleware,
    SummarizationMiddleware,
)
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


class AgentService:
    def __init__(self) -> None:
        self.runtime: AgentRuntime | None = None
        self.run_manager: RunManager | None = None
        self.resources = agent_resources

    async def initialize(self) -> None:
        if self.runtime is not None:
            return
        registry = register_internal_tools(ToolRegistry())
        await MCPClientManager().load(registry)
        await self.resources.initialize()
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
        self.run_manager = RunManager(self.runtime)

    async def close(self) -> None:
        await self.resources.close()
        self.runtime = None
        self.run_manager = None


agent_service = AgentService()

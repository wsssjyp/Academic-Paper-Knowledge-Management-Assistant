from typing import Any
from pydantic import BaseModel, Field
from langgraph.types import interrupt
from app.agent.tools.capabilities import ToolContext, ToolRegistry, ToolSpec

class InformationRequestArgs(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    reason: str = Field(default="", max_length=1000)


async def _request_additional_info(
    args: InformationRequestArgs,
    context: ToolContext,
) -> dict[str, Any]:
    """Pause the graph until the caller supplies missing research context."""
    information = interrupt(
        {
            "type": "information_request",
            "question": args.question,
            "reason": args.reason,
            "run_id": context.run_id,
        }
    )
    return {"information": information}


def register_internal_tools(registry: ToolRegistry) -> ToolRegistry:
    registry.register(ToolSpec(name="request_additional_info", description="Ask for missing information and pause the run.", args_schema=InformationRequestArgs, handler=_request_additional_info))
    return registry

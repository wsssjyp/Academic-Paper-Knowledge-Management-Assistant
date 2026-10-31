from typing import Any
from pydantic import BaseModel, Field, model_validator
from langgraph.types import interrupt
from app.agent.tools.capabilities import ToolContext, ToolRegistry, ToolSpec

class InformationQuestion(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    suggestion: str = Field(default="", max_length=500)


class InformationRequestArgs(BaseModel):
    question: str = Field(default="", max_length=2000)
    reason: str = Field(default="", max_length=1000)
    questions: list[InformationQuestion] = Field(default_factory=list, max_length=6)

    @model_validator(mode="after")
    def require_question(self):
        if not self.question.strip() and not self.questions:
            raise ValueError("At least one question is required")
        return self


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
            "questions": [item.model_dump() for item in args.questions],
            "run_id": context.run_id,
        }
    )
    return {"information": information}


def register_internal_tools(registry: ToolRegistry) -> ToolRegistry:
    registry.register(ToolSpec(name="request_additional_info", description="Ask for missing information and pause. Use questions: one short question and a concrete suggestion per item (up to 6). Suggestions are optional user choices, never authorization. Do not combine multiple questions into a paragraph.", args_schema=InformationRequestArgs, handler=_request_additional_info))
    return registry

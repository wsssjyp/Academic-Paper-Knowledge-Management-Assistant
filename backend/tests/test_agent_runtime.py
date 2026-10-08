from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel

from app.agent.tools.capabilities import ToolContext, ToolRegistry, ToolSpec
from app.agent.runtime.core import AgentRuntime


class LookupArgs(BaseModel):
    query: str


class ScriptedModel:
    def __init__(self, responses: list[AIMessage]) -> None:
        self.responses = responses

    def bind_tools(self, tools: list[Any]) -> "ScriptedModel":
        return self

    async def ainvoke(self, messages: list[Any]) -> AIMessage:
        if not self.responses:
            raise AssertionError("scripted model has no response left")
        return self.responses.pop(0)


def build_runtime(
    responses: list[AIMessage],
    *,
    requires_approval: bool = False,
) -> AgentRuntime:
    registry = ToolRegistry()

    async def lookup(args: LookupArgs, context: ToolContext) -> dict:
        return {
            "answer": args.query,
            "evidence": [
                {
                    "id": "ev-1",
                    "type": "paper",
                    "paper_id": "paper-1",
                    "snippet": "evidence text",
                }
            ],
        }

    registry.register(
        ToolSpec(
            name="lookup",
            description="Look up evidence",
            args_schema=LookupArgs,
            handler=lookup,
            requires_approval=requires_approval,
            idempotent=True,
        )
    )
    return AgentRuntime(
        model=ScriptedModel(responses),
        tools=registry,
        checkpointer=InMemorySaver(),
    )


@pytest.mark.asyncio
async def test_runtime_executes_tool_and_validates_citation() -> None:
    final = AIMessage(
        content=(
            '{"summary":"found it","claims":[{"text":"supported","evidence_id":"ev-1"}],'
            '"citations":[{"evidence_id":"ev-1"},{"evidence_id":"missing"}]}'
        )
    )
    runtime = build_runtime(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "lookup",
                        "args": {"query": "retrieval"},
                        "id": "call-1",
                        "type": "tool_call",
                    }
                ],
            ),
            final,
        ]
    )

    result = await runtime.invoke(
        run_id="run-1",
        thread_id="thread-1",
        user_id="default_user",
        goal="find evidence",
    )

    assert result["final_answer"]["summary"] == "found it"
    assert result["final_answer"]["citations"] == [{"evidence_id": "ev-1"}]
    assert result["validation"]["valid"] is False
    assert len(result["receipts"]) == 1
    assert result["receipts"][0]["status"] == "ok"


@pytest.mark.asyncio
async def test_runtime_interrupts_for_write_tool_and_resumes() -> None:
    final = AIMessage(content='{"summary":"approved","claims":[],"citations":[]}')
    runtime = build_runtime(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "lookup",
                        "args": {"query": "write"},
                        "id": "call-2",
                        "type": "tool_call",
                    }
                ],
            ),
            final,
        ],
        requires_approval=True,
    )

    paused = await runtime.invoke(
        run_id="run-2",
        thread_id="thread-2",
        user_id="default_user",
        goal="write evidence",
    )
    assert "__interrupt__" in paused

    resumed = await runtime.resume(
        run_id="run-2",
        resume={"approved": True, "reason": "reviewed"},
    )
    assert resumed["final_answer"]["summary"] == "approved"
    assert resumed["receipts"][0]["status"] == "ok"


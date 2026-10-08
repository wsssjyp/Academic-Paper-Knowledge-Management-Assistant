from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import interrupt
from pydantic import BaseModel

from app.agent.tools.capabilities import ToolContext, ToolRegistry, ToolSpec
from app.agent.runtime.run_manager import RunManager
from app.agent.runtime.core import AgentRuntime
from app.auth import hash_password, verify_password
from app.schemas import RunCreate


class EmptyArgs(BaseModel):
    pass


class ScriptedModel:
    def __init__(self, responses: list[AIMessage]) -> None:
        self.responses = responses

    def bind_tools(self, tools: list[Any]) -> "ScriptedModel":
        return self

    async def ainvoke(self, messages: list[Any]) -> AIMessage:
        return self.responses.pop(0)


def _final(summary: str = "done") -> AIMessage:
    return AIMessage(
        content=f'{{"summary":"{summary}","claims":[],"citations":[]}}'
    )


def test_run_create_keeps_legacy_sync_flag() -> None:
    assert RunCreate(goal="x", kind="async").effective_kind() == "async"
    assert RunCreate(goal="x", sync=True).effective_kind() == "sync"
    assert RunCreate(goal="x", sync=False).effective_kind() == "async"


def test_auth_password_roundtrip() -> None:
    encoded = hash_password("correct horse battery staple")
    assert encoded != "correct horse battery staple"
    assert verify_password("correct horse battery staple", encoded)
    assert not verify_password("wrong password", encoded)


def test_dynamic_tool_resolution() -> None:
    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="always",
            description="always",
            args_schema=EmptyArgs,
            handler=lambda args, context: None,  # type: ignore[arg-type,return-value]
        )
    )
    registry.register(
        ToolSpec(
            name="complex_write",
            description="write",
            args_schema=EmptyArgs,
            handler=lambda args, context: None,  # type: ignore[arg-type,return-value]
            visibility="mode",
            modes=("complex",),
        )
    )
    registry.register(
        ToolSpec(
            name="external_search",
            description="search",
            args_schema=EmptyArgs,
            handler=lambda args, context: None,  # type: ignore[arg-type,return-value]
            visibility="intent",
            intents=("search",),
        )
    )

    normal = registry.resolve_for_run(mode="normal", intent="analyse")
    complex_search = registry.resolve_for_run(mode="complex", intent="search")

    assert normal == {"always"}
    assert complex_search == {"always", "complex_write", "external_search"}


def test_phase17_interrupt_status() -> None:
    assert (
        RunManager._interrupt_status({"type": "information_request"})
        == "waiting_for_input"
    )
    assert (
        RunManager._interrupt_status({"type": "approval"})
        == "waiting_for_approval"
    )


@pytest.mark.asyncio
async def test_runtime_collects_multiple_approval_actions() -> None:
    registry = ToolRegistry()

    async def write_tool(args: EmptyArgs, context: ToolContext) -> dict:
        return {"ok": True}

    for name in ("write_a", "write_b"):
        registry.register(
            ToolSpec(
                name=name,
                description=name,
                args_schema=EmptyArgs,
                handler=write_tool,
                requires_approval=True,
            )
        )
    runtime = AgentRuntime(
        model=ScriptedModel(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "write_a",
                            "args": {},
                            "id": "call-a",
                            "type": "tool_call",
                        },
                        {
                            "name": "write_b",
                            "args": {},
                            "id": "call-b",
                            "type": "tool_call",
                        },
                    ],
                ),
                _final("approved"),
            ]
        ),
        tools=registry,
        checkpointer=InMemorySaver(),
    )

    paused = await runtime.invoke(
        run_id="run-approval",
        thread_id="thread-approval",
        user_id="user-1",
        goal="create two relations",
        mode="complex",
    )
    interrupt_value = paused["__interrupt__"][0].value
    assert len(interrupt_value["tool_calls"]) == 2

    resumed = await runtime.resume(
        run_id="run-approval",
        resume={
            "type": "approval",
            "decisions": [
                {"tool_call_id": "call-a", "action": "approve"},
                {"tool_call_id": "call-b", "action": "reject"},
            ],
        },
    )

    assert resumed["final_answer"]["summary"] == "approved"
    assert [item["status"] for item in resumed["receipts"]] == ["ok", "rejected"]


@pytest.mark.asyncio
async def test_runtime_information_request_resumes() -> None:
    registry = ToolRegistry()

    async def ask(args: EmptyArgs, context: ToolContext) -> dict:
        value = interrupt(
            {
                "type": "information_request",
                "question": "Which baseline?",
            }
        )
        return {"information": value}

    registry.register(
        ToolSpec(
            name="ask",
            description="ask",
            args_schema=EmptyArgs,
            handler=ask,
        )
    )
    runtime = AgentRuntime(
        model=ScriptedModel(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "ask",
                            "args": {},
                            "id": "call-ask",
                            "type": "tool_call",
                        }
                    ],
                ),
                _final("continued"),
            ]
        ),
        tools=registry,
        checkpointer=InMemorySaver(),
    )

    paused = await runtime.invoke(
        run_id="run-input",
        thread_id="thread-input",
        user_id="user-1",
        goal="compare methods",
    )
    assert paused["__interrupt__"][0].value["type"] == "information_request"

    resumed = await runtime.resume(
        run_id="run-input",
        resume={
            "type": "information_request",
            "information": "Use the 2024 baseline.",
        },
    )
    assert resumed["final_answer"]["summary"] == "continued"

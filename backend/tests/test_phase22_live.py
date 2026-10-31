"""Opt-in real configured model streaming; no claim of full stack acceptance."""
import asyncio
import os

import pytest
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver

from app.config import settings
from app.agent.events import InMemoryEventSink
from app.agent.runtime.core import AgentRuntime
from app.agent.tools.capabilities import ToolRegistry
from app.agent.memory.serialization import serialize_messages


@pytest.mark.asyncio
@pytest.mark.skipif(os.environ.get("TEST_PHASE22_MODEL") != "1", reason="Real configured model acceptance disabled")
async def test_configured_model_streams_validated_research_summary():
    assert settings.resolved_chat_api_key, "A real chat model must be configured"
    model = ChatOpenAI(model=settings.chat_model, api_key=settings.resolved_chat_api_key,
        base_url=settings.chat_base_url, timeout=20, max_retries=0, temperature=0)
    events = InMemoryEventSink()
    runtime = AgentRuntime(model=model, tools=ToolRegistry(), events=events, checkpointer=InMemorySaver())
    result = await asyncio.wait_for(runtime.invoke(run_id="phase22-model", thread_id="phase22-model",
        user_id="acceptance", goal="这是连接验收，请仅用一句中文确认连接成功。不检索、不引用论文、不提出实验。"
        "最终输出JSON，包含summary字符串，以及空的claims、citations、experiments数组。",
        research_options={"allow_external_search": False, "retrieval_top_k": 5,
            "selected_paper_ids": [], "selected_material_ids": []}), timeout=40)
    assert result["validation"]["valid"]
    summary = result["final_answer"]["summary"]
    assert summary
    assert "".join(payload["text"] for kind, payload in events.events if kind == "answer.delta") == summary
    projected = serialize_messages(result["messages"], thread_id="phase22-model")
    assert projected[-1]["answer"]["summary"] == summary

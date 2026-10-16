"""Correlated business progress without invented resource metadata."""
import asyncio
import pytest
from pydantic import BaseModel
from app.agent.events import InMemoryEventSink
from app.agent.governance import Governance
from app.agent.progress import tool_progress
from app.agent.tools.capabilities import ToolContext, ToolSpec


class Args(BaseModel):
    query: str


def test_progress_preserves_real_titles_and_bounds_resources():
    result = tool_progress("paper_search", {}, {"results": [{"paper_id": "p1", "title": "Real title"}, {"paper_id": "p2"}]})
    assert result["result_count"] == 2
    assert result["resources"][0]["title"] == "Real title"
    assert result["resources"][1]["title"] is None
    assert result["action"] == "search"


@pytest.mark.asyncio
async def test_tool_events_and_cache_use_each_call_identity():
    async def handler(args, context):
        return {"results": [{"paper_id": "p", "title": "Title"}]}
    sink = InMemoryEventSink()
    governance = Governance(events=sink)
    spec = ToolSpec(name="paper_search", description="search", args_schema=Args, handler=handler, idempotent=True)
    await governance.execute(spec, {"query": "x"}, ToolContext(tool_call_id="first"))
    await governance.execute(spec, {"query": "x"}, ToolContext(tool_call_id="second"))
    assert [item[1]["tool_call_id"] for item in sink.events] == ["first", "first", "second"]
    assert sink.events[-1][0] == "tool.cache_hit"
    assert sink.events[-1][1]["resources"][0]["title"] == "Title"


@pytest.mark.asyncio
async def test_cancel_emits_terminal_tool_event():
    async def handler(args, context):
        raise asyncio.CancelledError()
    sink = InMemoryEventSink()
    spec = ToolSpec(name="paper_search", description="search", args_schema=Args, handler=handler)
    with pytest.raises(asyncio.CancelledError):
        await Governance(events=sink).execute(spec, {"query": "x"}, ToolContext(tool_call_id="cancel"))
    assert sink.events[-1][0] == "tool.cancelled"
    assert sink.events[-1][1]["tool_call_id"] == "cancel"

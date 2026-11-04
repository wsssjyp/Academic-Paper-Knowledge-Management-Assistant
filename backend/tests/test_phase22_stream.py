"""Research answer streaming and persistent SSE cursor regressions."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize("chunk_size", [1, 2, 7, 1000])
def test_summary_decoder_handles_escaped_unicode_and_ignores_other_fields(chunk_size):
    from app.agent.runtime.streaming import SummaryDecoder

    expected = '研究“证据”\n路径 C:\\papers\\x\t😀'
    payload = json.dumps({"thinking": "PRIVATE", "summary": expected,
                          "claims": [{"text": "NOT SUMMARY"}]}, ensure_ascii=True)
    decoder = SummaryDecoder()
    actual = "".join(decoder.feed(payload[i:i + chunk_size])
                     for i in range(0, len(payload), chunk_size))
    assert actual == expected
    assert decoder.feed("") == ""


def test_summary_decoder_does_not_mistake_nested_or_quoted_keys_for_answer():
    from app.agent.runtime.streaming import SummaryDecoder

    payload = json.dumps({"metadata": {"summary": "PRIVATE"},
                          "thinking": 'the key "summary": is not output',
                          "summary": "visible"})
    decoder = SummaryDecoder()
    assert "".join(decoder.feed(char) for char in payload) == "visible"


@pytest.mark.asyncio
@pytest.mark.parametrize("after_seq,last_event_id", [(0, None), (5, "127"), (130, "5")])
async def test_terminal_sse_drains_all_pages_and_respects_resume_cursor(
    monkeypatch, after_seq, last_event_id,
):
    from app.api import runs

    now = datetime.now(timezone.utc)
    current = SimpleNamespace(
        id="run-stream", thread_id="thread", user_id="user", status="completed",
        mode="normal", kind="async", delivery_status="delivered", queue_sequence=1,
        user_message_id="question", checkpoint_id="checkpoint", artifact_id=None,
        parent_run_id=None, input_json={}, output_json={}, state_json={}, error=None,
        created_at=now, updated_at=now, done_at=now, delivered_at=now,
    )
    events = [SimpleNamespace(id=i, run_id=current.id, seq=i, type="answer.delta",
              event_key=f"delta-{i}", parent_id=None, status=None,
              payload={"text": str(i)}, created_at=now) for i in range(1, 238)]
    calls = []

    @asynccontextmanager
    async def session_scope():
        yield object()

    async def get_run(*args, **kwargs):
        return current

    async def list_after(session, run_id, *, after_seq, limit):
        calls.append(after_seq)
        return [event for event in events if event.seq > after_seq][:limit]

    async def connected():
        return False

    monkeypatch.setattr(runs, "session_scope", session_scope)
    monkeypatch.setattr(runs.conversation_repository, "get_run_for_user", get_run)
    monkeypatch.setattr(runs.conversation_repository, "get_run", get_run)
    monkeypatch.setattr(runs.event_repository, "list_after", list_after)
    response = await runs.stream_events(
        request=SimpleNamespace(is_disconnected=connected), run_id=current.id,
        after_seq=after_seq, last_event_id=last_event_id,
        current_user=SimpleNamespace(id="user"),
    )
    chunks = [chunk async for chunk in response.body_iterator]
    joined = "".join(chunk.decode() if isinstance(chunk, bytes) else chunk for chunk in chunks)
    actual = [int(line.removeprefix("id: ")) for line in joined.splitlines()
              if line.startswith("id: ")]
    cursor = max(after_seq, int(last_event_id or 0))
    assert actual == list(range(cursor + 1, 238))
    assert joined.count("event: run.terminal") == 1
    assert joined.rfind("event: run.terminal") > joined.rfind("id: 237\n")
    assert calls == sorted(set(calls))


@pytest.mark.asyncio
async def test_idle_sse_backs_off_and_resumes_fast_polling_on_an_event(monkeypatch):
    from app.api import runs

    now = datetime.now(timezone.utc)
    current = SimpleNamespace(status="running")
    delta = SimpleNamespace(id=1, run_id="run", seq=1, type="answer.delta", event_key="delta",
                            parent_id=None, status=None, payload={"text": "answer"}, created_at=now)
    reads = iter([[], [], [], [], [], [delta]])
    waits = []

    @asynccontextmanager
    async def scope():
        yield object()

    async def get_run(*args, **kwargs):
        return current

    async def events(*args, **kwargs):
        return next(reads)

    async def sleep(delay):
        waits.append(delay)

    async def disconnected():
        return len(waits) == 6

    monkeypatch.setattr(runs, "session_scope", scope)
    monkeypatch.setattr(runs, "asyncio", SimpleNamespace(sleep=sleep))
    monkeypatch.setattr(runs, "random", SimpleNamespace(uniform=lambda _low, high: high))
    monkeypatch.setattr(runs.conversation_repository, "get_run_for_user", get_run)
    monkeypatch.setattr(runs.conversation_repository, "get_run", get_run)
    monkeypatch.setattr(runs.event_repository, "list_after", events)
    response = await runs.stream_events(SimpleNamespace(is_disconnected=disconnected), "run",
                                        last_event_id=None, current_user=SimpleNamespace(id="user"))
    chunks = [chunk async for chunk in response.body_iterator]
    assert waits == [0.5, 1.0, 2.0, 4.0, 4.0, 0.5]
    assert len(chunks) == 1 and "id: 1\nevent: answer.delta" in chunks[0]

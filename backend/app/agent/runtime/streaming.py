"""Incremental extraction of the public summary from a structured answer.

No model reasoning, tool arguments, or incomplete JSON escapes are published.
"""
from __future__ import annotations

import json
import time
from uuid import uuid4

from langchain_core.messages import AIMessage, AIMessageChunk


class SummaryDecoder:
    """Decode only a top-level JSON string named ``summary`` as it arrives."""

    def __init__(self) -> None:
        self.buffer = ""
        self.emitted = ""

    def feed(self, text: str) -> str:
        self.buffer += text
        value = self.buffer.lstrip()
        if value.startswith("```"):
            _, separator, value = value.partition("\n")
            if not separator:
                return ""
        value = value.lstrip()
        if not value.startswith("{"):
            return ""
        decoder = json.JSONDecoder()
        position = 1
        while position < len(value):
            while position < len(value) and value[position] in " \r\n\t,":
                position += 1
            try:
                key, end = decoder.raw_decode(value, position)
            except ValueError:
                return ""
            position = end
            while position < len(value) and value[position].isspace():
                position += 1
            if position >= len(value) or value[position] != ":":
                return ""
            position += 1
            while position < len(value) and value[position].isspace():
                position += 1
            if key == "summary":
                if position >= len(value) or value[position] != '"':
                    return ""
                raw = value[position + 1:]
                end = 0
                while end < len(raw):
                    if raw[end] == '"':
                        break
                    if raw[end] == "\\":
                        if end + 1 >= len(raw):
                            break
                        size = 6 if raw[end + 1] == "u" else 2
                        if end + size > len(raw):
                            break
                        end += size
                    else:
                        end += 1
                try:
                    decoded = json.loads('"' + raw[:end] + '"')
                except ValueError:
                    return ""
                # An incomplete UTF-16 surrogate pair must wait for its mate.
                if decoded and 0xD800 <= ord(decoded[-1]) <= 0xDBFF:
                    decoded = decoded[:-1]
                if not decoded.startswith(self.emitted):
                    return ""
                delta = decoded[len(self.emitted):]
                self.emitted = decoded
                return delta
            try:
                _, position = decoder.raw_decode(value, position)
            except ValueError:
                return ""
        return ""


async def stream_response(model, messages, events, *, message_id: str, run_id: str) -> AIMessage:
    """Persist batched summary deltas; the checkpoint remains authoritative."""
    generation = str(uuid4())
    identity = {"message_id": message_id, "generation_id": generation, "run_id": run_id}
    await events.emit("answer.started", {**identity, "offset": 0, "event_key": f"{generation}:started"})
    decoder, pending, offset = SummaryDecoder(), "", 0
    last_flush = time.monotonic()
    combined = None

    async def flush():
        nonlocal pending, offset, last_flush
        if pending:
            await events.emit("answer.delta", {**identity, "offset": offset, "text": pending,
                "event_key": f"{generation}:{offset}"})
            offset += len(pending)
            pending = ""
            last_flush = time.monotonic()

    try:
        if callable(getattr(model, "astream", None)):
            async for chunk in model.astream(messages):
                if isinstance(chunk, AIMessageChunk):
                    combined = chunk if combined is None else combined + chunk
                elif isinstance(chunk, AIMessage):
                    combined = chunk
                else:
                    raise ValueError("Unsupported model stream chunk")
                content = chunk.content
                text = content if isinstance(content, str) else "".join(
                    item.get("text", "") for item in content
                    if isinstance(item, dict) and item.get("type") in {"text", "text_delta"})
                pending += decoder.feed(text)
                if len(pending) >= 256 or time.monotonic() - last_flush >= 0.1:
                    await flush()
            if combined is None:
                raise ValueError("Model stream returned no answer")
            if isinstance(combined, AIMessageChunk):
                from langchain_core.messages import message_chunk_to_message
                combined = message_chunk_to_message(combined)
        else:
            # Explicit scripted models used by offline tests have no stream API.
            combined = await model.ainvoke(messages)
            if isinstance(combined.content, str):
                pending += decoder.feed(combined.content)
        await flush()
        if combined.invalid_tool_calls:
            from app.reliability.errors import ReliabilityError
            identifiers = [call.get("id") for call in [*combined.tool_calls, *combined.invalid_tool_calls]]
            if any(not item for item in identifiers) or len(set(identifiers)) != len(identifiers):
                raise ReliabilityError("invalid_tool_call")
            invalid_ids = [call["id"] for call in combined.invalid_tool_calls]
            combined.tool_calls.extend({"name": call.get("name") or "", "id": call["id"],
                "args": {}, "type": "tool_call"} for call in combined.invalid_tool_calls)
            combined.invalid_tool_calls = []
            combined.additional_kwargs = {**combined.additional_kwargs, "invalid_tool_call_ids": invalid_ids}
        if combined.tool_calls:
            await events.emit("answer.aborted", {**identity, "offset": offset, "reason": "tool_call",
                "event_key": f"{generation}:tool-call"})
        combined.additional_kwargs = {**combined.additional_kwargs, "_answer_generation_id": generation,
            "_answer_offset": offset}
        return combined
    except BaseException:
        await events.emit("answer.aborted", {**identity, "offset": offset, "reason": "incomplete",
            "event_key": f"{generation}:aborted"})
        raise

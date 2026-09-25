from __future__ import annotations

import pytest
from pydantic import BaseModel

from app.v2.agent.capabilities import ToolContext, ToolSpec
from app.v2.agent.governance import Governance


class EchoArgs(BaseModel):
    value: str


@pytest.mark.asyncio
async def test_governance_returns_receipt_and_caches_idempotent_result() -> None:
    calls = 0

    async def handler(args: EchoArgs, context: ToolContext) -> dict:
        nonlocal calls
        calls += 1
        return {"value": args.value, "evidence": []}

    spec = ToolSpec(
        name="echo",
        description="echo",
        args_schema=EchoArgs,
        handler=handler,
        idempotent=True,
    )
    governance = Governance()

    first = await governance.execute(spec, {"value": "a"}, ToolContext())
    second = await governance.execute(spec, {"value": "a"}, ToolContext())

    assert first.status == "ok"
    assert second.id == first.id
    assert calls == 1


@pytest.mark.asyncio
async def test_governance_rejects_unapproved_write() -> None:
    async def handler(args: EchoArgs, context: ToolContext) -> dict:
        return {"value": args.value}

    spec = ToolSpec(
        name="write",
        description="write",
        args_schema=EchoArgs,
        handler=handler,
        read_only=False,
        requires_approval=True,
    )

    with pytest.raises(PermissionError):
        await Governance().execute(spec, {"value": "a"}, ToolContext())


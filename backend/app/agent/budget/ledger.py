"""Root row locks serialize reservations across specialist workers."""
from datetime import datetime, timezone
import hashlib
import asyncio
import time
from contextlib import asynccontextmanager
from sqlalchemy import select
from app.db import session_scope
from app.models.orm import Run, RunBudgetCall
from app.reliability.errors import BudgetExceeded, ReliabilityError

class Ledger:
    def __init__(self, root_id, policy):
        self.root_id, self.policy = root_id, policy

    @staticmethod
    def elapsed_ms(rows, now=None):
        now = now or datetime.now(timezone.utc)
        intervals = sorted((datetime.fromisoformat(r.payload["started_at"]).timestamp(),
            datetime.fromisoformat(r.payload.get("finished_at", now.isoformat())).timestamp()) for r in rows)
        elapsed, end = 0., 0.
        for start, finish in intervals:
            elapsed += max(0., finish-max(start,end))
            end = max(end,finish)
        return elapsed*1000

    async def remaining_time(self):
        async with session_scope() as db:
            root = await db.get(Run, self.root_id)
            if root is None:
                raise ValueError("Budget root does not exist")
            limit = root.input_json["execution_policy"]["limits"]["max_time_ms"]
            rows = list(await db.scalars(select(RunBudgetCall).where(RunBudgetCall.root_run_id == self.root_id)))
            return limit, max(0., limit-self.elapsed_ms(rows))

    async def mark_unknown(self, key):
        async with session_scope() as db:
            await db.scalar(select(Run).where(Run.id == self.root_id).with_for_update())
            row = await db.get(RunBudgetCall, key)
            if row is not None and row.payload.get("status") == "reserved":
                row.payload = {**row.payload, "status": "unknown", "usage_known": False,
                    "finished_at": datetime.now(timezone.utc).isoformat()}

    @asynccontextmanager
    async def execution_timeout(self, key, local_seconds, *, may_mutate=False):
        limit, remaining = await self.remaining_time()
        if remaining <= 0:
            await self.mark_unknown(key)
            raise BudgetExceeded("time_ms", limit=limit, used=limit)
        root_bound = remaining/1000 <= local_seconds
        deadline = asyncio.timeout(max(0., min(local_seconds, remaining/1000)))
        try:
            async with deadline:
                yield
        except (TimeoutError, asyncio.CancelledError) as exc:
            await self.mark_unknown(key)
            if isinstance(exc, TimeoutError) and deadline.expired() and root_bound:
                if may_mutate:
                    raise ReliabilityError("unknown_result") from exc
                raise BudgetExceeded("time_ms", limit=limit, used=limit) from exc
            raise

    async def reserve(self, identity, *, estimated_tokens=0, kind="model", category="answer", keep_model_calls=0):
        async with session_scope() as db:
            root = await db.scalar(select(Run).where(Run.id == self.root_id).with_for_update())
            if root is None:
                raise ValueError("Budget root does not exist")
            key = hashlib.sha256((self.root_id + ":" + identity).encode()).hexdigest()
            existing = await db.get(RunBudgetCall, key)
            if existing:
                if kind == "tool" and existing.payload.get("status") == "settled":
                    return key
                raise ReliabilityError("unknown_result")
            rows = list(await db.scalars(select(RunBudgetCall).where(RunBudgetCall.root_run_id == self.root_id)))
            total = sum(r.payload.get("tokens", r.payload.get("reserved_tokens", 0)) for r in rows)
            count = sum(r.payload.get("kind") == kind for r in rows)
            limits = (root.input_json or {}).get("execution_policy", {}).get("limits", self.policy["limits"])
            elapsed = self.elapsed_ms(rows)
            if elapsed >= limits["max_time_ms"]:
                raise BudgetExceeded("time_ms", limit=limits["max_time_ms"], used=elapsed)
            pricing = self.policy["models"].get(category, self.policy["models"]["answer"]).get("pricing")
            reserved_cost = (estimated_tokens * max(pricing["input_per_million"],pricing["output_per_million"])/1_000_000) if pricing else None
            if kind == "tool":
                reserved_cost = 0.0
            cost = sum(r.payload.get("cost") if r.payload.get("cost") is not None else (r.payload.get("reserved_cost") or 0) for r in rows)
            if limits.get("max_cost") is not None:
                if reserved_cost is None:
                    raise ValueError("Verified pricing is required for a cost limit")
                if cost + reserved_cost > limits["max_cost"]:
                    raise BudgetExceeded("cost", limit=limits["max_cost"], used=cost+reserved_cost)
            dimension = "iterations" if kind == "model" else "tool_calls"
            if keep_model_calls and limits.get("max_iterations") is not None:
                used = sum(r.payload["kind"] == "model" for r in rows) + (kind == "model") + keep_model_calls
                if used > limits["max_iterations"]:
                    raise BudgetExceeded("iterations", limit=limits["max_iterations"], used=used)
            for dim, used in ((dimension, count+1), ("tokens", total+estimated_tokens)):
                limit = limits.get("max_"+dim)
                if limit is not None and used > limit:
                    raise BudgetExceeded(dim, limit=limit, used=used)
            db.add(RunBudgetCall(id=key, root_run_id=self.root_id, payload={"status": "reserved", "kind": kind,
                "reserved_cost": reserved_cost, "pricing": pricing, "reserved_tokens": estimated_tokens, "started_at": datetime.now(timezone.utc).isoformat()}))
            return key

    async def settle(self, key, usage=None):
        async with session_scope() as db:
            await db.scalar(select(Run).where(Run.id == self.root_id).with_for_update())
            row = await db.get(RunBudgetCall, key)
            if row is None:
                raise ValueError("Missing budget reservation")
            value = {"status": "settled", "usage": usage, "tokens": int(usage["total_tokens"]) if usage and usage.get("total_tokens") is not None else row.payload["reserved_tokens"], "usage_known": bool(usage and usage.get("total_tokens") is not None)}
            if row.payload.get("status") == "settled":
                if row.payload.get("usage") != usage:
                    raise ValueError("Conflicting usage settlement")
                return
            pricing = row.payload.get("pricing")
            cost = ((usage["input_tokens"]*pricing["input_per_million"]+usage["output_tokens"]*pricing["output_per_million"])/1_000_000
                if pricing and usage and usage.get("input_tokens") is not None and usage.get("output_tokens") is not None else None)
            if row.payload.get("kind") == "tool":
                cost = 0.0
            row.payload = {**row.payload, **value, "cost": cost, "finished_at": datetime.now(timezone.utc).isoformat()}
            await db.flush()
            rows = list(await db.scalars(select(RunBudgetCall).where(RunBudgetCall.root_run_id == self.root_id)))
            root = await db.get(Run, self.root_id)
            summary = {"tokens": sum(r.payload.get("tokens", r.payload.get("reserved_tokens",0)) for r in rows),
                "iterations": sum(r.payload["kind"] == "model" for r in rows),
                "tool_calls": sum(r.payload["kind"] == "tool" for r in rows), "limits": (root.input_json or {}).get("execution_policy", {}).get("limits", self.policy["limits"]),
                "cost": sum(r.payload["cost"] for r in rows) if all(r.payload.get("cost") is not None for r in rows) else None,
                "unknown_usage_calls": sum(r.payload["kind"] == "model" and not r.payload.get("usage_known", False) for r in rows)}
            root.state_json = {**(root.state_json or {}), "root_budget_state": summary}

"""PostgreSQL queue with parent-row admission locks and fenced execution leases.

The injected repository interface also permits isolated offline tests. Production
always constructs SQLSubtaskRepository; no exception selects an in-memory store.
"""
from __future__ import annotations

import asyncio
import logging
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from uuid import NAMESPACE_URL, uuid4, uuid5
from sqlalchemy import select
from app.db import session_scope
from app.models.orm import Run
from app.models.subtask import AgentSubtask
from app.models.workspace import WorkspaceTaskAuthorization
from app.agent.state.definitions import (SUBTASK_MAX_PARALLEL, SUBTASK_GROUP_BUDGET_SECONDS,
    SUBTASK_MAX_REVISIONS, SUBTASK_MAX_RECOVERIES, SUBTASK_TERMINAL, require_subtask_transition,
    subtask_parent_action, subtask_recovery_metadata)
from app.agent.subagents.roles import SubtaskControlError
from app.services.crosspaper_evidence import RECOVERED_RUN_STRATEGIES

logger = logging.getLogger(__name__)


def now():
    return datetime.now(timezone.utc)


def snapshot(row):
    return {column.name: getattr(row, column.name) for column in AgentSubtask.__table__.columns}


class SQLSubtaskRepository:
    @staticmethod
    async def authorized(session, row):
        if not row.payload.get("authorization", {}).get("task_authorized"):
            return True
        auth = await session.get(WorkspaceTaskAuthorization, row.parent_run_id)
        return bool(auth and auth.user_id == row.user_id and auth.project_id == row.project_id
                    and auth.status == "approved" and auth.expires_at > now())

    async def create(self, record):
        async with session_scope() as session:
            parent = await session.scalar(select(Run).where(Run.id == record["parent_run_id"]).with_for_update())
            if parent is None or parent.user_id != record["user_id"] or parent.status != "running":
                raise ValueError("Parent Run is not active or owned")
            existing = await session.scalar(select(AgentSubtask).where(
                AgentSubtask.parent_run_id == parent.id, AgentSubtask.tool_call_id == record["tool_call_id"]))
            if existing:
                # Recovery accounting is derived under this lock, not a caller
                # argument. Exact request replay must survive its enrichment.
                derived = {"lineage_id", "recovery_count"}
                if ({key: value for key, value in existing.payload.items() if key not in derived}
                        != {key: value for key, value in record["payload"].items() if key not in derived}):
                    raise ValueError("Subtask dispatch identity was reused with different arguments")
                return snapshot(existing)
            siblings = (await session.scalars(select(AgentSubtask).where(
                AgentSubtask.parent_run_id == parent.id))).all()
            try:
                metadata = subtask_recovery_metadata(record, [snapshot(item) for item in siblings])
            except ValueError as exc:
                raise SubtaskControlError(str(exc), field="replaces_subtask_id") from exc
            record = {**record, "payload": {**record["payload"], **metadata}}
            # All children share the same ten-minute budget, including queued time.
            first = await session.scalar(select(AgentSubtask).where(AgentSubtask.parent_run_id == parent.id)
                .order_by(AgentSubtask.created_at).limit(1))
            row = AgentSubtask(**record, deadline=first.deadline if first else now() + timedelta(seconds=SUBTASK_GROUP_BUDGET_SECONDS))
            if row.deadline <= now() or not await self.authorized(session, row):
                raise SubtaskControlError("Subtask deadline or authorization expired")
            session.add(row)
            await session.flush()
            return snapshot(row)

    async def list(self, parent_id):
        async with session_scope() as session:
            return [snapshot(row) for row in (await session.scalars(select(AgentSubtask)
                .where(AgentSubtask.parent_run_id == parent_id).order_by(AgentSubtask.created_at))).all()]

    async def review(self, parent_id, task_id, decision, reason, tool_call_id, *, unresolved_need_ids=()):
        """Review a terminal child and atomically enqueue a bounded revision.

        The parent lock serializes reviews with dispatch, claim and completion.
        Reviewed payloads stay immutable so original dispatch retries still match.
        """
        if decision not in {"accepted", "revision_requested", "blocked"}:
            raise SubtaskControlError("Invalid subtask review decision", field="decision")
        if not tool_call_id or not reason.strip():
            raise SubtaskControlError("Review requires a tool-call ID and reason", field="reason")
        async with session_scope() as session:
            parent = await session.scalar(select(Run).where(Run.id == parent_id).with_for_update())
            if parent is None or parent.status != "running":
                raise SubtaskControlError("Parent Run is not active", code="subtask_review_parent_inactive")
            row = await session.scalar(select(AgentSubtask).where(
                AgentSubtask.id == task_id, AgentSubtask.parent_run_id == parent_id)
                .with_for_update().execution_options(populate_existing=True))
            if row is None or row.user_id != parent.user_id:
                raise SubtaskControlError("Subtask does not belong to this parent Run", code="subtask_review_wrong_target")
            siblings = (await session.scalars(select(AgentSubtask).where(
                AgentSubtask.parent_run_id == parent_id))).all()
            for sibling in siblings:
                previous = (sibling.result or {}).get("review", {})
                if previous.get("tool_call_id") == tool_call_id:
                    if (sibling.id == task_id and previous.get("status") == decision and previous.get("reason") == reason
                            and previous.get("unresolved_need_ids", []) == list(unresolved_need_ids)):
                        return snapshot(row)
                    raise SubtaskControlError("Review identity was reused with different arguments", code="subtask_review_identity_conflict")
            previous = (row.result or {}).get("review", {})
            if previous.get("status") in {"accepted", "revision_requested", "blocked"}:
                successor = previous.get("revision_id")
                suffix = f"; follow revision {successor}" if successor else ""
                raise SubtaskControlError(f"Subtask review is already final{suffix}", code="subtask_review_closed")
            if row.status not in SUBTASK_TERMINAL:
                raise SubtaskControlError("Only terminal subtasks can be reviewed", code="subtask_review_not_terminal")
            handoff = (row.result or {}).get("handoff", {})
            needs_input = handoff.get("status") == "needs_input"
            if decision != "blocked" and (row.status != "completed" or needs_input):
                raise SubtaskControlError("Unsuccessful or needs_input subtasks can only be blocked", field="decision")
            round_number = max(row.payload.get("revision_round", 0), row.payload.get("recovery_count", 0))
            review = {"status": decision, "reason": reason, "round": round_number,
                      "tool_call_id": tool_call_id}
            if decision == "revision_requested":
                if round_number >= min(SUBTASK_MAX_REVISIONS, SUBTASK_MAX_RECOVERIES):
                    raise SubtaskControlError("Subtask revision limit reached", code="subtask_review_limit")
                if row.deadline <= now() or not await self.authorized(session, row):
                    raise SubtaskControlError("Subtask deadline or authorization expired", code="subtask_review_expired")
                # A revision is a new, explicitly requested task, never replay an
                # unknown execution or reuse its checkpoint/output directory.
                revision_id = str(uuid5(NAMESPACE_URL, f"{parent_id}:{tool_call_id}:child"))
                if any(item.id == revision_id or item.tool_call_id == tool_call_id for item in siblings):
                    raise SubtaskControlError("Review identity conflicts with an existing dispatch", code="subtask_review_identity_conflict")
                payload = deepcopy(row.payload)
                plan = (row.result or {}).get("crosspaper_plan")
                if plan and payload.get("crosspaper_strategy") in RECOVERED_RUN_STRATEGIES:
                    allowed = set(range(1, len(plan["needs"]) + 1))
                    if not unresolved_need_ids or not set(unresolved_need_ids) <= allowed:
                        raise SubtaskControlError("Identify the original evidence needs to repair",
                                                  field="unresolved_need_ids", code="subtask_review_scope")
                    payload.update(crosspaper_required_plan=plan)
                payload.update(revision_round=round_number + 1, revision_of=row.id,
                    review_feedback=[*payload.get("review_feedback", []), reason])
                if "lineage_id" in payload or "recovery_count" in payload:
                    payload.update(recovery_count=round_number + 1, lineage_id=payload.get("lineage_id") or row.id)
                session.add(AgentSubtask(id=revision_id, parent_run_id=parent_id,
                    tool_call_id=tool_call_id, user_id=row.user_id, project_id=row.project_id,
                    thread_id=row.thread_id, status="queued", result={}, attempts=0,
                    checkpoint_ns=f"subagent:{revision_id}",
                    output_dir=f"/tasks/{parent_id}/{revision_id}/output", payload=payload,
                    deadline=row.deadline))
                review["revision_id"] = revision_id
            if unresolved_need_ids:
                review["unresolved_need_ids"] = list(unresolved_need_ids)
            row.result = {**(row.result or {}), "review": review}
            row.updated_at = now()
            try:
                await session.flush()
            except Exception:
                logger.exception("Subtask review write failed parent=%s child=%s reviewer=%s review=%s round=%s",
                                 parent_id, task_id, parent.user_id, tool_call_id, round_number)
                raise
            return snapshot(row)

    async def candidates(self):
        async with session_scope() as session:
            return list((await session.scalars(select(AgentSubtask.id)
                .where(AgentSubtask.status.in_(("queued", "running"))).order_by(AgentSubtask.created_at).limit(100))).all())

    @staticmethod
    def transition(row, status):
        require_subtask_transition(row.status, status)
        row.status, row.updated_at = status, now()

    async def claim(self, task_id):
        async with session_scope() as session:
            initial = await session.get(AgentSubtask, task_id)
            if initial is None:
                return None
            parent = await session.scalar(select(Run).where(Run.id == initial.parent_run_id).with_for_update())
            row = await session.scalar(select(AgentSubtask).where(AgentSubtask.id == task_id)
                .with_for_update().execution_options(populate_existing=True))
            if row.status in SUBTASK_TERMINAL:
                return None
            if parent is None or subtask_parent_action(parent.status, await self.authorized(session, row)) == "cancel":
                self.transition(row, "cancelled")
                row.lease_token = None
                return None
            if row.deadline <= now():
                self.transition(row, "timed_out")
                row.lease_token = None
                return None
            if row.status == "running":
                if row.lease_until and row.lease_until > now():
                    return None
                if row.payload.get("may_mutate"):
                    self.transition(row, "unknown")
                    row.result = {"error": "Worker lease expired with possible mutations; explicit reconciliation required, no replay"}
                    row.lease_token = None
                    return None
                # Read-only checkpoint continuation is safe.
                self.transition(row, "queued")
            if subtask_parent_action(parent.status) != "execute":
                return None
            active = await session.scalar(select(AgentSubtask.id).where(
                AgentSubtask.parent_run_id == row.parent_run_id, AgentSubtask.status == "running")
                .offset(SUBTASK_MAX_PARALLEL - 1).limit(1))
            if active:
                return None
            self.transition(row, "running")
            row.lease_token = str(uuid4())
            row.lease_until = min(row.deadline, now() + timedelta(seconds=30))
            row.attempts += 1
            await session.flush()
            return snapshot(row)

    async def heartbeat(self, task_id, token):
        async with session_scope() as session:
            row = await session.scalar(select(AgentSubtask).where(AgentSubtask.id == task_id)
                .with_for_update().execution_options(populate_existing=True))
            if row is None or row.status != "running" or row.lease_token != token or row.deadline <= now() or not row.lease_until or row.lease_until <= now():
                return False
            parent = await session.get(Run, row.parent_run_id)
            if parent is None or subtask_parent_action(parent.status, await self.authorized(session, row)) != "execute":
                return False
            row.lease_until = min(row.deadline, now() + timedelta(seconds=30))
            return True

    async def finish(self, task_id, token, status, result):
        async with session_scope() as session:
            initial = await session.get(AgentSubtask, task_id)
            if initial is None:
                return False
            parent = await session.scalar(select(Run).where(Run.id == initial.parent_run_id).with_for_update())
            row = await session.scalar(select(AgentSubtask).where(AgentSubtask.id == task_id)
                .with_for_update().execution_options(populate_existing=True))
            if row is None or row.status != "running" or row.lease_token != token or not row.lease_until or row.lease_until <= now():
                return False
            if parent is None or subtask_parent_action(parent.status, await self.authorized(session, row)) != "execute":
                self.transition(row, "cancelled")
                row.lease_token, row.lease_until = None, None
                return False
            self.transition(row, status)
            row.result, row.lease_token, row.lease_until = result, None, None
            return True

    async def cancel(self, parent_id, task_id=None):
        async with session_scope() as session:
            await session.scalar(select(Run).where(Run.id == parent_id).with_for_update())
            query = select(AgentSubtask).where(AgentSubtask.parent_run_id == parent_id,
                AgentSubtask.status.in_(("queued", "running"))).with_for_update()
            if task_id:
                query = query.where(AgentSubtask.id == task_id)
            for row in (await session.scalars(query)).all():
                self.transition(row, "cancelled")
                row.lease_token, row.lease_until = None, None


class DurableSubtaskScheduler:
    def __init__(self, execute, repository=None, emit=None):
        self.repository = repository if repository is not None else SQLSubtaskRepository()
        self.execute, self.emit = execute, emit
        self.tasks = {}

    async def dispatch(self, record):
        row = await self.repository.create(record)
        await self.event(row)
        return self.public(row)

    @staticmethod
    def public(row):
        payload = row.get("payload") or {}
        return {**{key: row[key] for key in ("id", "parent_run_id", "status", "checkpoint_ns", "output_dir", "result")},
            "role": payload.get("role"), "goal": payload.get("goal", ""),
            "intent_revision": payload.get("intent_revision"),
            "intent_task_ids": payload.get("intent_task_ids", []),
            "replaces_subtask_id": payload.get("replaces_subtask_id"),
            "lineage_id": payload.get("lineage_id") or row["id"],
            "recovery_count": max(payload.get("recovery_count", 0), payload.get("revision_round", 0)),
            "skill_versions": [{key: pin.get(key) for key in ("name", "version", "sha256")}
                               for pin in payload.get("skill_pins", [])],
            "review": (row.get("result") or {}).get("review") or {
                "status": "pending", "round": payload.get("revision_round", 0)}}

    async def review(self, parent_id, task_id, decision, reason, tool_call_id, *, unresolved_need_ids=()):
        scope = {"unresolved_need_ids": unresolved_need_ids} if unresolved_need_ids else {}
        row = await self.repository.review(parent_id, task_id, decision, reason, tool_call_id, **scope)
        await self.event(row)
        revision_id = (row.get("result") or {}).get("review", {}).get("revision_id")
        if revision_id:
            for revision in await self.repository.list(parent_id):
                if revision["id"] == revision_id:
                    await self.event(revision)
                    break
        return self.public(row)

    async def event(self, row):
        if self.emit:
            await self.emit("subtask.updated", {**self.public(row), "subtask_id": row["id"],
                "task_group_id": row["parent_run_id"], "event_key":
                    f"{row['id']}:{row['status']}:{row.get('attempts', 0)}:"
                    f"{(row.get('result') or {}).get('review', {}).get('tool_call_id', '')}"})

    async def tick(self):
        for task_id in await self.repository.candidates():
            if task_id in self.tasks:
                continue
            row = await self.repository.claim(task_id)
            if row:
                self.tasks[task_id] = asyncio.create_task(self._execute(row))

    async def _execute(self, row):
        task_id, token = row["id"], row["lease_token"]
        operation = asyncio.create_task(self.execute(row))
        status, result = "failed", {}
        try:
            await self.event(row)
            while not operation.done():
                done, _ = await asyncio.wait({operation}, timeout=5)
                if not done and not await self.repository.heartbeat(task_id, token):
                    operation.cancel()
                    return
            result = await operation
            status = "completed"
        except asyncio.CancelledError:
            operation.cancel()
            raise
        except Exception as exc:
            result = {"error": str(exc)[:1000]}
        finally:
            if not operation.done():
                operation.cancel()
            await asyncio.gather(operation, return_exceptions=True)
            self.tasks.pop(task_id, None)
        if await self.repository.finish(task_id, token, status, result):
            await self.event({**row, "status": status, "result": result})

    async def list(self, parent_id):
        return [self.public(row) for row in await self.repository.list(parent_id)]

    async def wait(self, parent_id, timeout=30, task_id=None, *, until_review=False):
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            rows = await self.list(parent_id)
            rows = [row for row in rows if not task_id or row["id"] == task_id]
            terminal = [row for row in rows if row["status"] in SUBTASK_TERMINAL]
            if (len(terminal) == len(rows) or asyncio.get_running_loop().time() >= deadline
                    or until_review and any(row["review"]["status"] == "pending" for row in terminal)):
                return rows
            await asyncio.sleep(.1)

    async def cancel(self, parent_id, task_id=None):
        await self.repository.cancel(parent_id, task_id)
        rows = await self.list(parent_id)
        pending = []
        for row in rows:
            if row["status"] == "cancelled" and row["id"] in self.tasks:
                self.tasks[row["id"]].cancel()
                pending.append(self.tasks[row["id"]])
        await asyncio.gather(*pending, return_exceptions=True)
        return rows

    async def close(self):
        for task in list(self.tasks.values()):
            task.cancel()
        await asyncio.gather(*list(self.tasks.values()), return_exceptions=True)

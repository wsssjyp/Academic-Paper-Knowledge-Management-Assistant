"""Versioned Agent memory snapshots and controlled commits."""

from __future__ import annotations

from collections import defaultdict
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from app.models.agent import (
    MemoryScopeType,
    MemoryVersionRecord,
)
from app.repositories.agent import AgentStore, agent_store


class MemoryOperation(StrEnum):
    ADD = "ADD"
    UPDATE = "UPDATE"
    DELETE = "DELETE"


class MemoryChange(BaseModel):
    memory_key: str
    operation: MemoryOperation
    value: Any = None
    source_refs: list[str] = Field(default_factory=list)
    step_id: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    scope_type: MemoryScopeType = MemoryScopeType.RUN
    scope_id: str | None = None


class MemorySnapshot(BaseModel):
    version: int = 0
    data: dict[str, Any] = Field(default_factory=dict)
    source_refs: list[str] = Field(default_factory=list)


class MemoryCommitResult(BaseModel):
    versions: list[MemoryVersionRecord] = Field(default_factory=list)
    pending_profile_suggestions: list[MemoryChange] = Field(
        default_factory=list
    )


class AgentMemoryService:
    """Load merged snapshots and write new versions at the end of a Run."""

    def __init__(self, store: AgentStore | None = None) -> None:
        self.store = store or agent_store

    def load(
        self,
        conversation_id: str,
        run_id: str,
    ) -> MemorySnapshot:
        global_record = self.store.memory.get_latest(
            MemoryScopeType.GLOBAL,
            "default",
        )
        thread_record = self.store.memory.get_latest(
            MemoryScopeType.THREAD,
            conversation_id,
        )
        run_record = self.store.memory.get_latest(
            MemoryScopeType.RUN,
            run_id,
        )
        records = [
            record
            for record in (global_record, thread_record, run_record)
            if record is not None
        ]
        data: dict[str, Any] = {}
        source_refs: list[str] = []
        for record in records:
            snapshot = self._record_data(record)
            data.update(snapshot)
            source_refs.extend(record.source_refs_json)
        return MemorySnapshot(
            version=max((record.version for record in records), default=0),
            data=data,
            source_refs=source_refs,
        )

    def commit(
        self,
        *,
        run_id: str,
        conversation_id: str,
        changes: list[MemoryChange],
    ) -> MemoryCommitResult:
        groups: dict[
            tuple[MemoryScopeType, str],
            list[MemoryChange],
        ] = defaultdict(list)
        pending: list[MemoryChange] = []
        for change in changes:
            if change.memory_key.startswith("profile."):
                pending.append(change)
                continue
            scope_id = change.scope_id
            if scope_id is None:
                if change.scope_type == MemoryScopeType.GLOBAL:
                    scope_id = "default"
                elif change.scope_type == MemoryScopeType.THREAD:
                    scope_id = conversation_id
                else:
                    scope_id = run_id
            groups[(change.scope_type, scope_id)].append(change)

        versions: list[MemoryVersionRecord] = []
        for (scope_type, scope_id), scoped_changes in groups.items():
            latest = self.store.memory.get_latest(scope_type, scope_id)
            data = self._record_data(latest) if latest is not None else {}
            source_refs: list[str] = []
            for change in scoped_changes:
                self._apply_change(data, change)
                source_refs.extend(change.source_refs)
                source_refs.extend(change.evidence_ids)
            record = self.store.memory.commit(
                scope_type,
                scope_id,
                {
                    "data": data,
                    "changes": [
                        change.model_dump(mode="json")
                        for change in scoped_changes
                    ],
                },
                source_refs,
            )
            versions.append(record)
        return MemoryCommitResult(
            versions=versions,
            pending_profile_suggestions=pending,
        )

    @staticmethod
    def _record_data(
        record: MemoryVersionRecord | None,
    ) -> dict[str, Any]:
        if record is None:
            return {}
        raw = record.snapshot_json.get("data")
        if isinstance(raw, dict):
            return dict(raw)
        return dict(record.snapshot_json)

    @staticmethod
    def _apply_change(data: dict[str, Any], change: MemoryChange) -> None:
        key = change.memory_key
        if change.operation == MemoryOperation.DELETE:
            data.pop(key, None)
            return
        if change.operation == MemoryOperation.ADD:
            current = data.get(key)
            if isinstance(current, list):
                current.append(change.value)
            elif current is None:
                data[key] = (
                    list(change.value)
                    if isinstance(change.value, list)
                    else [change.value]
                )
            else:
                data[key] = [current, change.value]
            return
        data[key] = change.value

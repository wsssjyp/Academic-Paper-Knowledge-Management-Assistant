"""SQLite repositories for the autonomous Agent state model.

The Agent tables intentionally live in their own SQLite database.  The old
recommendation store remains a separate compatibility subsystem and is never
read or written by this module.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import settings
from app.models.agent import (
    AgentEventRecord,
    ApprovalRecord,
    ApprovalStatus,
    CheckpointRecord,
    ControlCode,
    ConversationRecord,
    EvidenceRecord,
    FailureCode,
    JobRecord,
    JobStatus,
    MemoryScopeType,
    MemoryVersionRecord,
    PlanRecord,
    PlanStatus,
    RunRecord,
    RunStatus,
    StepRecord,
    StepStatus,
    TERMINAL_RUN_STATUSES,
    ToolCallRecord,
    ToolCallStatus,
    TurnRecord,
    TurnType,
    utc_now,
)


_RUN_TRANSITIONS: dict[RunStatus, set[RunStatus]] = {
    RunStatus.RUNNING: {
        RunStatus.WAITING_APPROVAL,
        RunStatus.WAITING_FOR_INPUT,
        RunStatus.PAUSED,
        RunStatus.SUCCEEDED,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
    },
    RunStatus.WAITING_APPROVAL: {
        RunStatus.RUNNING,
        RunStatus.WAITING_FOR_INPUT,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
    },
    RunStatus.WAITING_FOR_INPUT: {
        RunStatus.RUNNING,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
    },
    RunStatus.PAUSED: {
        RunStatus.RUNNING,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
    },
    RunStatus.SUCCEEDED: set(),
    RunStatus.FAILED: set(),
    RunStatus.CANCELLED: set(),
}


def _timestamp(value: datetime | None = None) -> str:
    current = value or utc_now()
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc).isoformat()


def _parse_timestamp(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _json_dump(value: Any) -> str:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _json_load(value: str | None, default: Any = None) -> Any:
    if value is None:
        return default
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


def _identifier(prefix: str, value: str | None = None) -> str:
    return value or f"{prefix}_{uuid.uuid4().hex}"


def _enum_value(value: Any, enum_type: type[Any] | None = None) -> Any:
    if value is None or enum_type is None:
        return value
    return enum_type(value).value


def _derive_job_status(run_status: RunStatus | str | None) -> JobStatus:
    if run_status is None:
        return JobStatus.QUEUED
    status = RunStatus(run_status)
    if status == RunStatus.SUCCEEDED:
        return JobStatus.SUCCEEDED
    if status == RunStatus.FAILED:
        return JobStatus.FAILED
    if status == RunStatus.CANCELLED:
        return JobStatus.CANCELLED
    return JobStatus.RUNNING


def _assert_run_transition(current: RunStatus, target: RunStatus) -> None:
    if current == target:
        return
    if target not in _RUN_TRANSITIONS[current]:
        raise ValueError(f"invalid run transition: {current.value} -> {target.value}")


class AgentDatabase:
    """Small connection and transaction helper shared by Agent repositories."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(
            db_path if db_path is not None else settings.resolved_agent_db_path
        ).resolve()

    def init_schema(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        connection = self._connect()
        try:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    legacy_thread_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS turns (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL
                        REFERENCES conversations(id) ON DELETE CASCADE,
                    parent_turn_id TEXT
                        REFERENCES turns(id) ON DELETE SET NULL,
                    resumes_run_id TEXT,
                    type TEXT NOT NULL
                        CHECK (type IN ('user', 'clarification')),
                    content TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_agent_turns_conversation_created
                    ON turns(conversation_id, created_at, id);

                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL
                        REFERENCES conversations(id) ON DELETE CASCADE,
                    root_turn_id TEXT NOT NULL
                        REFERENCES turns(id) ON DELETE CASCADE,
                    status TEXT NOT NULL
                        CHECK (
                            status IN (
                                'QUEUED', 'RUNNING', 'SUCCEEDED',
                                'FAILED', 'CANCELLED'
                            )
                        ),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_agent_jobs_conversation_created
                    ON jobs(conversation_id, created_at, id);

                CREATE TABLE IF NOT EXISTS plans (
                    id TEXT PRIMARY KEY,
                    turn_id TEXT NOT NULL
                        REFERENCES turns(id) ON DELETE CASCADE,
                    version INTEGER NOT NULL CHECK (version > 0),
                    mode TEXT NOT NULL,
                    status TEXT NOT NULL
                        CHECK (
                            status IN (
                                'DRAFT', 'ACTIVE', 'SUCCEEDED',
                                'FAILED', 'CANCELLED', 'SUPERSEDED'
                            )
                        ),
                    summary TEXT NOT NULL DEFAULT '',
                    expected_outcome TEXT NOT NULL DEFAULT '',
                    estimated_steps INTEGER NOT NULL DEFAULT 1
                        CHECK (estimated_steps >= 0),
                    created_at TEXT NOT NULL,
                    finished_at TEXT,
                    UNIQUE(turn_id, version)
                );

                CREATE INDEX IF NOT EXISTS idx_agent_plans_turn_created
                    ON plans(turn_id, created_at, id);

                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL
                        REFERENCES jobs(id) ON DELETE CASCADE,
                    root_turn_id TEXT NOT NULL
                        REFERENCES turns(id) ON DELETE CASCADE,
                    plan_id TEXT
                        REFERENCES plans(id) ON DELETE SET NULL,
                    plan_version INTEGER,
                    mode TEXT NOT NULL,
                    status TEXT NOT NULL
                        CHECK (
                            status IN (
                                'RUNNING', 'WAITING_APPROVAL',
                                'WAITING_FOR_INPUT', 'PAUSED',
                                'SUCCEEDED', 'FAILED', 'CANCELLED'
                            )
                        ),
                    failure_code TEXT,
                    control_code TEXT,
                    actor_id TEXT NOT NULL DEFAULT 'local',
                    started_at TEXT,
                    finished_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_agent_runs_job_created
                    ON runs(job_id, created_at, id);

                CREATE TABLE IF NOT EXISTS steps (
                    id TEXT PRIMARY KEY,
                    plan_id TEXT NOT NULL
                        REFERENCES plans(id) ON DELETE CASCADE,
                    action_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    args_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL
                        CHECK (
                            status IN (
                                'PENDING', 'READY', 'RUNNING',
                                'WAITING_APPROVAL', 'SUCCEEDED',
                                'FAILED', 'SKIPPED', 'CANCELLED'
                            )
                        ),
                    dependencies_json TEXT NOT NULL DEFAULT '[]',
                    max_retries INTEGER NOT NULL DEFAULT 0
                        CHECK (max_retries >= 0),
                    expected_output_schema_json TEXT,
                    evidence_refs_json TEXT NOT NULL DEFAULT '[]',
                    supersedes_step_id TEXT
                        REFERENCES steps(id) ON DELETE SET NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    created_at TEXT NOT NULL,
                    UNIQUE(plan_id, action_id)
                );

                CREATE INDEX IF NOT EXISTS idx_agent_steps_plan_created
                    ON steps(plan_id, created_at, id);

                CREATE TABLE IF NOT EXISTS tool_calls (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL
                        REFERENCES runs(id) ON DELETE CASCADE,
                    step_id TEXT NOT NULL
                        REFERENCES steps(id) ON DELETE CASCADE,
                    action_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    args_json TEXT NOT NULL DEFAULT '{}',
                    arguments_snapshot_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL
                        CHECK (
                            status IN (
                                'PENDING', 'EXECUTING', 'AWAITING_APPROVAL',
                                'SUCCEEDED', 'FAILED', 'UNKNOWN', 'CANCELLED'
                            )
                        ),
                    attempt INTEGER NOT NULL DEFAULT 1 CHECK (attempt > 0),
                    idempotency_key TEXT NOT NULL,
                    result_json TEXT,
                    error_json TEXT,
                    evidence_refs_json TEXT NOT NULL DEFAULT '[]',
                    approval_id TEXT,
                    actor_id TEXT NOT NULL DEFAULT 'local',
                    started_at TEXT,
                    finished_at TEXT,
                    created_at TEXT NOT NULL,
                    UNIQUE(idempotency_key, attempt)
                );

                CREATE INDEX IF NOT EXISTS idx_agent_tool_calls_run_created
                    ON tool_calls(run_id, created_at, id);
                CREATE INDEX IF NOT EXISTS idx_agent_tool_calls_step
                    ON tool_calls(step_id, created_at, id);

                CREATE TABLE IF NOT EXISTS approvals (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL
                        REFERENCES runs(id) ON DELETE CASCADE,
                    tool_call_id TEXT NOT NULL
                        REFERENCES tool_calls(id) ON DELETE CASCADE,
                    status TEXT NOT NULL
                        CHECK (
                            status IN ('pending', 'approved', 'rejected', 'expired')
                        ),
                    requested_at TEXT NOT NULL,
                    decided_at TEXT,
                    actor_id TEXT NOT NULL DEFAULT 'local',
                    decision_reason TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_agent_approvals_run_requested
                    ON approvals(run_id, requested_at, id);

                CREATE TABLE IF NOT EXISTS checkpoints (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL
                        REFERENCES runs(id) ON DELETE CASCADE,
                    version INTEGER NOT NULL CHECK (version > 0),
                    status TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    UNIQUE(run_id, version)
                );

                CREATE INDEX IF NOT EXISTS idx_agent_checkpoints_run_created
                    ON checkpoints(run_id, created_at, id);

                CREATE TABLE IF NOT EXISTS agent_events (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL
                        REFERENCES runs(id) ON DELETE CASCADE,
                    seq INTEGER NOT NULL CHECK (seq > 0),
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    UNIQUE(run_id, seq)
                );

                CREATE INDEX IF NOT EXISTS idx_agent_events_run_seq
                    ON agent_events(run_id, seq);

                CREATE TABLE IF NOT EXISTS evidence (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL
                        REFERENCES runs(id) ON DELETE CASCADE,
                    step_id TEXT
                        REFERENCES steps(id) ON DELETE SET NULL,
                    tool_call_id TEXT
                        REFERENCES tool_calls(id) ON DELETE SET NULL,
                    source_type TEXT NOT NULL,
                    paper_id TEXT,
                    chunk_id TEXT,
                    page INTEGER,
                    excerpt TEXT NOT NULL,
                    score REAL,
                    graph_path TEXT,
                    content_hash TEXT NOT NULL,
                    seq INTEGER NOT NULL CHECK (seq > 0),
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_agent_evidence_run_seq
                    ON evidence(run_id, seq);
                CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_evidence_dedup
                    ON evidence(
                        source_type,
                        COALESCE(paper_id, ''),
                        COALESCE(chunk_id, ''),
                        COALESCE(page, -1),
                        content_hash
                    );

                CREATE TABLE IF NOT EXISTS memory_versions (
                    id TEXT PRIMARY KEY,
                    scope_type TEXT NOT NULL
                        CHECK (scope_type IN ('global', 'thread', 'run')),
                    scope_id TEXT NOT NULL,
                    version INTEGER NOT NULL CHECK (version > 0),
                    snapshot_json TEXT NOT NULL DEFAULT '{}',
                    source_refs_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    UNIQUE(scope_type, scope_id, version)
                );

                CREATE INDEX IF NOT EXISTS idx_agent_memory_scope_created
                    ON memory_versions(scope_type, scope_id, version);
                """
            )
            connection.commit()
        finally:
            connection.close()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            yield connection
        finally:
            connection.close()


class BaseAgentRepository:
    """Base class for repositories sharing one Agent SQLite database."""

    def __init__(self, database: AgentDatabase) -> None:
        self.database = database


def _insert_event(
    connection: sqlite3.Connection,
    run_id: str,
    event_type: str,
    payload: Mapping[str, Any] | None = None,
    *,
    created_at: datetime | None = None,
) -> AgentEventRecord:
    row = connection.execute(
        """
        SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq
        FROM agent_events
        WHERE run_id = ?
        """,
        (run_id,),
    ).fetchone()
    seq = int(row["next_seq"])
    identifier = _identifier("event")
    timestamp = _timestamp(created_at)
    connection.execute(
        """
        INSERT INTO agent_events (
            id, run_id, seq, event_type, payload_json, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            identifier,
            run_id,
            seq,
            event_type,
            _json_dump(dict(payload or {})),
            timestamp,
        ),
    )
    return AgentEventRecord(
        id=identifier,
        run_id=run_id,
        seq=seq,
        event_type=event_type,
        payload_json=dict(payload or {}),
        created_at=_parse_timestamp(timestamp),
    )


class ConversationRepository(BaseAgentRepository):
    def create(
        self,
        legacy_thread_id: str | None = None,
        *,
        conversation_id: str | None = None,
        created_at: datetime | None = None,
        updated_at: datetime | None = None,
    ) -> ConversationRecord:
        identifier = _identifier("conversation", conversation_id)
        created = _timestamp(created_at)
        updated = _timestamp(updated_at or created_at)
        with self.database.write() as connection:
            connection.execute(
                """
                INSERT INTO conversations (
                    id, legacy_thread_id, created_at, updated_at
                )
                VALUES (?, ?, ?, ?)
                """,
                (identifier, legacy_thread_id, created, updated),
            )
        record = self.get(identifier)
        if record is None:
            raise RuntimeError("failed to create conversation")
        return record

    def get(self, conversation_id: str) -> ConversationRecord | None:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT * FROM conversations WHERE id = ?",
                (conversation_id,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def list(self) -> list[ConversationRecord]:
        with self.database.read() as connection:
            rows = connection.execute(
                """
                SELECT * FROM conversations
                ORDER BY updated_at DESC, created_at DESC, id DESC
                """
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def touch(
        self,
        conversation_id: str,
        updated_at: datetime | None = None,
    ) -> ConversationRecord | None:
        with self.database.write() as connection:
            cursor = connection.execute(
                """
                UPDATE conversations
                SET updated_at = ?
                WHERE id = ?
                """,
                (_timestamp(updated_at), conversation_id),
            )
            if cursor.rowcount == 0:
                return None
            row = connection.execute(
                "SELECT * FROM conversations WHERE id = ?",
                (conversation_id,),
            ).fetchone()
        return self._row_to_record(row)

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> ConversationRecord:
        return ConversationRecord(
            id=row["id"],
            legacy_thread_id=row["legacy_thread_id"],
            created_at=_parse_timestamp(row["created_at"]),
            updated_at=_parse_timestamp(row["updated_at"]),
        )


class TurnRepository(BaseAgentRepository):
    def create(
        self,
        conversation_id: str,
        turn_type: TurnType | str,
        content: str = "",
        parent_turn_id: str | None = None,
        resumes_run_id: str | None = None,
        *,
        turn_id: str | None = None,
        created_at: datetime | None = None,
    ) -> TurnRecord:
        identifier = _identifier("turn", turn_id)
        timestamp = _timestamp(created_at)
        with self.database.write() as connection:
            connection.execute(
                """
                INSERT INTO turns (
                    id, conversation_id, parent_turn_id, resumes_run_id,
                    type, content, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    identifier,
                    conversation_id,
                    parent_turn_id,
                    resumes_run_id,
                    _enum_value(turn_type, TurnType),
                    content,
                    timestamp,
                ),
            )
            connection.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?",
                (timestamp, conversation_id),
            )
        record = self.get(identifier)
        if record is None:
            raise RuntimeError("failed to create turn")
        return record

    def get(self, turn_id: str) -> TurnRecord | None:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT * FROM turns WHERE id = ?",
                (turn_id,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def list_by_conversation(self, conversation_id: str) -> list[TurnRecord]:
        with self.database.read() as connection:
            rows = connection.execute(
                """
                SELECT * FROM turns
                WHERE conversation_id = ?
                ORDER BY created_at ASC, id ASC
                """,
                (conversation_id,),
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> TurnRecord:
        return TurnRecord(
            id=row["id"],
            conversation_id=row["conversation_id"],
            parent_turn_id=row["parent_turn_id"],
            resumes_run_id=row["resumes_run_id"],
            type=TurnType(row["type"]),
            content=row["content"],
            created_at=_parse_timestamp(row["created_at"]),
        )


class JobRepository(BaseAgentRepository):
    def create(
        self,
        conversation_id: str,
        root_turn_id: str,
        *,
        status: JobStatus | str = JobStatus.QUEUED,
        job_id: str | None = None,
        created_at: datetime | None = None,
        updated_at: datetime | None = None,
    ) -> JobRecord:
        identifier = _identifier("job", job_id)
        created = _timestamp(created_at)
        updated = _timestamp(updated_at or created_at)
        with self.database.write() as connection:
            connection.execute(
                """
                INSERT INTO jobs (
                    id, conversation_id, root_turn_id, status,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    identifier,
                    conversation_id,
                    root_turn_id,
                    _enum_value(status, JobStatus),
                    created,
                    updated,
                ),
            )
        record = self.get(identifier)
        if record is None:
            raise RuntimeError("failed to create job")
        return record

    def get(self, job_id: str) -> JobRecord | None:
        with self.database.read() as connection:
            row = connection.execute(
                """
                SELECT j.*,
                       (
                           SELECT r.status
                           FROM runs AS r
                           WHERE r.job_id = j.id
                           ORDER BY r.created_at DESC, r.id DESC
                           LIMIT 1
                       ) AS latest_run_status
                FROM jobs AS j
                WHERE j.id = ?
                """,
                (job_id,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def list_by_conversation(self, conversation_id: str) -> list[JobRecord]:
        with self.database.read() as connection:
            rows = connection.execute(
                """
                SELECT j.*,
                       (
                           SELECT r.status
                           FROM runs AS r
                           WHERE r.job_id = j.id
                           ORDER BY r.created_at DESC, r.id DESC
                           LIMIT 1
                       ) AS latest_run_status
                FROM jobs AS j
                WHERE j.conversation_id = ?
                ORDER BY j.created_at DESC, j.id DESC
                """,
                (conversation_id,),
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> JobRecord:
        latest = row["latest_run_status"]
        return JobRecord(
            id=row["id"],
            conversation_id=row["conversation_id"],
            root_turn_id=row["root_turn_id"],
            status=_derive_job_status(latest),
            created_at=_parse_timestamp(row["created_at"]),
            updated_at=_parse_timestamp(row["updated_at"]),
        )


class RunRepository(BaseAgentRepository):
    def create(
        self,
        job_id: str,
        root_turn_id: str,
        mode: str = "fixed",
        actor_id: str = "local",
        *,
        status: RunStatus | str = RunStatus.RUNNING,
        plan_id: str | None = None,
        plan_version: int | None = None,
        run_id: str | None = None,
        created_at: datetime | None = None,
    ) -> RunRecord:
        status_value = RunStatus(status)
        identifier = _identifier("run", run_id)
        created = _timestamp(created_at)
        started_at = created if status_value == RunStatus.RUNNING else None
        with self.database.write() as connection:
            connection.execute(
                """
                INSERT INTO runs (
                    id, job_id, root_turn_id, plan_id, plan_version, mode,
                    status, actor_id, started_at, finished_at,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                (
                    identifier,
                    job_id,
                    root_turn_id,
                    plan_id,
                    plan_version,
                    mode,
                    status_value.value,
                    actor_id,
                    started_at,
                    created,
                    created,
                ),
            )
            connection.execute(
                """
                UPDATE jobs
                SET status = ?, updated_at = ?
                WHERE id = ?
                """,
                (_derive_job_status(status_value).value, created, job_id),
            )
        record = self.get(identifier)
        if record is None:
            raise RuntimeError("failed to create run")
        return record

    def get(self, run_id: str) -> RunRecord | None:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT * FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def list_by_job(self, job_id: str) -> list[RunRecord]:
        with self.database.read() as connection:
            rows = connection.execute(
                """
                SELECT * FROM runs
                WHERE job_id = ?
                ORDER BY created_at ASC, id ASC
                """,
                (job_id,),
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def attach_plan(
        self,
        run_id: str,
        plan_id: str,
        plan_version: int,
    ) -> RunRecord | None:
        with self.database.write() as connection:
            cursor = connection.execute(
                """
                UPDATE runs
                SET plan_id = ?, plan_version = ?, updated_at = ?
                WHERE id = ?
                """,
                (plan_id, plan_version, _timestamp(), run_id),
            )
            if cursor.rowcount == 0:
                return None
            row = connection.execute(
                "SELECT * FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
        return self._row_to_record(row)

    def update_mode(self, run_id: str, mode: str) -> RunRecord | None:
        """Persist the mode selected by the Router."""
        with self.database.write() as connection:
            cursor = connection.execute(
                """
                UPDATE runs
                SET mode = ?, updated_at = ?
                WHERE id = ?
                """,
                (mode, _timestamp(), run_id),
            )
            if cursor.rowcount == 0:
                return None
            row = connection.execute(
                "SELECT * FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
        return self._row_to_record(row)

    def transition(
        self,
        run_id: str,
        status: RunStatus | str,
        *,
        failure_code: FailureCode | str | None = None,
        control_code: ControlCode | str | None = None,
        event_type: str | None = None,
        event_payload: Mapping[str, Any] | None = None,
        updated_at: datetime | None = None,
    ) -> RunRecord | None:
        target = RunStatus(status)
        timestamp = _timestamp(updated_at)
        with self.database.write() as connection:
            row = connection.execute(
                "SELECT * FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
            if row is None:
                return None
            current = RunStatus(row["status"])
            _assert_run_transition(current, target)

            started_at = row["started_at"]
            if target == RunStatus.RUNNING and started_at is None:
                started_at = timestamp
            finished_at = timestamp if target in TERMINAL_RUN_STATUSES else None

            connection.execute(
                """
                UPDATE runs
                SET status = ?,
                    failure_code = ?,
                    control_code = ?,
                    started_at = ?,
                    finished_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    target.value,
                    _enum_value(failure_code, FailureCode),
                    _enum_value(control_code, ControlCode),
                    started_at,
                    finished_at,
                    timestamp,
                    run_id,
                ),
            )
            connection.execute(
                """
                UPDATE jobs
                SET status = ?, updated_at = ?
                WHERE id = ?
                """,
                (_derive_job_status(target).value, timestamp, row["job_id"]),
            )
            if event_type:
                _insert_event(
                    connection,
                    run_id,
                    event_type,
                    event_payload,
                    created_at=updated_at,
                )
            updated = connection.execute(
                "SELECT * FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
        return self._row_to_record(updated)

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> RunRecord:
        return RunRecord(
            id=row["id"],
            job_id=row["job_id"],
            root_turn_id=row["root_turn_id"],
            plan_id=row["plan_id"],
            plan_version=row["plan_version"],
            mode=row["mode"],
            status=RunStatus(row["status"]),
            failure_code=(
                FailureCode(row["failure_code"])
                if row["failure_code"] is not None
                else None
            ),
            control_code=(
                ControlCode(row["control_code"])
                if row["control_code"] is not None
                else None
            ),
            actor_id=row["actor_id"],
            started_at=_parse_timestamp(row["started_at"]),
            finished_at=_parse_timestamp(row["finished_at"]),
            created_at=_parse_timestamp(row["created_at"]),
            updated_at=_parse_timestamp(row["updated_at"]),
        )


class PlanRepository(BaseAgentRepository):
    def create(
        self,
        turn_id: str,
        *,
        version: int | None = None,
        mode: str = "fixed",
        status: PlanStatus | str = PlanStatus.ACTIVE,
        summary: str = "",
        expected_outcome: str = "",
        estimated_steps: int = 1,
        plan_id: str | None = None,
        created_at: datetime | None = None,
    ) -> PlanRecord:
        identifier = _identifier("plan", plan_id)
        timestamp = _timestamp(created_at)
        with self.database.write() as connection:
            if version is None:
                row = connection.execute(
                    """
                    SELECT COALESCE(MAX(version), 0) + 1 AS next_version
                    FROM plans
                    WHERE turn_id = ?
                    """,
                    (turn_id,),
                ).fetchone()
                version = int(row["next_version"])
            connection.execute(
                """
                INSERT INTO plans (
                    id, turn_id, version, mode, status, summary,
                    expected_outcome, estimated_steps, created_at, finished_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (
                    identifier,
                    turn_id,
                    version,
                    mode,
                    _enum_value(status, PlanStatus),
                    summary,
                    expected_outcome,
                    estimated_steps,
                    timestamp,
                ),
            )
        record = self.get(identifier)
        if record is None:
            raise RuntimeError("failed to create plan")
        return record

    def get(self, plan_id: str) -> PlanRecord | None:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT * FROM plans WHERE id = ?",
                (plan_id,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def list_by_turn(self, turn_id: str) -> list[PlanRecord]:
        with self.database.read() as connection:
            rows = connection.execute(
                """
                SELECT * FROM plans
                WHERE turn_id = ?
                ORDER BY version ASC, created_at ASC, id ASC
                """,
                (turn_id,),
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def finish(
        self,
        plan_id: str,
        status: PlanStatus | str,
        *,
        finished_at: datetime | None = None,
    ) -> PlanRecord | None:
        timestamp = _timestamp(finished_at)
        with self.database.write() as connection:
            cursor = connection.execute(
                """
                UPDATE plans
                SET status = ?, finished_at = ?
                WHERE id = ?
                """,
                (_enum_value(status, PlanStatus), timestamp, plan_id),
            )
            if cursor.rowcount == 0:
                return None
            row = connection.execute(
                "SELECT * FROM plans WHERE id = ?",
                (plan_id,),
            ).fetchone()
        return self._row_to_record(row)

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> PlanRecord:
        return PlanRecord(
            id=row["id"],
            turn_id=row["turn_id"],
            version=row["version"],
            mode=row["mode"],
            status=PlanStatus(row["status"]),
            summary=row["summary"],
            expected_outcome=row["expected_outcome"],
            estimated_steps=row["estimated_steps"],
            created_at=_parse_timestamp(row["created_at"]),
            finished_at=_parse_timestamp(row["finished_at"]),
        )


class StepRepository(BaseAgentRepository):
    def create(
        self,
        plan_id: str,
        action_id: str,
        tool_name: str,
        *,
        args_json: Mapping[str, Any] | None = None,
        status: StepStatus | str = StepStatus.PENDING,
        dependencies_json: list[str] | None = None,
        max_retries: int = 0,
        expected_output_schema_json: Mapping[str, Any] | None = None,
        evidence_refs_json: list[str] | None = None,
        supersedes_step_id: str | None = None,
        step_id: str | None = None,
        created_at: datetime | None = None,
    ) -> StepRecord:
        identifier = _identifier("step", step_id)
        timestamp = _timestamp(created_at)
        with self.database.write() as connection:
            connection.execute(
                """
                INSERT INTO steps (
                    id, plan_id, action_id, tool_name, args_json, status,
                    dependencies_json, max_retries,
                    expected_output_schema_json, evidence_refs_json,
                    supersedes_step_id, started_at, finished_at, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?)
                """,
                (
                    identifier,
                    plan_id,
                    action_id,
                    tool_name,
                    _json_dump(dict(args_json or {})),
                    _enum_value(status, StepStatus),
                    _json_dump(list(dependencies_json or [])),
                    max_retries,
                    (
                        _json_dump(dict(expected_output_schema_json))
                        if expected_output_schema_json is not None
                        else None
                    ),
                    _json_dump(list(evidence_refs_json or [])),
                    supersedes_step_id,
                    timestamp,
                ),
            )
        record = self.get(identifier)
        if record is None:
            raise RuntimeError("failed to create step")
        return record

    def get(self, step_id: str) -> StepRecord | None:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT * FROM steps WHERE id = ?",
                (step_id,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def list_by_plan(self, plan_id: str) -> list[StepRecord]:
        with self.database.read() as connection:
            rows = connection.execute(
                """
                SELECT * FROM steps
                WHERE plan_id = ?
                ORDER BY created_at ASC, id ASC
                """,
                (plan_id,),
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def update_status(
        self,
        step_id: str,
        status: StepStatus | str,
        *,
        evidence_refs_json: list[str] | None = None,
        updated_at: datetime | None = None,
    ) -> StepRecord | None:
        status_value = _enum_value(status, StepStatus)
        timestamp = _timestamp(updated_at)
        with self.database.write() as connection:
            row = connection.execute(
                "SELECT * FROM steps WHERE id = ?",
                (step_id,),
            ).fetchone()
            if row is None:
                return None
            started_at = row["started_at"]
            if status_value == StepStatus.RUNNING.value and started_at is None:
                started_at = timestamp
            finished_at = row["finished_at"]
            if status_value in {
                StepStatus.SUCCEEDED.value,
                StepStatus.FAILED.value,
                StepStatus.SKIPPED.value,
                StepStatus.CANCELLED.value,
            }:
                finished_at = timestamp
            if evidence_refs_json is None:
                evidence_refs = row["evidence_refs_json"]
            else:
                evidence_refs = _json_dump(list(evidence_refs_json))
            connection.execute(
                """
                UPDATE steps
                SET status = ?, started_at = ?, finished_at = ?,
                    evidence_refs_json = ?
                WHERE id = ?
                """,
                (
                    status_value,
                    started_at,
                    finished_at,
                    evidence_refs,
                    step_id,
                ),
            )
            updated = connection.execute(
                "SELECT * FROM steps WHERE id = ?",
                (step_id,),
            ).fetchone()
        return self._row_to_record(updated)

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> StepRecord:
        schema = _json_load(row["expected_output_schema_json"], None)
        return StepRecord(
            id=row["id"],
            plan_id=row["plan_id"],
            action_id=row["action_id"],
            tool_name=row["tool_name"],
            args_json=_json_load(row["args_json"], {}),
            status=StepStatus(row["status"]),
            dependencies_json=_json_load(row["dependencies_json"], []),
            max_retries=row["max_retries"],
            expected_output_schema_json=schema,
            evidence_refs_json=_json_load(row["evidence_refs_json"], []),
            supersedes_step_id=row["supersedes_step_id"],
            started_at=_parse_timestamp(row["started_at"]),
            finished_at=_parse_timestamp(row["finished_at"]),
            created_at=_parse_timestamp(row["created_at"]),
        )


class ToolCallRepository(BaseAgentRepository):
    def create(
        self,
        run_id: str,
        step_id: str,
        action_id: str,
        tool_name: str,
        *,
        args_json: Mapping[str, Any] | None = None,
        arguments_snapshot_json: Mapping[str, Any] | None = None,
        status: ToolCallStatus | str = ToolCallStatus.PENDING,
        attempt: int = 1,
        idempotency_key: str | None = None,
        result_json: Mapping[str, Any] | None = None,
        error_json: Mapping[str, Any] | None = None,
        evidence_refs_json: list[str] | None = None,
        approval_id: str | None = None,
        actor_id: str = "local",
        tool_call_id: str | None = None,
        created_at: datetime | None = None,
    ) -> ToolCallRecord:
        args = dict(args_json or {})
        snapshot = dict(arguments_snapshot_json or args)
        key = idempotency_key or self.build_idempotency_key(
            tool_name,
            action_id,
            args,
        )
        identifier = _identifier("tool_call", tool_call_id)
        timestamp = _timestamp(created_at)
        with self.database.write() as connection:
            connection.execute(
                """
                INSERT INTO tool_calls (
                    id, run_id, step_id, action_id, tool_name, args_json,
                    arguments_snapshot_json, status, attempt, idempotency_key,
                    result_json, error_json, evidence_refs_json, approval_id,
                    actor_id, started_at, finished_at, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL,
                        NULL, ?)
                """,
                (
                    identifier,
                    run_id,
                    step_id,
                    action_id,
                    tool_name,
                    _json_dump(args),
                    _json_dump(snapshot),
                    _enum_value(status, ToolCallStatus),
                    attempt,
                    key,
                    _json_dump(dict(result_json)) if result_json is not None else None,
                    _json_dump(dict(error_json)) if error_json is not None else None,
                    _json_dump(list(evidence_refs_json or [])),
                    approval_id,
                    actor_id,
                    timestamp,
                ),
            )
        record = self.get(identifier)
        if record is None:
            raise RuntimeError("failed to create tool call")
        return record

    @staticmethod
    def build_idempotency_key(
        tool_name: str,
        action_id: str,
        args: Mapping[str, Any],
    ) -> str:
        canonical = json.dumps(
            dict(args),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        digest = hashlib.sha256(
            f"{tool_name}\0{action_id}\0{canonical}".encode("utf-8")
        )
        return digest.hexdigest()

    def get(self, tool_call_id: str) -> ToolCallRecord | None:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT * FROM tool_calls WHERE id = ?",
                (tool_call_id,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def list_by_run(self, run_id: str) -> list[ToolCallRecord]:
        with self.database.read() as connection:
            rows = connection.execute(
                """
                SELECT * FROM tool_calls
                WHERE run_id = ?
                ORDER BY created_at ASC, id ASC
                """,
                (run_id,),
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def list_by_step(self, step_id: str) -> list[ToolCallRecord]:
        with self.database.read() as connection:
            rows = connection.execute(
                """
                SELECT * FROM tool_calls
                WHERE step_id = ?
                ORDER BY attempt ASC, created_at ASC, id ASC
                """,
                (step_id,),
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def update(
        self,
        tool_call_id: str,
        *,
        status: ToolCallStatus | str | None = None,
        attempt: int | None = None,
        result_json: Mapping[str, Any] | None = None,
        error_json: Mapping[str, Any] | None = None,
        evidence_refs_json: list[str] | None = None,
        approval_id: str | None = None,
        started_at: datetime | None = None,
        finished_at: datetime | None = None,
    ) -> ToolCallRecord | None:
        updates: dict[str, Any] = {}
        if status is not None:
            updates["status"] = _enum_value(status, ToolCallStatus)
        if attempt is not None:
            if attempt < 1:
                raise ValueError("attempt must be positive")
            updates["attempt"] = attempt
        if result_json is not None:
            updates["result_json"] = _json_dump(dict(result_json))
        if error_json is not None:
            updates["error_json"] = _json_dump(dict(error_json))
        if evidence_refs_json is not None:
            updates["evidence_refs_json"] = _json_dump(list(evidence_refs_json))
        if approval_id is not None:
            updates["approval_id"] = approval_id
        if started_at is not None:
            updates["started_at"] = _timestamp(started_at)
        if finished_at is not None:
            updates["finished_at"] = _timestamp(finished_at)
        if not updates:
            return self.get(tool_call_id)
        assignments = ", ".join(f"{column} = ?" for column in updates)
        with self.database.write() as connection:
            cursor = connection.execute(
                f"UPDATE tool_calls SET {assignments} WHERE id = ?",
                (*updates.values(), tool_call_id),
            )
            if cursor.rowcount == 0:
                return None
            row = connection.execute(
                "SELECT * FROM tool_calls WHERE id = ?",
                (tool_call_id,),
            ).fetchone()
        return self._row_to_record(row)

    def find_by_idempotency_key(
        self,
        idempotency_key: str,
    ) -> ToolCallRecord | None:
        """Return the latest attempt for an idempotency key."""
        with self.database.read() as connection:
            row = connection.execute(
                """
                SELECT * FROM tool_calls
                WHERE idempotency_key = ?
                ORDER BY attempt DESC, created_at DESC, id DESC
                LIMIT 1
                """,
                (idempotency_key,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> ToolCallRecord:
        result = _json_load(row["result_json"], None)
        error = _json_load(row["error_json"], None)
        return ToolCallRecord(
            id=row["id"],
            run_id=row["run_id"],
            step_id=row["step_id"],
            action_id=row["action_id"],
            tool_name=row["tool_name"],
            args_json=_json_load(row["args_json"], {}),
            arguments_snapshot_json=_json_load(
                row["arguments_snapshot_json"],
                {},
            ),
            status=ToolCallStatus(row["status"]),
            attempt=row["attempt"],
            idempotency_key=row["idempotency_key"],
            result_json=result,
            error_json=error,
            evidence_refs_json=_json_load(row["evidence_refs_json"], []),
            approval_id=row["approval_id"],
            actor_id=row["actor_id"],
            started_at=_parse_timestamp(row["started_at"]),
            finished_at=_parse_timestamp(row["finished_at"]),
            created_at=_parse_timestamp(row["created_at"]),
        )


class ApprovalRepository(BaseAgentRepository):
    def create(
        self,
        run_id: str,
        tool_call_id: str,
        *,
        status: ApprovalStatus | str = ApprovalStatus.PENDING,
        actor_id: str = "local",
        decision_reason: str | None = None,
        approval_id: str | None = None,
        requested_at: datetime | None = None,
    ) -> ApprovalRecord:
        identifier = _identifier("approval", approval_id)
        timestamp = _timestamp(requested_at)
        with self.database.write() as connection:
            connection.execute(
                """
                INSERT INTO approvals (
                    id, run_id, tool_call_id, status, requested_at,
                    decided_at, actor_id, decision_reason
                )
                VALUES (?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                (
                    identifier,
                    run_id,
                    tool_call_id,
                    _enum_value(status, ApprovalStatus),
                    timestamp,
                    actor_id,
                    decision_reason,
                ),
            )
        record = self.get(identifier)
        if record is None:
            raise RuntimeError("failed to create approval")
        return record

    def get(self, approval_id: str) -> ApprovalRecord | None:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT * FROM approvals WHERE id = ?",
                (approval_id,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def list_by_run(self, run_id: str) -> list[ApprovalRecord]:
        with self.database.read() as connection:
            rows = connection.execute(
                """
                SELECT * FROM approvals
                WHERE run_id = ?
                ORDER BY requested_at ASC, id ASC
                """,
                (run_id,),
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def decide(
        self,
        approval_id: str,
        status: ApprovalStatus | str,
        *,
        actor_id: str = "local",
        decision_reason: str | None = None,
        decided_at: datetime | None = None,
    ) -> ApprovalRecord | None:
        status_value = ApprovalStatus(status)
        if status_value == ApprovalStatus.PENDING:
            raise ValueError("approval decision must be approved, rejected, or expired")
        timestamp = _timestamp(decided_at)
        with self.database.write() as connection:
            cursor = connection.execute(
                """
                UPDATE approvals
                SET status = ?, decided_at = ?, actor_id = ?, decision_reason = ?
                WHERE id = ? AND status = 'pending'
                """,
                (
                    status_value.value,
                    timestamp,
                    actor_id,
                    decision_reason,
                    approval_id,
                ),
            )
            if cursor.rowcount == 0:
                return None
            row = connection.execute(
                "SELECT * FROM approvals WHERE id = ?",
                (approval_id,),
            ).fetchone()
        return self._row_to_record(row)

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> ApprovalRecord:
        return ApprovalRecord(
            id=row["id"],
            run_id=row["run_id"],
            tool_call_id=row["tool_call_id"],
            status=ApprovalStatus(row["status"]),
            requested_at=_parse_timestamp(row["requested_at"]),
            decided_at=_parse_timestamp(row["decided_at"]),
            actor_id=row["actor_id"],
            decision_reason=row["decision_reason"],
        )


class CheckpointRepository(BaseAgentRepository):
    def create(
        self,
        run_id: str,
        status: RunStatus | str,
        mode: str,
        payload_json: Mapping[str, Any] | None = None,
        *,
        version: int | None = None,
        checkpoint_id: str | None = None,
        created_at: datetime | None = None,
    ) -> CheckpointRecord:
        identifier = _identifier("checkpoint", checkpoint_id)
        timestamp = _timestamp(created_at)
        with self.database.write() as connection:
            if version is None:
                row = connection.execute(
                    """
                    SELECT COALESCE(MAX(version), 0) + 1 AS next_version
                    FROM checkpoints
                    WHERE run_id = ?
                    """,
                    (run_id,),
                ).fetchone()
                version = int(row["next_version"])
            connection.execute(
                """
                INSERT INTO checkpoints (
                    id, run_id, version, status, mode,
                    payload_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    identifier,
                    run_id,
                    version,
                    _enum_value(status, RunStatus),
                    mode,
                    _json_dump(dict(payload_json or {})),
                    timestamp,
                ),
            )
        record = self.get(identifier)
        if record is None:
            raise RuntimeError("failed to create checkpoint")
        return record

    def get(self, checkpoint_id: str) -> CheckpointRecord | None:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT * FROM checkpoints WHERE id = ?",
                (checkpoint_id,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def get_latest(self, run_id: str) -> CheckpointRecord | None:
        with self.database.read() as connection:
            row = connection.execute(
                """
                SELECT * FROM checkpoints
                WHERE run_id = ?
                ORDER BY version DESC
                LIMIT 1
                """,
                (run_id,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def list_by_run(self, run_id: str) -> list[CheckpointRecord]:
        with self.database.read() as connection:
            rows = connection.execute(
                """
                SELECT * FROM checkpoints
                WHERE run_id = ?
                ORDER BY version ASC
                """,
                (run_id,),
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> CheckpointRecord:
        return CheckpointRecord(
            id=row["id"],
            run_id=row["run_id"],
            version=row["version"],
            status=RunStatus(row["status"]),
            mode=row["mode"],
            payload_json=_json_load(row["payload_json"], {}),
            created_at=_parse_timestamp(row["created_at"]),
        )


class EventRepository(BaseAgentRepository):
    def append(
        self,
        run_id: str,
        event_type: str,
        payload_json: Mapping[str, Any] | None = None,
        *,
        event_id: str | None = None,
        created_at: datetime | None = None,
    ) -> AgentEventRecord:
        with self.database.write() as connection:
            record = _insert_event(
                connection,
                run_id,
                event_type,
                payload_json,
                created_at=created_at,
            )
        return record

    def get(self, event_id: str) -> AgentEventRecord | None:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT * FROM agent_events WHERE id = ?",
                (event_id,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def list_after(
        self,
        run_id: str,
        after_seq: int = 0,
    ) -> list[AgentEventRecord]:
        with self.database.read() as connection:
            rows = connection.execute(
                """
                SELECT * FROM agent_events
                WHERE run_id = ? AND seq > ?
                ORDER BY seq ASC
                """,
                (run_id, after_seq),
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> AgentEventRecord:
        return AgentEventRecord(
            id=row["id"],
            run_id=row["run_id"],
            seq=row["seq"],
            event_type=row["event_type"],
            payload_json=_json_load(row["payload_json"], {}),
            created_at=_parse_timestamp(row["created_at"]),
        )


class EvidenceRepository(BaseAgentRepository):
    @staticmethod
    def _content_digest(excerpt: str, content_hash: str | None = None) -> str:
        return content_hash or hashlib.sha256(
            excerpt.encode("utf-8")
        ).hexdigest()

    def find_by_identity(
        self,
        source_type: str,
        content_hash: str,
        *,
        paper_id: str | None = None,
        chunk_id: str | None = None,
        page: int | None = None,
    ) -> EvidenceRecord | None:
        with self.database.read() as connection:
            row = connection.execute(
                """
                SELECT * FROM evidence
                WHERE source_type = ?
                  AND COALESCE(paper_id, '') = COALESCE(?, '')
                  AND COALESCE(chunk_id, '') = COALESCE(?, '')
                  AND COALESCE(page, -1) = COALESCE(?, -1)
                  AND content_hash = ?
                LIMIT 1
                """,
                (
                    source_type,
                    paper_id,
                    chunk_id,
                    page,
                    content_hash,
                ),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def append(
        self,
        run_id: str,
        source_type: str,
        excerpt: str,
        *,
        step_id: str | None = None,
        tool_call_id: str | None = None,
        paper_id: str | None = None,
        chunk_id: str | None = None,
        page: int | None = None,
        score: float | None = None,
        graph_path: list[str] | None = None,
        content_hash: str | None = None,
        evidence_id: str | None = None,
        created_at: datetime | None = None,
    ) -> EvidenceRecord:
        digest = self._content_digest(excerpt, content_hash)
        identifier = _identifier("evidence", evidence_id)
        timestamp = _timestamp(created_at)
        with self.database.write() as connection:
            row = connection.execute(
                """
                SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq
                FROM evidence
                WHERE run_id = ?
                """,
                (run_id,),
            ).fetchone()
            seq = int(row["next_seq"])
            connection.execute(
                """
                INSERT INTO evidence (
                    id, run_id, step_id, tool_call_id, source_type,
                    paper_id, chunk_id, page, excerpt, score, graph_path,
                    content_hash, seq, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    identifier,
                    run_id,
                    step_id,
                    tool_call_id,
                    source_type,
                    paper_id,
                    chunk_id,
                    page,
                    excerpt,
                    score,
                    _json_dump(graph_path) if graph_path is not None else None,
                    digest,
                    seq,
                    timestamp,
                ),
            )
        record = self.get(identifier)
        if record is None:
            raise RuntimeError("failed to append evidence")
        return record

    def append_or_get(
        self,
        run_id: str,
        source_type: str,
        excerpt: str,
        *,
        step_id: str | None = None,
        tool_call_id: str | None = None,
        paper_id: str | None = None,
        chunk_id: str | None = None,
        page: int | None = None,
        score: float | None = None,
        graph_path: list[str] | None = None,
        content_hash: str | None = None,
        created_at: datetime | None = None,
    ) -> tuple[EvidenceRecord, bool]:
        """Append evidence unless an identical immutable row already exists."""
        digest = self._content_digest(excerpt, content_hash)
        existing = self.find_by_identity(
            source_type,
            digest,
            paper_id=paper_id,
            chunk_id=chunk_id,
            page=page,
        )
        if existing is not None:
            return existing, False
        try:
            record = self.append(
                run_id,
                source_type,
                excerpt,
                step_id=step_id,
                tool_call_id=tool_call_id,
                paper_id=paper_id,
                chunk_id=chunk_id,
                page=page,
                score=score,
                graph_path=graph_path,
                content_hash=digest,
                created_at=created_at,
            )
        except sqlite3.IntegrityError:
            existing = self.find_by_identity(
                source_type,
                digest,
                paper_id=paper_id,
                chunk_id=chunk_id,
                page=page,
            )
            if existing is None:
                raise
            return existing, False
        return record, True

    def get(self, evidence_id: str) -> EvidenceRecord | None:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT * FROM evidence WHERE id = ?",
                (evidence_id,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def list_by_run(self, run_id: str) -> list[EvidenceRecord]:
        with self.database.read() as connection:
            rows = connection.execute(
                """
                SELECT * FROM evidence
                WHERE run_id = ?
                ORDER BY seq ASC
                """,
                (run_id,),
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> EvidenceRecord:
        graph_path = _json_load(row["graph_path"], None)
        return EvidenceRecord(
            id=row["id"],
            run_id=row["run_id"],
            step_id=row["step_id"],
            tool_call_id=row["tool_call_id"],
            source_type=row["source_type"],
            paper_id=row["paper_id"],
            chunk_id=row["chunk_id"],
            page=row["page"],
            excerpt=row["excerpt"],
            score=row["score"],
            graph_path=graph_path,
            content_hash=row["content_hash"],
            seq=row["seq"],
            created_at=_parse_timestamp(row["created_at"]),
        )


class MemoryVersionRepository(BaseAgentRepository):
    def commit(
        self,
        scope_type: MemoryScopeType | str,
        scope_id: str,
        snapshot_json: Mapping[str, Any] | None = None,
        source_refs_json: list[str] | None = None,
        *,
        version: int | None = None,
        memory_version_id: str | None = None,
        created_at: datetime | None = None,
    ) -> MemoryVersionRecord:
        scope = MemoryScopeType(scope_type)
        identifier = _identifier("memory", memory_version_id)
        timestamp = _timestamp(created_at)
        with self.database.write() as connection:
            if version is None:
                row = connection.execute(
                    """
                    SELECT COALESCE(MAX(version), 0) + 1 AS next_version
                    FROM memory_versions
                    WHERE scope_type = ? AND scope_id = ?
                    """,
                    (scope.value, scope_id),
                ).fetchone()
                version = int(row["next_version"])
            connection.execute(
                """
                INSERT INTO memory_versions (
                    id, scope_type, scope_id, version, snapshot_json,
                    source_refs_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    identifier,
                    scope.value,
                    scope_id,
                    version,
                    _json_dump(dict(snapshot_json or {})),
                    _json_dump(list(source_refs_json or [])),
                    timestamp,
                ),
            )
        record = self.get(identifier)
        if record is None:
            raise RuntimeError("failed to commit memory version")
        return record

    def get(self, memory_version_id: str) -> MemoryVersionRecord | None:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT * FROM memory_versions WHERE id = ?",
                (memory_version_id,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def get_latest(
        self,
        scope_type: MemoryScopeType | str,
        scope_id: str,
    ) -> MemoryVersionRecord | None:
        scope = MemoryScopeType(scope_type)
        with self.database.read() as connection:
            row = connection.execute(
                """
                SELECT * FROM memory_versions
                WHERE scope_type = ? AND scope_id = ?
                ORDER BY version DESC
                LIMIT 1
                """,
                (scope.value, scope_id),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def list_versions(
        self,
        scope_type: MemoryScopeType | str,
        scope_id: str,
    ) -> list[MemoryVersionRecord]:
        scope = MemoryScopeType(scope_type)
        with self.database.read() as connection:
            rows = connection.execute(
                """
                SELECT * FROM memory_versions
                WHERE scope_type = ? AND scope_id = ?
                ORDER BY version ASC
                """,
                (scope.value, scope_id),
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> MemoryVersionRecord:
        return MemoryVersionRecord(
            id=row["id"],
            scope_type=MemoryScopeType(row["scope_type"]),
            scope_id=row["scope_id"],
            version=row["version"],
            snapshot_json=_json_load(row["snapshot_json"], {}),
            source_refs_json=_json_load(row["source_refs_json"], []),
            created_at=_parse_timestamp(row["created_at"]),
        )


class AgentStore:
    """Composite repository facade for the autonomous Agent database."""

    schema_version = 1

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.database = AgentDatabase(db_path)
        self.conversations = ConversationRepository(self.database)
        self.turns = TurnRepository(self.database)
        self.jobs = JobRepository(self.database)
        self.runs = RunRepository(self.database)
        self.plans = PlanRepository(self.database)
        self.steps = StepRepository(self.database)
        self.tool_calls = ToolCallRepository(self.database)
        self.approvals = ApprovalRepository(self.database)
        self.checkpoints = CheckpointRepository(self.database)
        self.events = EventRepository(self.database)
        self.evidence = EvidenceRepository(self.database)
        self.memory = MemoryVersionRepository(self.database)

    @property
    def db_path(self) -> Path:
        return self.database.db_path

    def init_schema(self) -> None:
        self.database.init_schema()


agent_store = AgentStore()

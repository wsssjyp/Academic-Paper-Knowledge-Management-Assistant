"""SQLite persistence for research profiles, threads, and messages."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import settings
from app.models.conversation import (
    MessageRecord,
    ThreadCreateRequest,
    ThreadRecord,
    ThreadUpdateRequest,
)
from app.models.profile import (
    ProfileFields,
    ProfileFieldsPatch,
    ProfileSuggestion,
    ResearchProfile,
)
from app.models.recommendation import RecommendationReport, RecommendationSource


PROFILE_LIST_FIELDS = (
    "research_directions",
    "resources",
    "data_constraints",
    "method_preferences",
    "fixed_papers",
)
PROFILE_DICT_FIELDS = ("custom_fields",)
PROFILE_FIELDS = PROFILE_LIST_FIELDS + PROFILE_DICT_FIELDS
MESSAGE_UPDATE_FIELDS = {
    "content",
    "status",
    "report",
    "sources",
    "memory",
    "rewritten_query",
    "error",
    "reply_to_message_id",
}
SUGGESTION_STATUSES = {"pending", "applied", "ignored"}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _timestamp(value: datetime | None = None) -> str:
    current = value or _utc_now()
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
    return json.dumps(value, ensure_ascii=False)


def _json_load(value: str | None, default: Any = None) -> Any:
    if value is None:
        return default
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


class ConversationStore:
    """File-backed SQLite data access layer for recommendation memory."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(
            db_path if db_path is not None else settings.recommendation_db_path
        ).resolve()

    def init_schema(self) -> None:
        """Create all tables, indexes, and cascade rules."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS research_profile (
                    id TEXT PRIMARY KEY,
                    user_id TEXT UNIQUE,
                    research_directions_json TEXT NOT NULL DEFAULT '[]',
                    resources_json TEXT NOT NULL DEFAULT '[]',
                    data_constraints_json TEXT NOT NULL DEFAULT '[]',
                    method_preferences_json TEXT NOT NULL DEFAULT '[]',
                    fixed_papers_json TEXT NOT NULL DEFAULT '[]',
                    custom_fields_json TEXT NOT NULL DEFAULT '{}',
                    field_sources_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS threads (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    summary TEXT NOT NULL DEFAULT '',
                    summary_updated_at TEXT,
                    thread_profile_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL
                        REFERENCES threads(id) ON DELETE CASCADE,
                    role TEXT NOT NULL
                        CHECK (role IN ('user', 'assistant', 'system')),
                    content TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL
                        CHECK (status IN ('pending', 'completed', 'failed')),
                    report_json TEXT,
                    sources_json TEXT NOT NULL DEFAULT '[]',
                    memory_json TEXT NOT NULL DEFAULT '{}',
                    rewritten_query TEXT,
                    error TEXT,
                    reply_to_message_id TEXT
                        REFERENCES messages(id) ON DELETE SET NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_messages_thread_created
                    ON messages(thread_id, created_at, id);

                CREATE UNIQUE INDEX IF NOT EXISTS
                    idx_messages_unique_assistant_reply
                    ON messages(reply_to_message_id)
                    WHERE role = 'assistant'
                      AND reply_to_message_id IS NOT NULL;

                CREATE TABLE IF NOT EXISTS profile_suggestions (
                    id TEXT PRIMARY KEY,
                    field_key TEXT NOT NULL,
                    value_json TEXT NOT NULL,
                    source_thread_id TEXT
                        REFERENCES threads(id) ON DELETE SET NULL,
                    source_message_id TEXT
                        REFERENCES messages(id) ON DELETE SET NULL,
                    status TEXT NOT NULL
                        CHECK (status IN ('pending', 'applied', 'ignored')),
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_suggestions_status_created
                    ON profile_suggestions(status, created_at);
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    # -- Global research profile ---------------------------------------------

    def get_profile(self, user_id: str | None = None) -> ResearchProfile:
        """Return the global profile, creating its default row when absent."""
        profile_id = "default" if user_id is None else user_id
        with self._write() as connection:
            row = self._ensure_profile(connection, profile_id, user_id)
        return self._row_to_profile(row)

    def create_default_profile(self, user_id: str | None = None) -> ResearchProfile:
        """Create and return the default profile row."""
        return self.get_profile(user_id=user_id)

    def update_profile(
        self,
        fields: ProfileFieldsPatch | Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> ResearchProfile:
        """Update profile fields and mark the changed fields as manual."""
        updates = self._extract_updates(fields, kwargs)
        with self._write() as connection:
            row = self._ensure_profile(connection, "default", None)
            profile = self._row_to_profile(row)
            profile_data = profile.model_dump(mode="json")
            sources = dict(profile.field_sources)
            for key, value in updates.items():
                if key not in PROFILE_FIELDS:
                    continue
                profile_data[key] = self._normalize_profile_value(key, value)
                sources[key] = "manual"
            updated_at = _timestamp()
            connection.execute(
                """
                UPDATE research_profile
                SET research_directions_json = ?,
                    resources_json = ?,
                    data_constraints_json = ?,
                    method_preferences_json = ?,
                    fixed_papers_json = ?,
                    custom_fields_json = ?,
                    field_sources_json = ?,
                    updated_at = ?
                WHERE id = 'default'
                """,
                (
                    _json_dump(profile_data["research_directions"]),
                    _json_dump(profile_data["resources"]),
                    _json_dump(profile_data["data_constraints"]),
                    _json_dump(profile_data["method_preferences"]),
                    _json_dump(profile_data["fixed_papers"]),
                    _json_dump(profile_data["custom_fields"]),
                    _json_dump(sources),
                    updated_at,
                ),
            )
            row = connection.execute(
                "SELECT * FROM research_profile WHERE id = 'default'"
            ).fetchone()
        return self._row_to_profile(row)

    def reset_profile(self) -> ResearchProfile:
        """Reset the global profile to empty values and empty field sources."""
        updated_at = _timestamp()
        with self._write() as connection:
            connection.execute(
                """
                INSERT INTO research_profile (
                    id, user_id,
                    research_directions_json, resources_json,
                    data_constraints_json, method_preferences_json,
                    fixed_papers_json, custom_fields_json,
                    field_sources_json, updated_at
                )
                VALUES ('default', NULL, '[]', '[]', '[]', '[]', '[]', '{}', '{}', ?)
                ON CONFLICT(id) DO UPDATE SET
                    research_directions_json = '[]',
                    resources_json = '[]',
                    data_constraints_json = '[]',
                    method_preferences_json = '[]',
                    fixed_papers_json = '[]',
                    custom_fields_json = '{}',
                    field_sources_json = '{}',
                    updated_at = excluded.updated_at
                """,
                (updated_at,),
            )
            row = connection.execute(
                "SELECT * FROM research_profile WHERE id = 'default'"
            ).fetchone()
        return self._row_to_profile(row)

    def _ensure_profile(
        self,
        connection: sqlite3.Connection,
        profile_id: str,
        user_id: str | None,
    ) -> sqlite3.Row:
        connection.execute(
            """
            INSERT OR IGNORE INTO research_profile (
                id, user_id,
                research_directions_json, resources_json,
                data_constraints_json, method_preferences_json,
                fixed_papers_json, custom_fields_json,
                field_sources_json, updated_at
            )
            VALUES (?, ?, '[]', '[]', '[]', '[]', '[]', '{}', '{}', ?)
            """,
            (profile_id, user_id, _timestamp()),
        )
        row = connection.execute(
            "SELECT * FROM research_profile WHERE id = ?",
            (profile_id,),
        ).fetchone()
        if row is None:
            raise RuntimeError("failed to create research profile")
        return row

    @staticmethod
    def _row_to_profile(row: sqlite3.Row) -> ResearchProfile:
        return ResearchProfile(
            id=row["id"],
            user_id=row["user_id"],
            research_directions=_json_load(row["research_directions_json"], []),
            resources=_json_load(row["resources_json"], []),
            data_constraints=_json_load(row["data_constraints_json"], []),
            method_preferences=_json_load(
                row["method_preferences_json"],
                [],
            ),
            fixed_papers=_json_load(row["fixed_papers_json"], []),
            custom_fields=_json_load(row["custom_fields_json"], {}),
            field_sources=_json_load(row["field_sources_json"], {}),
            updated_at=_parse_timestamp(row["updated_at"]),
        )

    # -- Threads --------------------------------------------------------------

    def create_thread(
        self,
        title: str | ThreadCreateRequest | None = None,
        thread_profile: ProfileFields | Mapping[str, Any] | None = None,
        *,
        thread_id: str | None = None,
    ) -> ThreadRecord:
        """Create a recommendation thread."""
        if isinstance(title, ThreadCreateRequest):
            request = title
            title = request.title
            thread_profile = request.thread_profile
        profile = self._coerce_profile(thread_profile)
        identifier = thread_id or uuid.uuid4().hex
        now = _timestamp()
        with self._write() as connection:
            connection.execute(
                """
                INSERT INTO threads (
                    id, title, summary, summary_updated_at,
                    thread_profile_json, created_at, updated_at
                )
                VALUES (?, ?, '', NULL, ?, ?, ?)
                """,
                (
                    identifier,
                    title or "新会话",
                    _json_dump(profile),
                    now,
                    now,
                ),
            )
        return self.get_thread(identifier)

    def list_threads(self) -> list[ThreadRecord]:
        """List threads by most recently updated first."""
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT t.*, COUNT(m.id) AS message_count
                FROM threads AS t
                LEFT JOIN messages AS m ON m.thread_id = t.id
                GROUP BY t.id
                ORDER BY t.updated_at DESC, t.created_at DESC, t.id DESC
                """
            ).fetchall()
        return [self._row_to_thread(row) for row in rows]

    def get_thread(self, thread_id: str) -> ThreadRecord | None:
        """Return a thread and its message count."""
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT t.*, COUNT(m.id) AS message_count
                FROM threads AS t
                LEFT JOIN messages AS m ON m.thread_id = t.id
                WHERE t.id = ?
                GROUP BY t.id
                """,
                (thread_id,),
            ).fetchone()
        return self._row_to_thread(row) if row is not None else None

    def update_thread(
        self,
        thread_id: str,
        updates: ThreadUpdateRequest | Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> ThreadRecord | None:
        """Partially update thread metadata or its local profile."""
        changes = self._extract_updates(updates, kwargs)
        with self._write() as connection:
            row = connection.execute(
                "SELECT * FROM threads WHERE id = ?",
                (thread_id,),
            ).fetchone()
            if row is None:
                return None

            title = changes.get("title", row["title"])
            summary = changes.get("summary", row["summary"])
            summary_updated_at = changes.get(
                "summary_updated_at",
                row["summary_updated_at"],
            )
            if isinstance(summary_updated_at, datetime):
                summary_updated_at = _timestamp(summary_updated_at)

            profile = self._row_to_thread(row).thread_profile
            if "thread_profile" in changes:
                profile = self._merge_profile(profile, changes["thread_profile"])

            connection.execute(
                """
                UPDATE threads
                SET title = ?,
                    summary = ?,
                    summary_updated_at = ?,
                    thread_profile_json = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    title,
                    summary,
                    summary_updated_at,
                    _json_dump(profile),
                    _timestamp(),
                    thread_id,
                ),
            )
        return self.get_thread(thread_id)

    def delete_thread(self, thread_id: str) -> bool:
        """Delete a thread and cascade its messages."""
        with self._write() as connection:
            cursor = connection.execute(
                "DELETE FROM threads WHERE id = ?",
                (thread_id,),
            )
        return cursor.rowcount > 0

    @staticmethod
    def _row_to_thread(row: sqlite3.Row) -> ThreadRecord:
        profile_data = _json_load(row["thread_profile_json"], {})
        return ThreadRecord(
            id=row["id"],
            title=row["title"],
            summary=row["summary"],
            summary_updated_at=_parse_timestamp(row["summary_updated_at"]),
            thread_profile=ProfileFields.model_validate(profile_data),
            created_at=_parse_timestamp(row["created_at"]),
            updated_at=_parse_timestamp(row["updated_at"]),
            message_count=row["message_count"] if "message_count" in row.keys() else 0,
        )

    # -- Messages -------------------------------------------------------------

    def create_message(
        self,
        thread_id: str,
        role: str,
        content: str = "",
        status: str = "pending",
        report: RecommendationReport | Mapping[str, Any] | None = None,
        sources: list[RecommendationSource | Mapping[str, Any]] | None = None,
        memory: Mapping[str, Any] | None = None,
        rewritten_query: str | None = None,
        error: str | None = None,
        reply_to_message_id: str | None = None,
        *,
        message_id: str | None = None,
        created_at: datetime | None = None,
    ) -> MessageRecord:
        """Persist a message and touch its thread timestamp."""
        identifier = message_id or uuid.uuid4().hex
        created_at_value = _timestamp(created_at)
        serialized_sources = [
            source.model_dump(mode="json")
            if isinstance(source, RecommendationSource)
            else dict(source)
            for source in (sources or [])
        ]
        serialized_report = (
            report.model_dump(mode="json")
            if isinstance(report, RecommendationReport)
            else report
        )
        with self._write() as connection:
            thread = connection.execute(
                "SELECT id FROM threads WHERE id = ?",
                (thread_id,),
            ).fetchone()
            if thread is None:
                raise ValueError(f"thread not found: {thread_id}")

            if reply_to_message_id is not None:
                self._validate_reply_target(
                    connection,
                    thread_id,
                    role,
                    reply_to_message_id,
                )

            connection.execute(
                """
                INSERT INTO messages (
                    id, thread_id, role, content, status,
                    report_json, sources_json, memory_json,
                    rewritten_query, error, reply_to_message_id, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    identifier,
                    thread_id,
                    role,
                    content,
                    status,
                    _json_dump(serialized_report)
                    if serialized_report is not None
                    else None,
                    _json_dump(serialized_sources),
                    _json_dump(dict(memory or {})),
                    rewritten_query,
                    error,
                    reply_to_message_id,
                    created_at_value,
                ),
            )
            connection.execute(
                "UPDATE threads SET updated_at = ? WHERE id = ?",
                (created_at_value, thread_id),
            )
        message = self.get_message(identifier)
        if message is None:
            raise RuntimeError("failed to create message")
        return message

    def get_message(self, message_id: str) -> MessageRecord | None:
        """Return one message by id."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM messages WHERE id = ?",
                (message_id,),
            ).fetchone()
        return self._row_to_message(row) if row is not None else None

    def update_message(
        self,
        message_id: str,
        updates: Mapping[str, Any] | MessageRecord | None = None,
        **kwargs: Any,
    ) -> MessageRecord | None:
        """Update mutable message fields."""
        changes = self._extract_updates(updates, kwargs)
        allowed = {
            key: value
            for key, value in changes.items()
            if key in MESSAGE_UPDATE_FIELDS
        }
        with self._write() as connection:
            row = connection.execute(
                "SELECT * FROM messages WHERE id = ?",
                (message_id,),
            ).fetchone()
            if row is None:
                return None
            if not allowed:
                return self._row_to_message(row)

            values: dict[str, Any] = {}
            if "content" in allowed:
                values["content"] = allowed["content"]
            if "status" in allowed:
                values["status"] = allowed["status"]
            if "report" in allowed:
                report = allowed["report"]
                if hasattr(report, "model_dump"):
                    report = report.model_dump(mode="json")
                values["report_json"] = (
                    _json_dump(report) if report is not None else None
                )
            if "sources" in allowed:
                sources = allowed["sources"] or []
                values["sources_json"] = _json_dump(
                    [
                        source.model_dump(mode="json")
                        if hasattr(source, "model_dump")
                        else dict(source)
                        for source in sources
                    ]
                )
            if "memory" in allowed:
                values["memory_json"] = _json_dump(
                    dict(allowed["memory"] or {})
                )
            if "rewritten_query" in allowed:
                values["rewritten_query"] = allowed["rewritten_query"]
            if "error" in allowed:
                values["error"] = allowed["error"]
            if "reply_to_message_id" in allowed:
                reply_to = allowed["reply_to_message_id"]
                if reply_to is not None:
                    self._validate_reply_target(
                        connection,
                        row["thread_id"],
                        row["role"],
                        reply_to,
                    )
                values["reply_to_message_id"] = reply_to

            assignments = ", ".join(f"{column} = ?" for column in values)
            connection.execute(
                f"UPDATE messages SET {assignments} WHERE id = ?",
                (*values.values(), message_id),
            )
            connection.execute(
                "UPDATE threads SET updated_at = ? WHERE id = ?",
                (_timestamp(), row["thread_id"]),
            )
            updated = connection.execute(
                "SELECT * FROM messages WHERE id = ?",
                (message_id,),
            ).fetchone()
        return self._row_to_message(updated)

    def list_recent_messages(
        self,
        thread_id: str,
        *,
        exclude_message_id: str | None = None,
        round_limit: int | None = None,
    ) -> list[MessageRecord]:
        """Return recent messages in chronological order."""
        if round_limit is not None and round_limit < 0:
            raise ValueError("round_limit must be non-negative")
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM messages
                WHERE thread_id = ?
                ORDER BY created_at ASC, rowid ASC
                """,
                (thread_id,),
            ).fetchall()
        messages = [
            self._row_to_message(row)
            for row in rows
            if row["id"] != exclude_message_id
        ]
        if round_limit is None:
            return messages
        if round_limit == 0:
            return []
        user_indexes = [
            index
            for index, message in enumerate(messages)
            if message.role == "user"
        ]
        if not user_indexes:
            return messages[-round_limit:]
        start = user_indexes[-round_limit] if len(user_indexes) >= round_limit else 0
        return messages[start:]

    def get_assistant_reply(
        self,
        user_message_id: str,
    ) -> MessageRecord | None:
        """Return the unique assistant reply for a user message."""
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM messages
                WHERE reply_to_message_id = ? AND role = 'assistant'
                LIMIT 1
                """,
                (user_message_id,),
            ).fetchone()
        return self._row_to_message(row) if row is not None else None

    def count_completed_user_messages(self, thread_id: str) -> int:
        """Count completed user messages in a thread."""
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*) AS count
                FROM messages
                WHERE thread_id = ? AND role = 'user' AND status = 'completed'
                """,
                (thread_id,),
            ).fetchone()
        return int(row["count"])

    @staticmethod
    def _validate_reply_target(
        connection: sqlite3.Connection,
        thread_id: str,
        role: str,
        reply_to_message_id: str,
    ) -> None:
        target = connection.execute(
            "SELECT thread_id, role FROM messages WHERE id = ?",
            (reply_to_message_id,),
        ).fetchone()
        if target is None:
            raise ValueError(f"reply target not found: {reply_to_message_id}")
        if target["thread_id"] != thread_id:
            raise ValueError("reply target belongs to a different thread")
        if role == "assistant" and target["role"] != "user":
            raise ValueError("assistant replies must target a user message")

    @staticmethod
    def _row_to_message(row: sqlite3.Row) -> MessageRecord:
        report_data = _json_load(row["report_json"], None)
        source_data = _json_load(row["sources_json"], [])
        return MessageRecord(
            id=row["id"],
            thread_id=row["thread_id"],
            role=row["role"],
            content=row["content"],
            status=row["status"],
            report=(
                RecommendationReport.model_validate(report_data)
                if report_data is not None
                else None
            ),
            sources=[
                RecommendationSource.model_validate(source)
                for source in source_data
            ],
            memory=_json_load(row["memory_json"], {}),
            rewritten_query=row["rewritten_query"],
            error=row["error"],
            reply_to_message_id=row["reply_to_message_id"],
            created_at=_parse_timestamp(row["created_at"]),
        )

    # -- Profile suggestions --------------------------------------------------

    def create_profile_suggestion(
        self,
        field_key: str | ProfileSuggestion,
        value: Any = None,
        source_thread_id: str | None = None,
        source_message_id: str | None = None,
        status: str = "pending",
        *,
        suggestion_id: str | None = None,
        created_at: datetime | None = None,
    ) -> ProfileSuggestion:
        """Persist a pending profile-field suggestion."""
        if isinstance(field_key, ProfileSuggestion):
            suggestion = field_key
            field_key = suggestion.field_key
            value = suggestion.value
            source_thread_id = suggestion.source_thread_id
            source_message_id = suggestion.source_message_id
            status = suggestion.status
            suggestion_id = suggestion.id
            created_at = suggestion.created_at
        if status not in SUGGESTION_STATUSES:
            raise ValueError(f"invalid suggestion status: {status}")
        identifier = suggestion_id or uuid.uuid4().hex
        created_at_value = _timestamp(created_at)
        with self._write() as connection:
            connection.execute(
                """
                INSERT INTO profile_suggestions (
                    id, field_key, value_json, source_thread_id,
                    source_message_id, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    identifier,
                    field_key,
                    _json_dump(value),
                    source_thread_id,
                    source_message_id,
                    status,
                    created_at_value,
                ),
            )
        suggestion = self.get_profile_suggestion(identifier)
        if suggestion is None:
            raise RuntimeError("failed to create profile suggestion")
        return suggestion

    def list_profile_suggestions(
        self,
        status: str | None = "pending",
    ) -> list[ProfileSuggestion]:
        """List suggestions, newest first."""
        with self._connect() as connection:
            if status is None:
                rows = connection.execute(
                    """
                    SELECT * FROM profile_suggestions
                    ORDER BY created_at DESC, id DESC
                    """
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT * FROM profile_suggestions
                    WHERE status = ?
                    ORDER BY created_at DESC, id DESC
                    """,
                    (status,),
                ).fetchall()
        return [self._row_to_suggestion(row) for row in rows]

    def get_profile_suggestion(
        self,
        suggestion_id: str,
    ) -> ProfileSuggestion | None:
        """Return one profile suggestion by id."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM profile_suggestions WHERE id = ?",
                (suggestion_id,),
            ).fetchone()
        return self._row_to_suggestion(row) if row is not None else None

    def update_profile_suggestion_status(
        self,
        suggestion_id: str,
        status: str,
    ) -> ProfileSuggestion | None:
        """Update a suggestion status without applying its value."""
        if status not in SUGGESTION_STATUSES:
            raise ValueError(f"invalid suggestion status: {status}")
        with self._write() as connection:
            cursor = connection.execute(
                """
                UPDATE profile_suggestions
                SET status = ?
                WHERE id = ?
                """,
                (status, suggestion_id),
            )
            if cursor.rowcount == 0:
                return None
            row = connection.execute(
                "SELECT * FROM profile_suggestions WHERE id = ?",
                (suggestion_id,),
            ).fetchone()
        return self._row_to_suggestion(row)

    def apply_profile_suggestion(
        self,
        suggestion_id: str,
    ) -> ProfileSuggestion | None:
        """Apply a pending suggestion while preserving manual values."""
        with self._write() as connection:
            suggestion_row = connection.execute(
                "SELECT * FROM profile_suggestions WHERE id = ?",
                (suggestion_id,),
            ).fetchone()
            if suggestion_row is None:
                return None
            suggestion = self._row_to_suggestion(suggestion_row)
            if suggestion.status == "applied":
                return suggestion
            if suggestion.status == "ignored":
                raise ValueError("ignored suggestions cannot be applied")

            profile_row = self._ensure_profile(connection, "default", None)
            profile = self._row_to_profile(profile_row)
            profile_data = profile.model_dump(mode="json")
            sources = dict(profile.field_sources)
            field_name, automatic_value = self._suggestion_update(suggestion)
            current_value = profile_data.get(field_name)
            current_source = sources.get(field_name, "")
            merged_value, merged_source = self._merge_automatic_value(
                field_name,
                current_value,
                automatic_value,
                current_source,
            )
            profile_data[field_name] = merged_value
            sources[field_name] = merged_source

            connection.execute(
                """
                UPDATE research_profile
                SET research_directions_json = ?,
                    resources_json = ?,
                    data_constraints_json = ?,
                    method_preferences_json = ?,
                    fixed_papers_json = ?,
                    custom_fields_json = ?,
                    field_sources_json = ?,
                    updated_at = ?
                WHERE id = 'default'
                """,
                (
                    _json_dump(profile_data["research_directions"]),
                    _json_dump(profile_data["resources"]),
                    _json_dump(profile_data["data_constraints"]),
                    _json_dump(profile_data["method_preferences"]),
                    _json_dump(profile_data["fixed_papers"]),
                    _json_dump(profile_data["custom_fields"]),
                    _json_dump(sources),
                    _timestamp(),
                ),
            )
            connection.execute(
                """
                UPDATE profile_suggestions
                SET status = 'applied'
                WHERE id = ?
                """,
                (suggestion_id,),
            )
            updated_row = connection.execute(
                "SELECT * FROM profile_suggestions WHERE id = ?",
                (suggestion_id,),
            ).fetchone()
        return self._row_to_suggestion(updated_row)

    def apply_suggestion(
        self,
        suggestion_id: str,
    ) -> ProfileSuggestion | None:
        """Compatibility alias for applying a profile suggestion."""
        return self.apply_profile_suggestion(suggestion_id)

    def ignore_profile_suggestion(
        self,
        suggestion_id: str,
    ) -> ProfileSuggestion | None:
        """Mark a suggestion as ignored."""
        return self.update_profile_suggestion_status(
            suggestion_id,
            "ignored",
        )

    def ignore_suggestion(
        self,
        suggestion_id: str,
    ) -> ProfileSuggestion | None:
        """Compatibility alias for ignoring a profile suggestion."""
        return self.ignore_profile_suggestion(suggestion_id)

    @staticmethod
    def _row_to_suggestion(row: sqlite3.Row) -> ProfileSuggestion:
        return ProfileSuggestion(
            id=row["id"],
            field_key=row["field_key"],
            value=_json_load(row["value_json"]),
            source_thread_id=row["source_thread_id"],
            source_message_id=row["source_message_id"],
            status=row["status"],
            created_at=_parse_timestamp(row["created_at"]),
        )

    @staticmethod
    def _suggestion_update(
        suggestion: ProfileSuggestion,
    ) -> tuple[str, Any]:
        field_key = suggestion.field_key
        if field_key in PROFILE_FIELDS:
            return field_key, suggestion.value
        prefix = "custom_fields."
        if field_key.startswith(prefix):
            custom_key = field_key[len(prefix):]
            if not custom_key:
                raise ValueError("custom suggestion field key is empty")
            return "custom_fields", {custom_key: suggestion.value}
        raise ValueError(f"unsupported profile suggestion field: {field_key}")

    @classmethod
    def _merge_automatic_value(
        cls,
        field_name: str,
        current_value: Any,
        automatic_value: Any,
        current_source: str,
    ) -> tuple[Any, str]:
        was_manual = "manual" in {
            source.strip()
            for source in current_source.split("+")
            if source.strip()
        }
        if field_name in PROFILE_LIST_FIELDS:
            current_items = cls._string_list(current_value)
            automatic_items = cls._string_list(automatic_value)
            merged = list(current_items)
            for item in automatic_items:
                if item not in merged:
                    merged.append(item)
            return merged, "manual+auto" if was_manual else "auto"
        if field_name in PROFILE_DICT_FIELDS:
            current_items = (
                dict(current_value)
                if isinstance(current_value, dict)
                else {}
            )
            automatic_items = (
                dict(automatic_value)
                if isinstance(automatic_value, dict)
                else {}
            )
            merged = dict(current_items)
            for key, value in automatic_items.items():
                if key not in merged:
                    merged[key] = value
            return merged, "manual+auto" if was_manual else "auto"
        return (
            current_value if was_manual else automatic_value,
            "manual+auto" if was_manual else "auto",
        )

    @staticmethod
    def _string_list(value: Any) -> list[str]:
        if isinstance(value, str):
            return [value]
        if not isinstance(value, list):
            return []
        return [item for item in value if isinstance(item, str)]

    # -- Helpers --------------------------------------------------------------

    @staticmethod
    def _extract_updates(
        value: Any,
        kwargs: Mapping[str, Any],
    ) -> dict[str, Any]:
        if value is None:
            updates: dict[str, Any] = {}
        elif isinstance(value, (ProfileFieldsPatch, ThreadUpdateRequest)):
            updates = value.model_dump(exclude_unset=True)
        elif isinstance(value, MessageRecord):
            updates = value.model_dump(exclude_unset=True)
        elif isinstance(value, Mapping):
            updates = dict(value)
        else:
            raise TypeError(f"unsupported update payload: {type(value).__name__}")
        updates.update(kwargs)
        return updates

    @classmethod
    def _coerce_profile(
        cls,
        value: ProfileFields | Mapping[str, Any] | None,
    ) -> ProfileFields:
        if value is None:
            return ProfileFields()
        if isinstance(value, ProfileFields):
            return value
        return ProfileFields.model_validate(value)

    @classmethod
    def _merge_profile(
        cls,
        current: ProfileFields,
        patch: ProfileFieldsPatch | Mapping[str, Any],
    ) -> ProfileFields:
        if isinstance(patch, ProfileFieldsPatch):
            changes = patch.model_dump(exclude_unset=True)
        elif isinstance(patch, ProfileFields):
            changes = patch.model_dump()
        elif isinstance(patch, Mapping):
            changes = dict(patch)
        else:
            raise TypeError("thread_profile must be a profile patch")
        data = current.model_dump()
        for key, value in changes.items():
            if key in PROFILE_FIELDS and value is not None:
                data[key] = cls._normalize_profile_value(key, value)
        return ProfileFields.model_validate(data)

    @staticmethod
    def _normalize_profile_value(field_name: str, value: Any) -> Any:
        if field_name in PROFILE_LIST_FIELDS:
            if isinstance(value, str):
                return [value]
            if not isinstance(value, list):
                raise TypeError(f"{field_name} must be a list")
            return [item for item in value if isinstance(item, str)]
        if field_name in PROFILE_DICT_FIELDS:
            if not isinstance(value, dict):
                raise TypeError(f"{field_name} must be a dictionary")
            return {
                str(key): str(item)
                for key, item in value.items()
            }
        return value


conversation_store = ConversationStore()

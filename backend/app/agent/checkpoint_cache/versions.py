"""Database-owned invalidation, including writes by unwrapped/older workers.

Installation is an explicit maintenance action, never application startup DDL.
The source tables' AFTER STATEMENT triggers advance revisions in the *same*
transaction as the native Saver's changes. Revision rows survive thread deletion.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import json

from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row

TABLES = ("checkpoints", "checkpoint_blobs", "checkpoint_writes")
FORMAT_VERSION = 1


@dataclass(frozen=True)
class Revision:
    generation: str
    revision: int
    epoch: str = ""


class PostgresCheckpointVersions:
    def __init__(self, connection: AsyncConnection):
        self.connection = connection
        self.schema: str | None = None
        self.identity = ""
        self._lock = asyncio.Lock()

    @classmethod
    async def connect(cls, dsn: str):
        connection = await AsyncConnection.connect(dsn, autocommit=True, row_factory=dict_row)
        return cls(connection)

    async def close(self):
        await self.connection.close()

    async def _resolve_tables(self):
        async with self.connection.cursor() as cursor:
            await cursor.execute("""
                SELECT c.relname, n.nspname FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE c.oid = ANY(ARRAY[to_regclass('checkpoints'),
                    to_regclass('checkpoint_blobs'), to_regclass('checkpoint_writes')])
                AND c.relkind = 'r'
            """)
            rows = await cursor.fetchall()
        if {row["relname"] for row in rows} != set(TABLES) or len({row["nspname"] for row in rows}) != 1:
            raise RuntimeError("Native checkpoint tables must exist in one resolved schema; run Saver.setup first")
        self.schema = rows[0]["nspname"]

    def table(self, name: str):
        if self.schema is None:
            raise RuntimeError("Checkpoint schema has not been resolved")
        return sql.Identifier(self.schema, name)

    async def ready(self) -> bool:
        """Read-only installation validation; errors connecting to PG propagate."""
        async with self._lock:
            await self._resolve_tables()
            async with self.connection.cursor() as cursor:
                await cursor.execute("""
                    SELECT to_regclass(%s) AS versions, to_regclass(%s) AS installation
                """, (self.table("checkpoint_cache_versions").as_string(self.connection),
                      self.table("checkpoint_cache_installation").as_string(self.connection)))
                row = await cursor.fetchone()
                if not row["versions"] or not row["installation"]:
                    return False
                await cursor.execute(sql.SQL("SELECT format_version, epoch FROM {} WHERE singleton").format(
                    self.table("checkpoint_cache_installation")))
                installation = await cursor.fetchone()
                if not installation or installation["format_version"] != FORMAT_VERSION:
                    return False
                await cursor.execute("""
                    SELECT c.relname, t.tgname, t.tgenabled, p.proname, pn.nspname AS function_schema
                    FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    JOIN pg_proc p ON p.oid = t.tgfoid
                    JOIN pg_namespace pn ON pn.oid = p.pronamespace
                    WHERE n.nspname = %s AND c.relname = ANY(%s) AND NOT t.tgisinternal
                """, (self.schema, list(TABLES)))
                installed = {(row["relname"], row["tgname"]): row for row in await cursor.fetchall()}
                for table in TABLES:
                    for operation in ("insert", "update", "delete", "truncate"):
                        trigger = installed.get((table, f"checkpoint_cache_{operation}"))
                        expected = "checkpoint_cache_truncate" if operation == "truncate" else "checkpoint_cache_bump"
                        if not trigger or trigger["tgenabled"] not in {"O", "A"} or trigger["proname"] != expected or trigger["function_schema"] != self.schema:
                            return False
                await cursor.execute("SELECT current_database() AS database, current_setting('session_replication_role') AS role")
                database = await cursor.fetchone()
                if database["role"] != "origin":
                    return False
            self.identity = hashlib.sha256(json.dumps([
                self.connection.info.host, self.connection.info.port, database["database"],
                self.schema, str(installation["epoch"]), FORMAT_VERSION,
            ]).encode()).hexdigest()
            return True

    async def read(self, thread_id: str, namespace: str) -> Revision:
        """Only the first read of an old namespace inserts a small baseline row."""
        async with self._lock:
            async with self.connection.cursor() as cursor:
                query = sql.SQL("""SELECT v.generation, v.revision, i.epoch FROM {} v
                    CROSS JOIN {} i WHERE v.thread_id=%s AND v.checkpoint_ns=%s AND i.singleton""").format(
                    self.table("checkpoint_cache_versions"), self.table("checkpoint_cache_installation"))
                await cursor.execute(query, (thread_id, namespace))
                row = await cursor.fetchone()
                if row is None:
                    await cursor.execute(sql.SQL("""
                        INSERT INTO {} (thread_id, checkpoint_ns) VALUES (%s, %s)
                        ON CONFLICT (thread_id, checkpoint_ns) DO NOTHING
                    """).format(self.table("checkpoint_cache_versions")), (thread_id, namespace))
                    await cursor.execute(query, (thread_id, namespace))
                    row = await cursor.fetchone()
                if row is None:
                    raise RuntimeError("Checkpoint cache installation metadata is missing")
                return Revision(str(row["generation"]), row["revision"], str(row["epoch"]))

    async def install(self):
        """Install atomically, blocking writers only during explicit maintenance."""
        async with self._lock:
            async with self.connection.transaction():
                async with self.connection.cursor() as cursor:
                    # Serialize installers before resolving/locking the native tables.
                    await cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended('checkpoint-cache:install:v1', 0))")
                    await self._resolve_tables()
                    await cursor.execute(sql.SQL("LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE").format(
                        sql.SQL(", ").join(self.table(name) for name in TABLES)))
                    await cursor.execute(sql.SQL("""
                        CREATE TABLE IF NOT EXISTS {} (
                            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
                            format_version integer NOT NULL,
                            epoch uuid NOT NULL DEFAULT gen_random_uuid()
                        )
                    """).format(self.table("checkpoint_cache_installation")))
                    await cursor.execute(sql.SQL("SELECT format_version FROM {} WHERE singleton").format(
                        self.table("checkpoint_cache_installation")))
                    previous = await cursor.fetchone()
                    if previous and previous["format_version"] != FORMAT_VERSION:
                        raise RuntimeError("Unsupported checkpoint cache installation version")
                    await cursor.execute(sql.SQL("""
                        CREATE TABLE IF NOT EXISTS {} (
                            thread_id text NOT NULL,
                            checkpoint_ns text NOT NULL,
                            generation uuid NOT NULL DEFAULT gen_random_uuid(),
                            revision bigint NOT NULL DEFAULT 0 CHECK (revision >= 0),
                            PRIMARY KEY (thread_id, checkpoint_ns)
                        )
                    """).format(self.table("checkpoint_cache_versions")))
                    await cursor.execute(sql.SQL("""
                        CREATE OR REPLACE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql AS $body$
                        BEGIN
                            IF TG_OP = 'INSERT' THEN
                                INSERT INTO {} AS versions (thread_id, checkpoint_ns, revision)
                                SELECT DISTINCT thread_id, checkpoint_ns, 1 FROM new_rows ORDER BY thread_id, checkpoint_ns
                                ON CONFLICT (thread_id, checkpoint_ns) DO UPDATE SET revision = versions.revision + 1;
                            ELSIF TG_OP = 'DELETE' THEN
                                INSERT INTO {} AS versions (thread_id, checkpoint_ns, revision)
                                SELECT DISTINCT thread_id, checkpoint_ns, 1 FROM old_rows ORDER BY thread_id, checkpoint_ns
                                ON CONFLICT (thread_id, checkpoint_ns) DO UPDATE SET revision = versions.revision + 1;
                            ELSE
                                INSERT INTO {} AS versions (thread_id, checkpoint_ns, revision)
                                SELECT thread_id, checkpoint_ns, 1 FROM (
                                    SELECT thread_id, checkpoint_ns FROM old_rows UNION SELECT thread_id, checkpoint_ns FROM new_rows
                                ) affected ORDER BY thread_id, checkpoint_ns
                                ON CONFLICT (thread_id, checkpoint_ns) DO UPDATE SET revision = versions.revision + 1;
                            END IF;
                            RETURN NULL;
                        END $body$
                    """).format(self.table("checkpoint_cache_bump"), *[self.table("checkpoint_cache_versions")] * 3))
                    await cursor.execute(sql.SQL("""
                        CREATE OR REPLACE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql AS $body$
                        BEGIN
                            UPDATE {} SET revision = revision + 1;
                            RETURN NULL;
                        END $body$
                    """).format(self.table("checkpoint_cache_truncate"), self.table("checkpoint_cache_versions")))
                    for table in TABLES:
                        for operation, transitions in (
                            ("INSERT", "NEW TABLE AS new_rows"),
                            ("UPDATE", "OLD TABLE AS old_rows NEW TABLE AS new_rows"),
                            ("DELETE", "OLD TABLE AS old_rows"),
                            ("TRUNCATE", ""),
                        ):
                            name = sql.Identifier(f"checkpoint_cache_{operation.lower()}")
                            await cursor.execute(sql.SQL("DROP TRIGGER IF EXISTS {} ON {}").format(name, self.table(table)))
                            await cursor.execute(sql.SQL("""
                                CREATE TRIGGER {} AFTER {} ON {} {} FOR EACH STATEMENT EXECUTE FUNCTION {}()
                            """).format(name, sql.SQL(operation), self.table(table),
                                sql.SQL("REFERENCING " + transitions) if transitions else sql.SQL(""),
                                self.table("checkpoint_cache_truncate" if operation == "TRUNCATE" else "checkpoint_cache_bump")))
                    # Reinstallation rotates the epoch: never reuse entries from a
                    # period when triggers might have been absent or disabled.
                    await cursor.execute(sql.SQL("""
                        INSERT INTO {} (singleton, format_version) VALUES (true, %s)
                        ON CONFLICT (singleton) DO UPDATE SET epoch=gen_random_uuid(), format_version=EXCLUDED.format_version
                    """).format(self.table("checkpoint_cache_installation")), (FORMAT_VERSION,))

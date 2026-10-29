"""Offline Qdrant-local/fencing tests. Real server checks require explicit opt-in."""
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4
import os
import re

import pytest
from qdrant_client import AsyncQdrantClient
from qdrant_client.http import models as qm

from app.agent.memory.index import (
    EmbeddingSpace, MemoryVectorIndex, MANIFEST_ID, lease_is_current,
    point_id, process_index_jobs, scope_filter,
)


async def embed(_text):
    return [1.0, 0.25]


def item(identity="a", **values):
    return {"id": identity, "revision": 1, "content": "Memory data", "user_id": "u",
            "project_id": "p", "scope": "project", "kind": "fact", "status": "active", **values}


def test_versioned_point_ids_never_alias_later_values():
    assert point_id("a", 1) == point_id("a", 1)
    assert point_id("a", 1) != point_id("a", 2)
    assert point_id("a", 1) != point_id("b", 1)


def test_embedding_spaces_isolate_model_endpoint_dimension_and_version():
    spaces = [EmbeddingSpace("model", 2, "url"), EmbeddingSpace("other", 2, "url"),
              EmbeddingSpace("model", 3, "url"), EmbeddingSpace("model", 2, "other"),
              EmbeddingSpace("model", 2, "url", version="memory-v2")]
    assert len({space.collection for space in spaces}) == 5
    assert all(space.collection.startswith("memory_v1_") for space in spaces)
    assert spaces[0].manifest["embedding_dimension"] == 2


def test_filters_always_include_owner_and_explicit_scope_branches():
    data = scope_filter("owner", "project").model_dump(exclude_none=True)
    assert data["must"][0]["key"] == "user_id"
    branches = data["must"][1]["should"]
    assert len(branches) == 2
    assert branches[0]["must"][1]["match"]["value"] == "preference"
    with pytest.raises(ValueError):
        scope_filter("", "p")


@pytest.mark.asyncio
async def test_qdrant_local_filters_exclude_other_users_projects_and_global_facts():
    client = AsyncQdrantClient(location=":memory:")
    index = MemoryVectorIndex(client=client, embedder=embed, model="test-model", dimension=2, endpoint="offline")
    try:
        for row in [item("project"), item("other-owner", user_id="other"),
                    item("other-project", project_id="other"),
                    item("preference", scope="global", project_id=None, kind="preference"),
                    item("bad-global", scope="global", project_id=None, kind="fact")]:
            await index.upsert(row)
        results = await index.search("u", "p", "question")
        assert {row["id"] for row in results} == {"project", "preference"}
        assert all(set(row) == {"id", "revision", "score"} for row in results)
        results = await index.search("u", None, "question")
        assert {row["id"] for row in results} == {"preference"}
    finally:
        await index.close()


@pytest.mark.asyncio
async def test_delete_of_old_revision_cannot_delete_later_explicit_restore():
    client = AsyncQdrantClient(location=":memory:")
    index = MemoryVectorIndex(client=client, embedder=embed, model="test", dimension=2, endpoint="offline")
    try:
        await index.upsert(item(revision=1))
        await index.upsert(item(revision=3))
        await index.delete(user_id="u", entry_id="a", revision=2)
        results = await index.search("u", "p", "question")
        assert [(row["id"], row["revision"]) for row in results] == [("a", 3)]
    finally:
        await index.close()


@pytest.mark.asyncio
async def test_manifest_mismatch_cannot_mix_embedding_spaces():
    client = AsyncQdrantClient(location=":memory:")
    index = MemoryVectorIndex(client=client, embedder=embed, model="test", dimension=2, endpoint="offline")
    try:
        space = await index.initialize()
        await client.upsert(collection_name=space.collection, points=[qm.PointStruct(
            id=MANIFEST_ID, vector=[1, 0], payload={"memory_manifest": {"embedding_model": "tampered"}})])
        fresh = MemoryVectorIndex(client=client, embedder=embed, model="test", dimension=2, endpoint="offline")
        with pytest.raises(RuntimeError, match="manifest mismatch"):
            await fresh.initialize(create=False)
    finally:
        await index.close()


@pytest.mark.asyncio
async def test_changed_embedding_dimensions_fail_before_any_vector_write():
    index = MemoryVectorIndex(embedder=embed, model="test", dimension=3, endpoint="offline")
    with pytest.raises(ValueError, match="dimension changed"):
        await index.embed("question")
    assert index._client is None


def test_lease_fence_rejects_expired_or_stolen_claim():
    now = datetime.now(timezone.utc)
    job = SimpleNamespace(status="working", lease_token="a", lease_until=now + timedelta(seconds=1))
    assert lease_is_current(job, "a", now)
    assert not lease_is_current(job, "b", now)
    assert not lease_is_current(job, "a", now + timedelta(seconds=2))
    job.status = "applied"
    assert not lease_is_current(job, "a", now)


class JobSession:
    def __init__(self, job):
        self.job = job

    async def scalars(self, _query):
        return [self.job]

    async def get(self, _model, _identity, **_kwargs):
        return self.job


def patch_sessions(monkeypatch, job):
    @asynccontextmanager
    async def scope():
        yield JobSession(job)
    monkeypatch.setattr("app.db.session_scope", scope)


def make_job(**values):
    return SimpleNamespace(**{"id": "j", "user_id": "u", "project_id": "p", "entry_id": "a", "revision": 1,
        "operation": "upsert", "status": "pending", "attempts": 0, "lease_token": None, "lease_until": None,
        "updated_at": None, "error": None, **values})


@pytest.mark.asyncio
async def test_late_revision_job_is_acknowledged_without_overwriting_current_vector(monkeypatch):
    job = make_job()
    patch_sessions(monkeypatch, job)
    class Service:
        async def candidates(self, *_args, **_kwargs):
            return [item(revision=2)]
    class Index:
        async def embed(self, _text):
            pytest.fail("A superseded revision must not be embedded")
    assert await process_index_jobs(service=Service(), index=Index()) == 1
    assert job.status == "applied"


@pytest.mark.asyncio
async def test_revision_changed_during_embedding_never_sends_old_upsert(monkeypatch):
    job = make_job()
    patch_sessions(monkeypatch, job)
    state = {"revision": 1}
    class Service:
        async def candidates(self, *_args, **_kwargs):
            return [item(revision=state["revision"])]
    class Index:
        async def embed(self, _text):
            state["revision"] = 2
            return [1, 0]
        async def upsert(self, *_args, **_kwargs):
            pytest.fail("Cannot index an entry changed while embedding")
    await process_index_jobs(service=Service(), index=Index())
    assert job.status == "applied"


@pytest.mark.asyncio
async def test_stolen_worker_lease_cannot_acknowledge_another_worker(monkeypatch):
    job = make_job()
    patch_sessions(monkeypatch, job)
    class Service:
        async def candidates(self, *_args, **_kwargs):
            return [item()]
    class Index:
        async def embed(self, _text):
            job.lease_token = "new-worker"
            return [1, 0]
        async def upsert(self, *_args, **_kwargs):
            pytest.fail("Lease lost before vector write")
    await process_index_jobs(service=Service(), index=Index())
    assert job.status == "working"
    assert job.lease_token == "new-worker"


@pytest.mark.asyncio
async def test_index_failure_records_bounded_retry_and_no_business_side_effect(monkeypatch):
    job = make_job()
    patch_sessions(monkeypatch, job)
    class Service:
        async def candidates(self, *_args, **_kwargs):
            return [item()]
    class Index:
        async def embed(self, _text):
            raise ConnectionError("offline")
    await process_index_jobs(service=Service(), index=Index())
    assert job.status == "retry_pending"
    assert job.attempts == 1
    assert job.lease_token is None
    assert job.next_attempt_at > datetime.now(timezone.utc)


@pytest.mark.asyncio
async def test_fifth_failed_index_attempt_requires_manual_retry(monkeypatch):
    job = make_job(attempts=4)
    patch_sessions(monkeypatch, job)
    class Service:
        async def candidates(self, *_args, **_kwargs):
            return [item()]
    class Index:
        async def embed(self, _text):
            raise ConnectionError("offline")
    await process_index_jobs(service=Service(), index=Index())
    assert job.status == "failed"
    assert job.attempts == 5


@pytest.mark.asyncio
async def test_rebuild_pages_project_and_global_and_never_deletes_data(monkeypatch):
    from app.agent.memory.maintenance import rebuild_index
    queries = []
    class Session:
        async def execute(self, query):
            queries.append(query)
    @asynccontextmanager
    async def scope():
        yield Session()
    async def owned(*_args):
        return None
    monkeypatch.setattr("app.db.session_scope", scope)
    monkeypatch.setattr("app.repositories.memory_updates.require_project", owned)
    pages = []
    class Service:
        async def list_entries(self, user_id, project_id, **kwargs):
            pages.append(project_id)
            return {"items": [item("global" if project_id is None else "project")], "next_cursor": None}
        async def candidates(self, user_id, project_id, *, ids):
            return [item(ids[0], project_id=None if ids[0] == "global" else "p")]
    class Index:
        async def initialize(self, **kwargs):
            return SimpleNamespace(collection="isolated")
    result = await rebuild_index("u", "p", service=Service(), index=Index())
    assert pages == ["p", None]
    assert result["queued_entries"] == 2
    assert result["application_data_deleted"] is False
    assert len(queries) == 2


@pytest.mark.integration
@pytest.mark.skipif(os.environ.get("PHASE26_RUN_REAL_TESTS") != "1", reason="Real Qdrant acceptance is explicitly deferred")
@pytest.mark.asyncio
async def test_real_qdrant_memory_filter_and_delete_contract():
    """Opt-in isolated collection; not part of offline acceptance."""
    url = os.environ["PHASE26_QDRANT_TEST_URL"]
    client = AsyncQdrantClient(url=url)
    index = MemoryVectorIndex(client=client, embedder=embed, model="phase26-isolated-" + str(uuid4()),
                              dimension=2, endpoint="isolated-acceptance")
    try:
        await index.upsert(item("real-current"))
        assert (await index.search("u", "p", "question"))[0]["id"] == "real-current"
        assert await index.search("foreign-user", "p", "question") == []
        await index.delete(user_id="u", entry_id="real-current", revision=1)
        assert await index.search("u", "p", "question") == []
    finally:
        await client.delete_collection(index.space().collection)
        await index.close()


def guarded_phase26_url(raw):
    from sqlalchemy.engine import make_url
    url = make_url(raw)
    if (url.drivername not in {"postgresql", "postgresql+asyncpg"}
            or url.host not in {"localhost", "127.0.0.1", "::1"}
            or not url.database or not re.fullmatch(r"[a-z0-9_]{1,63}", url.database)
            or "phase26" not in url.database or "test" not in url.database
            or "prod" in url.database or url.query):
        raise ValueError("Use an explicitly named loopback phase26 test database without query overrides")
    return url.set(drivername="postgresql+asyncpg")


def test_phase26_acceptance_database_guard_rejects_application_or_remote_database():
    for raw in ["postgresql://u:p@127.0.0.1/app", "postgresql://u:p@remote/phase26_test",
                "postgresql://u:p@127.0.0.1/phase26_prod_test", "postgresql://u:p@127.0.0.1/phase26_test?options=x"]:
        with pytest.raises(ValueError):
            guarded_phase26_url(raw)
    assert guarded_phase26_url("postgresql://u:p@127.0.0.1/phase26_test").database == "phase26_test"


@pytest.mark.integration
@pytest.mark.skipif(os.environ.get("PHASE26_RUN_REAL_TESTS") != "1", reason="Real PostgreSQL/Qdrant acceptance is explicitly deferred")
@pytest.mark.asyncio
async def test_real_postgres_migration_atomic_correction_forget_and_qdrant_isolation(monkeypatch):
    """Opt-in PostgreSQL16 + Qdrant, unique schema/collection; never app data."""
    from sqlalchemy import select, text
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from app.models.orm import APP_SCHEMA, User
    from app.models.workspace import WorkspaceProject
    from app.models.structured_memory import StructuredMemoryEntry, StructuredMemoryRevision, MemoryIndexJob
    from app.agent.memory.structured import StructuredMemoryService
    from app.agent.memory.recall import recall_memory
    from test_phase21_postgres import migrate
    url = guarded_phase26_url(os.environ["PHASE26_POSTGRES_TEST_URL"])
    suffix = uuid4().hex
    schema, graph_schema = "phase26_test_app_" + suffix, "phase26_test_graph_" + suffix
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine.execution_options(schema_translate_map={APP_SCHEMA: schema}),
                                  expire_on_commit=False)
    @asynccontextmanager
    async def scope():
        async with sessions() as session:
            async with session.begin():
                yield session
    database = SimpleNamespace(url=url.render_as_string(hide_password=False), schema=schema, graph_schema=graph_schema)
    client = AsyncQdrantClient(url=os.environ["PHASE26_QDRANT_TEST_URL"])
    index = MemoryVectorIndex(client=client, embedder=embed,
        model="phase26-pg-acceptance-" + suffix, dimension=2, endpoint="isolated-acceptance")
    try:
        async with engine.begin() as connection:
            assert await connection.scalar(text("SELECT current_database()")) == url.database
            version = int(await connection.scalar(text("SHOW server_version_num")))
            assert 160000 <= version < 170000
            await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            await connection.execute(text(f'CREATE SCHEMA "{graph_schema}"'))
        await migrate(database)
        monkeypatch.setattr("app.db.session_scope", scope)
        monkeypatch.setattr("app.agent.memory.structured.session_scope", scope)
        service = StructuredMemoryService()
        async with scope() as session:
            session.add_all([User(id="u"), User(id="foreign")])
            await session.flush()
            session.add(WorkspaceProject(id="p", user_id="u", name="Isolated phase26 acceptance"))
        old = await service.submit("u", "p", content="数据集是A", fact_key="dataset",
            source={"kind": "manual"}, base_revision=0, idempotency_key="old")
        new = await service.submit("u", "p", content="数据集是B", fact_key="dataset",
            target_id=old["id"], source={"kind": "manual"}, base_revision=old["revision"], idempotency_key="new")
        async with scope() as session:
            old_row = await session.get(StructuredMemoryEntry, old["id"])
            assert old_row.status == "superseded" and old_row.superseded_by_id == new["id"]
            assert len(list(await session.scalars(select(StructuredMemoryRevision).where(
                StructuredMemoryRevision.entry_id == old["id"])))) == 2
            assert len(list(await session.scalars(select(MemoryIndexJob)))) >= 3
        await process_index_jobs(service=service, index=index)
        recalled = await recall_memory("u", "p", "dataset", service=service, index=index)
        assert [row["id"] for row in recalled["entries"]] == [new["id"]]
        assert await index.search("foreign", "p", "dataset") == []
        forgotten = await service.action("u", new["id"], "forget", base_revision=new["revision"], idempotency_key="forget")
        # Deletion has deliberately not run: SQL must already suppress vectors.
        assert (await recall_memory("u", "p", "dataset", service=service, index=index))["entries"] == []
        await process_index_jobs(service=service, index=index)
        assert await index.search("u", "p", "dataset") == []
        assert forgotten["status"] == "forgotten"
    finally:
        if index.dimension and await client.collection_exists(index.space().collection):
            await client.delete_collection(index.space().collection)
        await index.close()
        guarded_phase26_url(os.environ["PHASE26_POSTGRES_TEST_URL"])
        assert re.fullmatch(r"phase26_test_app_[0-9a-f]{32}", schema)
        assert re.fullmatch(r"phase26_test_graph_[0-9a-f]{32}", graph_schema)
        async with engine.begin() as connection:
            assert await connection.scalar(text("SELECT current_database()")) == url.database
            await connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            await connection.execute(text(f'DROP SCHEMA IF EXISTS "{graph_schema}" CASCADE'))
        await engine.dispose()

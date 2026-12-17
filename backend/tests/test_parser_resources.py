"""Frozen task limits and durable quota schema contracts."""
import pytest
from pydantic import ValidationError
from sqlalchemy.schema import CreateTable
from sqlalchemy.dialects import postgresql
from app.models.parsing import ParseAdmission, ParseBatch, ParseLease
from app.services.parser_resources import ParserLimits


from contextlib import asynccontextmanager


@asynccontextmanager
async def quota_database(monkeypatch):
    """SQL policy tests only; production locking is validated separately on PG."""
    from sqlalchemy import text
    from sqlalchemy.dialects.postgresql import JSONB
    from sqlalchemy.ext.compiler import compiles
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from app.models.task_dispatch import IngestionJob
    from app.models.orm import Upload
    from app.services import parser_resources as module
    @compiles(JSONB, "sqlite")
    def sqlite_json(element, compiler, **kw):
        return "JSON"
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as connection:
        await connection.execute(text("ATTACH DATABASE ':memory:' AS app"))
        for model in (ParseAdmission, ParseBatch, ParseLease, IngestionJob, Upload):
            await connection.run_sync(model.__table__.create)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    @asynccontextmanager
    async def scope():
        async with factory() as session:
            yield session
            await session.commit()
    monkeypatch.setattr(module, "session_scope", scope)
    resource = module.ParserResources()
    async def lock(session):
        pass
    monkeypatch.setattr(resource, "_lock", lock)
    try:
        yield resource, scope
    finally:
        await engine.dispose()


def test_default_limits_are_frozen_and_round_trip():
    limits = ParserLimits()
    assert limits.upload_bytes == 1024**3
    assert limits.remote_batches == 4 and limits.cpu_processes == 2
    assert ParserLimits.model_validate(limits.model_dump()) == limits
    with pytest.raises(ValidationError):
        limits.upload_bytes = 1
    with pytest.raises(ValidationError):
        ParserLimits(batch_window=0)


def test_batch_identity_and_lease_facts_compile_for_postgres():
    for model in (ParseAdmission, ParseBatch, ParseLease):
        assert str(CreateTable(model.__table__).compile(dialect=postgresql.dialect()))
    unique = next(c for c in ParseBatch.__table__.constraints if c.name == "uq_parse_batch_identity")
    assert [c.name for c in unique.columns] == ["upload_id", "revision", "ordinal"]


@pytest.mark.asyncio
async def test_retained_remote_capacity_survives_expiry_and_resumes_same_owner(monkeypatch):
    """Exercise lease policy on SQL rows; PG lock correctness needs live PG tests."""
    from contextlib import asynccontextmanager
    from datetime import timedelta
    from sqlalchemy import text, update, select
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from app.models.orm import utcnow
    from app.services import parser_resources as module
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as connection:
        await connection.execute(text("ATTACH DATABASE ':memory:' AS app"))
        await connection.run_sync(ParseLease.__table__.create)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    @asynccontextmanager
    async def scope():
        async with factory() as session:
            yield session
            await session.commit()
    monkeypatch.setattr(module, "session_scope", scope)
    # SQLite does not preserve tzinfo; production PostgreSQL uses timestamptz.
    monkeypatch.setattr(module, "utcnow", lambda: utcnow().replace(tzinfo=None))
    resource = module.ParserResources()
    async def lock(session):
        pass
    monkeypatch.setattr(resource, "_lock", lock)
    limits = ParserLimits(remote_batches=1)
    async with resource.capacity("remote", "paper:batch:0", limits) as first:
        first.retain()
    async with scope() as session:
        await session.execute(update(ParseLease).values(expires_at=utcnow() - timedelta(days=1)))
    with pytest.raises(module.ParserResourceError, match="capacity_exhausted"):
        async with resource.capacity("remote", "other:batch", limits):
            pytest.fail("unknown work must continue consuming capacity")
    async with resource.capacity("remote", "paper:batch:0", limits) as resumed:
        assert resumed.token != first.token
    async with scope() as session:
        assert list((await session.scalars(select(ParseLease))).all()) == []
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure_kind', ['sqlalchemy', 'refused', 'timeout'])
async def test_database_outage_is_unavailable_without_local_fallback(monkeypatch, failure_kind):
    from contextlib import asynccontextmanager
    from sqlalchemy.exc import OperationalError
    from app.services import parser_resources as module
    @asynccontextmanager
    async def broken():
        if failure_kind == 'refused':
            raise ConnectionRefusedError('connection refused')
        if failure_kind == 'timeout':
            raise TimeoutError('connection timed out')
        raise OperationalError("connection", {}, RuntimeError("database unavailable"))
        yield
    monkeypatch.setattr(module, "session_scope", broken)
    provider = module.ParserResources()
    with pytest.raises(module.ParserResourceError) as error:
        await provider.get_limits("upload")
    assert error.value.status_code == 503
    with pytest.raises(module.ParserResourceError) as error:
        async with provider.capacity("cpu", "owner"):
            pytest.fail("must not run without durable capacity")
    assert error.value.status_code == 503


@pytest.mark.asyncio
async def test_abandoned_upload_cleanup_is_fenced_and_owned(monkeypatch, tmp_path):
    from datetime import timedelta
    from uuid import uuid4
    from app.config import settings
    from app.models.orm import utcnow
    from app.services.parser_resources import ParserResourceError
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    abandoned, accepted = str(uuid4()), str(uuid4())
    async with quota_database(monkeypatch) as (resource, scope):
        async with scope() as session:
            for identifier, status in ((abandoned, "uploading"), (accepted, "queued")):
                session.add(ParseAdmission(upload_id=identifier, user_id="user", status=status,
                    limits=ParserLimits().model_dump(), reserved_bytes=100,
                    expires_at=utcnow() - timedelta(hours=1)))
        for name in (abandoned + ".pdf", abandoned + ".pdf.part", accepted + ".pdf", "a" * 64 + ".pdf"):
            (tmp_path / name).write_bytes(b"owned")
        assert await resource.recover_uploads() == 1
        assert not (tmp_path / (abandoned + ".pdf")).exists()
        assert not (tmp_path / (abandoned + ".pdf.part")).exists()
        assert (tmp_path / (accepted + ".pdf")).exists()
        assert (tmp_path / ("a" * 64 + ".pdf")).exists()
        with pytest.raises(ParserResourceError, match="admission_lost"):
            await resource.mark_queued(abandoned)
        async with scope() as session:
            row = await session.get(ParseAdmission, abandoned)
            assert row.status == "released"
            row.status = "uploading"
        async with scope() as session:
            await resource.mark_queued(abandoned, session)
        async with scope() as session:
            assert (await session.get(ParseAdmission, abandoned)).status == "queued"


@pytest.mark.asyncio
async def test_terminal_recovery_preserves_unknown_work_and_cleans_proven_remote_leases(monkeypatch):
    from datetime import timedelta
    from uuid import uuid4
    from sqlalchemy import select
    from app.models.orm import utcnow
    from app.models.task_dispatch import IngestionJob
    cases = {
        "ready": ("queued", "ready", None, None, None),
        "failed": ("queued", "failed", "bad_pdf", None, None),
        "held": ("held", "ready", None, None, None),
        "unknown_code": ("queued", "failed", "mineru_submission_unknown", None, None),
        "unknown_batch": ("queued", "failed", "bad_pdf", "submission_unknown", {}),
        "running": ("queued", "failed", "bad_pdf", "uploaded", {"remote_state": "running"}),
        "done": ("queued", "ready", None, "done", {}),
        "remote_failed": ("queued", "failed", "bad_pdf", "failed", {"remote_state": "failed"}),
    }
    async with quota_database(monkeypatch) as (resource, scope):
        async with scope() as session:
            for name, (admission, status, error, batch_state, payload) in cases.items():
                session.add(ParseAdmission(upload_id=name, user_id="user", status=admission,
                    limits=ParserLimits().model_dump(), reserved_bytes=100))
                session.add(IngestionJob(upload_id=name, status=status, error_code=error))
                if batch_state:
                    session.add(ParseBatch(id=str(uuid4()), upload_id=name, revision="v1", ordinal=0,
                        state=batch_state, task_id="remote", payload=payload))
                    session.add(ParseLease(token=str(uuid4()), kind="remote", owner=name + ":v1:0",
                        expires_at=utcnow() - timedelta(hours=1), retained=True))
            # A terminal fact does not authorize fencing an owner still holding
            # a valid lease (it may be finishing its local artifact transaction).
            session.add(ParseLease(token=str(uuid4()), kind="remote", owner="done:v1:0",
                expires_at=utcnow() + timedelta(hours=1), retained=True))
        assert await resource.recover_terminal() == 4
        async with scope() as session:
            statuses = {r.upload_id: r.status for r in (await session.scalars(select(ParseAdmission))).all()}
            assert {key for key, status in statuses.items() if status == "released"} == {"ready", "failed", "done", "remote_failed"}
            owners = set((await session.scalars(select(ParseLease.owner))).all())
            assert owners == {"unknown_batch:v1:0", "running:v1:0", "done:v1:0"}
        assert await resource.recover_terminal() == 0


@pytest.mark.asyncio
async def test_adopt_remote_batch_is_idempotent_and_records_over_quota_facts(monkeypatch):
    from sqlalchemy import select
    async with quota_database(monkeypatch) as (resource, scope):
        for owner in ("upload:revision:0", "upload:revision:0", "upload:revision:1"):
            await resource.adopt_remote_batch(owner)
        async with scope() as session:
            rows = list((await session.scalars(select(ParseLease))).all())
            assert len(rows) == 2 and all(row.retained for row in rows)


@pytest.mark.asyncio
async def test_deleted_queued_upload_releases_quota_but_remote_evidence_survives(monkeypatch):
    from app.models.orm import utcnow
    from sqlalchemy import select
    async with quota_database(monkeypatch) as (resource, scope):
        async with scope() as session:
            for name, status in [('deleted', 'queued'), ('remote', 'queued'), ('ambiguous', 'held')]:
                session.add(ParseAdmission(upload_id=name, user_id='u', status=status,
                    limits=ParserLimits().model_dump(), reserved_bytes=100))
            session.add(ParseLease(token='retained', kind='remote', owner='remote:v1:0',
                expires_at=utcnow(), retained=True))
        assert await resource.recover_terminal() == 1
        async with scope() as session:
            assert (await session.get(ParseAdmission, 'deleted')).status == 'released'
            assert (await session.get(ParseAdmission, 'remote')).status == 'queued'
            assert (await session.get(ParseAdmission, 'ambiguous')).status == 'held'
            assert (await session.scalars(select(ParseLease.token))).all() == ['retained']

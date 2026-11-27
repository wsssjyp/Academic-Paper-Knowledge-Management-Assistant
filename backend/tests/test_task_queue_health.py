"""Queue readiness must detect stalled delivery without changing broker state."""
import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import yaml

from app.config import Settings, settings
from app.services import task_queue_health as health
from app.services.task_dispatch import FALLBACK_QUEUE, PAPER_KINDS, RUN, RUN_KINDS, ROUTES


@pytest.fixture
def rabbit(monkeypatch):
    import aio_pika

    monkeypatch.setattr(settings, "rabbitmq_url", "amqp://test:test@localhost/test")
    queues, probes = {}, []

    async def declare(name, **kwargs):
        probes.append((name, kwargs))
        value = queues.get(name, SimpleNamespace(message_count=0, consumer_count=1))
        if isinstance(value, Exception):
            raise value
        return SimpleNamespace(declaration_result=value)

    @asynccontextmanager
    async def channel(**kwargs):
        yield SimpleNamespace(declare_queue=declare)

    connection = SimpleNamespace(channel=channel, close=AsyncMock())
    monkeypatch.setattr(aio_pika, "connect", AsyncMock(return_value=connection))
    return SimpleNamespace(queues=queues, probes=probes, connection=connection)


@pytest.mark.asyncio
async def test_probe_reports_consumers_dead_letters_and_unrouted_without_mutations(rabbit):
    rabbit.queues[RUN.queue] = SimpleNamespace(message_count=2, consumer_count=0)
    rabbit.queues[RUN.dead] = SimpleNamespace(message_count=1, consumer_count=0)
    rabbit.queues[FALLBACK_QUEUE] = SimpleNamespace(message_count=1, consumer_count=1)
    report = await health.broker_snapshot(RUN_KINDS)
    assert report["status"] == "degraded"
    assert f"no_consumers:{RUN.queue}" in report["issues"]
    assert f"dead_messages:{RUN.dead}" in report["alerts"]
    assert f"unrouted_messages:{FALLBACK_QUEUE}" in report["alerts"]
    assert all(kwargs == {"passive": True} for _, kwargs in rabbit.probes)
    assert not any(name.startswith("paper.") for name, _ in rabbit.probes)
    rabbit.connection.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_terminal_diagnostics_alert_without_blocking_a_healthy_application(rabbit):
    rabbit.queues[RUN.dead] = SimpleNamespace(message_count=1, consumer_count=0)
    report = await health.broker_snapshot(RUN_KINDS)
    assert report["status"] == "ok"
    assert f"dead_messages:{RUN.dead}" in report["alerts"]


@pytest.mark.asyncio
async def test_queue_probe_failure_does_not_hide_other_queues(rabbit):
    rabbit.queues[RUN.queue] = RuntimeError("private broker diagnostic")
    report = await health.broker_snapshot(RUN_KINDS)
    assert f"queue_unavailable:{RUN.queue}" in report["issues"]
    assert RUN.dead in report["queues"]
    assert "private broker diagnostic" not in json.dumps(report)


@pytest.mark.asyncio
async def test_broker_timeout_is_bounded(monkeypatch, rabbit):
    import aio_pika

    async def hang(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(aio_pika, "connect", hang)
    monkeypatch.setattr(settings, "task_queue_health_timeout_seconds", .02)
    report = await asyncio.wait_for(health.broker_snapshot(RUN_KINDS), .5)
    assert "broker_unavailable:TimeoutError" in report["issues"]




@pytest.mark.asyncio
async def test_pending_age_is_visible_but_does_not_fail_legitimate_ordering(monkeypatch):
    monkeypatch.setattr(health, "broker_snapshot", AsyncMock(
        return_value={"status": "ok", "queues": {}, "issues": []}))
    monkeypatch.setattr(health, "outbox_snapshot", AsyncMock(return_value={"run": {
        "oldest_pending_seconds": 3600, "routing_blocked": 0, "publish_failures_pending": 0}}))
    report = await health.snapshot(kinds=RUN_KINDS)
    assert report["status"] == "ok"
    assert report["aged_pending_kinds"] == ["run"]


@pytest.mark.asyncio
async def test_quarantined_dispatch_remains_unhealthy_after_fallback_queue_drained(monkeypatch):
    monkeypatch.setattr(health, "broker_snapshot", AsyncMock(
        return_value={"status": "ok", "queues": {}, "issues": []}))
    monkeypatch.setattr(health, "outbox_snapshot", AsyncMock(return_value={"paper_parse": {
        "oldest_pending_seconds": 0, "routing_blocked": 1, "publish_failures_pending": 0}}))
    report = await health.snapshot(kinds=PAPER_KINDS)
    assert report["status"] == "degraded"
    assert "routing_blocked:paper_parse" in report["issues"]


@pytest.mark.asyncio
async def test_outbox_failure_is_reported_without_leaking_database_error(monkeypatch):
    monkeypatch.setattr(health, "broker_snapshot", AsyncMock(
        return_value={"status": "ok", "queues": {}, "issues": []}))
    monkeypatch.setattr(health, "outbox_snapshot", AsyncMock(side_effect=RuntimeError("private DSN")))
    report = await health.snapshot(kinds=RUN_KINDS)
    assert report["status"] == "degraded"
    assert report["issues"] == ["outbox_probe_failed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("queue_status,expected", [("ok", 200), ("degraded", 503)])
async def test_readiness_includes_queue_failures(monkeypatch, queue_status, expected):
    from app.api import health as api
    from app.agent.mcp.client import MCPClientManager

    @asynccontextmanager
    async def connect():
        yield SimpleNamespace(execute=AsyncMock())

    monkeypatch.setattr(api, "engine", SimpleNamespace(connect=connect))
    monkeypatch.setattr(api, "Redis", SimpleNamespace(from_url=lambda *args: SimpleNamespace(
        ping=AsyncMock(), aclose=AsyncMock())))
    monkeypatch.setattr(api, "QdrantClient", lambda **kwargs: SimpleNamespace(
        get_collections=lambda: SimpleNamespace(collections=[SimpleNamespace(name=settings.qdrant_collection)]),
        close=lambda: None))
    monkeypatch.setattr(MCPClientManager, "discover", AsyncMock())
    probe = AsyncMock(return_value={"status": queue_status, "broker": {"status": queue_status}})
    monkeypatch.setattr(api, "task_queue_snapshot", probe)
    response = await api.readiness()
    if expected == 503:
        assert response.status_code == 503
        body = json.loads(response.body)
    else:
        body = response
    assert body["dependencies"]["task_queue"] == queue_status
    assert all(isinstance(value, str) for value in body["dependencies"].values())
    assert body["task_queue"]["status"] == queue_status


def test_new_deployments_share_rabbitmq_defaults_and_worker_configuration():
    assert "paper_queue_transport" not in Settings.model_fields
    assert "agent_run_queue_transport" not in Settings.model_fields
    assert Settings.model_fields["run_event_wakeup_channel"].default == "agent_run:events:wakeup:v1"
    compose = yaml.safe_load((Path(__file__).parents[2] / "docker-compose.yml").read_text(encoding="utf-8"))
    backend = compose["services"]["backend"]["environment"]
    paper = compose["services"]["paper-worker"]["environment"]
    assert backend["RABBITMQ_URL"] == paper["RABBITMQ_URL"]
    for key in ("PAPER_QUEUE_TRANSPORT", "AGENT_RUN_QUEUE_TRANSPORT"):
        assert key not in backend and key not in paper
    assert compose["services"]["backend"]["depends_on"]["rabbitmq"]["condition"] == "service_healthy"


@pytest.mark.asyncio
async def test_missing_broker_configuration_is_unavailable(monkeypatch):
    monkeypatch.setattr(settings, "rabbitmq_url", "")
    report = await health.broker_snapshot(PAPER_KINDS)
    assert report["status"] == "unavailable"
    assert report["issues"] == ["rabbitmq_not_configured"]


@pytest.mark.asyncio
async def test_dispatch_scope_rejects_implicit_or_unknown_lanes():
    from app.services.task_dispatch import publish_due

    for kinds in ((), ("typo",)):
        with pytest.raises(ValueError):
            await publish_due(kinds=kinds)

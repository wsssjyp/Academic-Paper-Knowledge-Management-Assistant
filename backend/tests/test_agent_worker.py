import asyncio

import pytest

from app.models.agent import FailureCode, JobStatus, RunStatus
from app.services.agent_worker import AgentRunWorker


@pytest.mark.asyncio
async def test_worker_completes_placeholder_run_and_persists_lifecycle(
    agent_store,
):
    worker = AgentRunWorker(agent_store, concurrency=1)
    await worker.start()
    try:
        conversation = agent_store.conversations.create()
        turn = agent_store.turns.create(conversation.id, "user")
        job_id = worker.submit(conversation.id, turn.id, mode="fixed")

        await worker.wait_for_idle()

        job = agent_store.jobs.get(job_id)
        run = agent_store.runs.list_by_job(job_id)[0]
        assert job.status == JobStatus.SUCCEEDED
        assert run.status == RunStatus.SUCCEEDED
        assert run.finished_at is not None
        assert [
            event.event_type for event in agent_store.events.list_after(run.id)
        ] == ["run.created", "run.succeeded"]
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_worker_isolates_handler_failure_and_continues(agent_store):
    failed_turn_id: str | None = None

    def handler(run):
        if run.root_turn_id == failed_turn_id:
            raise RuntimeError("handler exploded")

    worker = AgentRunWorker(agent_store, handler=handler, concurrency=1)
    await worker.start()
    try:
        conversation = agent_store.conversations.create()
        failed_turn = agent_store.turns.create(conversation.id, "user")
        successful_turn = agent_store.turns.create(conversation.id, "user")
        failed_turn_id = failed_turn.id
        failed_job_id = worker.submit(conversation.id, failed_turn.id)
        successful_job_id = worker.submit(conversation.id, successful_turn.id)

        await worker.wait_for_idle()

        failed_job = agent_store.jobs.get(failed_job_id)
        failed_run = agent_store.runs.list_by_job(failed_job_id)[0]
        successful_job = agent_store.jobs.get(successful_job_id)
        successful_run = agent_store.runs.list_by_job(successful_job_id)[0]

        assert failed_job.status == JobStatus.FAILED
        assert failed_run.status == RunStatus.FAILED
        assert failed_run.failure_code == FailureCode.INTERNAL_ERROR
        assert agent_store.events.list_after(failed_run.id)[-1].event_type == (
            "run.failed"
        )
        assert successful_job.status == JobStatus.SUCCEEDED
        assert successful_run.status == RunStatus.SUCCEEDED
        assert worker.running is True
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_worker_requires_start_before_enqueue(agent_store):
    worker = AgentRunWorker(agent_store)
    conversation = agent_store.conversations.create()
    turn = agent_store.turns.create(conversation.id, "user")
    job = agent_store.jobs.create(conversation.id, turn.id)

    with pytest.raises(RuntimeError, match="started"):
        worker.enqueue(job.id)

    await asyncio.sleep(0)

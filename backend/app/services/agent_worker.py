"""In-process lifecycle worker for autonomous Agent runs."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable

from app.config import settings
from app.models.agent import (
    FailureCode,
    JobStatus,
    RunRecord,
    RunStatus,
)
from app.repositories.agent import AgentStore, agent_store


logger = logging.getLogger(__name__)
RunHandler = Callable[[RunRecord], Awaitable[None] | None]


class AgentRunWorker:
    """Consume queued Jobs without using FastAPI BackgroundTasks.

    Phase 10 only owns the lifecycle skeleton.  A phase 12 orchestrator can
    replace ``handler`` without changing the job claiming or failure isolation
    behavior.
    """

    def __init__(
        self,
        store: AgentStore | None = None,
        *,
        handler: RunHandler | None = None,
        concurrency: int | None = None,
        poll_interval: float | None = None,
    ) -> None:
        self.store = store or agent_store
        self.handler = handler or self._complete_placeholder
        self.concurrency = max(
            1,
            concurrency
            if concurrency is not None
            else settings.agent_worker_concurrency,
        )
        self.poll_interval = max(
            0.0,
            poll_interval
            if poll_interval is not None
            else settings.agent_worker_poll_interval,
        )
        self._queue: asyncio.Queue[str | None] | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._running = False

    @property
    def running(self) -> bool:
        return self._running

    async def start(self) -> None:
        """Start the worker loops. Calling this repeatedly is safe."""
        if self._running:
            return
        self.store.init_schema()
        self._queue = asyncio.Queue()
        self._running = True
        self._tasks = [
            asyncio.create_task(
                self._worker_loop(index),
                name=f"agent-worker-{index}",
            )
            for index in range(self.concurrency)
        ]

    async def stop(self, *, timeout: float = 5.0) -> None:
        """Stop worker loops and wait briefly for clean shutdown."""
        if not self._running:
            return
        self._running = False
        queue = self._queue
        if queue is not None:
            for _ in self._tasks:
                await queue.put(None)
        tasks = list(self._tasks)
        self._tasks = []
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=timeout)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        self._queue = None

    def submit(
        self,
        conversation_id: str,
        root_turn_id: str,
        *,
        mode: str = "fixed",
    ) -> str:
        """Create a queued Job and place it on the in-process queue."""
        job = self.store.jobs.create(conversation_id, root_turn_id)
        self.enqueue(job.id, mode=mode)
        return job.id

    def enqueue(self, job_id: str, *, mode: str = "fixed") -> None:
        """Queue an existing Job for processing."""
        if self._queue is None:
            raise RuntimeError("worker must be started before jobs are queued")
        self._queue.put_nowait(f"{job_id}\0{mode}")

    def enqueue_run(self, run_id: str) -> None:
        """Queue an existing Run for Orchestrator resume."""
        if self._queue is None:
            raise RuntimeError("worker must be started before runs are queued")
        self._queue.put_nowait(f"run:{run_id}")

    async def wait_for_idle(self) -> None:
        """Wait until all currently queued jobs have been processed."""
        if self._queue is None:
            return
        await self._queue.join()

    async def _worker_loop(self, index: int) -> None:
        queue = self._queue
        if queue is None:
            return
        while self._running:
            try:
                item = await asyncio.wait_for(
                    queue.get(),
                    timeout=self.poll_interval or None,
                )
            except asyncio.TimeoutError:
                continue
            try:
                if item is None:
                    return
                if item.startswith("run:"):
                    await self._resume_run(item[4:])
                    continue
                job_id, _, mode = item.partition("\0")
                await self._process_job(job_id, mode or "fixed")
            finally:
                queue.task_done()

    async def _process_job(self, job_id: str, mode: str) -> None:
        job = self.store.jobs.get(job_id)
        if job is None or job.status != JobStatus.QUEUED:
            return

        run = self.store.runs.create(
            job.id,
            job.root_turn_id,
            mode=mode,
        )
        self.store.events.append(
            run.id,
            "run.created",
            {
                "job_id": job.id,
                "conversation_id": job.conversation_id,
                "mode": mode,
            },
        )
        try:
            result = self.handler(run)
            if inspect.isawaitable(result):
                await result
            current = self.store.runs.get(run.id)
            if current is not None and current.status == RunStatus.RUNNING:
                self.store.runs.transition(
                    run.id,
                    RunStatus.SUCCEEDED,
                    event_type="run.succeeded",
                )
        except asyncio.CancelledError:
            current = self.store.runs.get(run.id)
            if current is not None and current.status not in {
                RunStatus.SUCCEEDED,
                RunStatus.FAILED,
                RunStatus.CANCELLED,
            }:
                self.store.runs.transition(
                    run.id,
                    RunStatus.CANCELLED,
                    control_code="CANCELLED",
                    event_type="run.cancelled",
                )
            raise
        except Exception as exc:
            logger.exception("Agent run %s failed in worker", run.id)
            current = self.store.runs.get(run.id)
            if current is not None and current.status not in {
                RunStatus.SUCCEEDED,
                RunStatus.FAILED,
                RunStatus.CANCELLED,
            }:
                self.store.runs.transition(
                    run.id,
                    RunStatus.FAILED,
                    failure_code=FailureCode.INTERNAL_ERROR,
                    event_type="run.failed",
                    event_payload={
                        "error": str(exc),
                        "error_type": type(exc).__name__,
                    },
                )

    async def _resume_run(self, run_id: str) -> None:
        run = self.store.runs.get(run_id)
        if run is None or run.status in {
            RunStatus.SUCCEEDED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }:
            return
        try:
            result = self.handler(run)
            if inspect.isawaitable(result):
                await result
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Agent run %s resume failed", run.id)
            current = self.store.runs.get(run.id)
            if current is not None and current.status not in {
                RunStatus.SUCCEEDED,
                RunStatus.FAILED,
                RunStatus.CANCELLED,
            }:
                self.store.runs.transition(
                    run.id,
                    RunStatus.FAILED,
                    failure_code=FailureCode.INTERNAL_ERROR,
                    event_type="run.failed",
                    event_payload={
                        "error": str(exc),
                        "error_type": type(exc).__name__,
                    },
                )

    @staticmethod
    async def _complete_placeholder(run: RunRecord) -> None:
        """Phase 10 placeholder: lifecycle only, no tools or LLM."""
        await asyncio.sleep(0)


agent_worker = AgentRunWorker()

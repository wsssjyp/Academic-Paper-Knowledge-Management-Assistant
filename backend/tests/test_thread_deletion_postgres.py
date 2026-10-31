import os
from uuid import uuid4

import pytest

from test_phase21_postgres import database
from test_phase20_postgres import event_loop_policy
from app.agent.state.definitions import RunEvent
from app.models.orm import Artifact, Run, Thread
from app.models.workspace import WorkspaceProject, WorkspaceVersion
from app.repositories.conversation import conversation_repository as repo

pytestmark = [pytest.mark.asyncio, pytest.mark.integration, pytest.mark.skipif(
    not os.environ.get("PHASE21_POSTGRES_TEST_URL"), reason="Explicit isolated PostgreSQL URL required")]


@pytest.mark.parametrize("event", [RunEvent.CANCEL, RunEvent.INTERRUPT])
async def test_deleted_thread_hidden_and_unrecoverable_while_project_and_pdf_remain(database, event):
    async with database.scope() as session:
        await repo.ensure_user(session, "owner")
        project = WorkspaceProject(id=str(uuid4()), user_id="owner", name="Deletion test")
        session.add(project)
        await session.flush()
        version = WorkspaceVersion(project_id=project.id, reason="test", files={"main.tex": "test"}, main_file="main.tex")
        session.add(version)
        await session.flush()
        project.current_version_id = version.id
        thread = await repo.create_thread(session, user_id="owner", project_id=project.id)
        run = await repo.create_run(session, user_id="owner", thread_id=thread.id, goal="test")
        await repo.transition_run(session, run.id, event, user_id="owner")
        artifact = Artifact(thread_id=thread.id, run_id=run.id, user_id="owner", kind="workspace_pdf", path="test.pdf", expires_at=None)
        session.add(artifact)
        await session.flush()
        tid, pid, rid, aid = thread.id, project.id, run.id, artifact.id
        await repo.update_thread(session, tid, user_id="owner", archived=True)
    async with database.scope() as session:
        assert (await session.get(Thread, tid)).archived_at is not None
        assert (await session.get(Run, rid)).status == ("interrupted" if event == RunEvent.INTERRUPT else "cancelled")
        await repo.update_thread(session, tid, user_id="owner", archived=False)
    async with database.scope() as session:
        assert (await session.get(Thread, tid)).archived_at is None
        await repo.update_thread(session, tid, user_id="owner", archived=True)
    with pytest.raises(ValueError, match="Thread not found"):
        async with database.scope() as session:
            await repo.delete_thread(session, tid, user_id="other")
    async with database.scope() as session:
        await repo.delete_thread(session, tid, user_id="owner")
    async with database.scope() as session:
        assert await repo.get_thread(session, tid, user_id="owner") is None
        assert not await repo.list_threads(session, user_id="owner", archived=True)
        assert not await repo.list_threads(session, user_id="owner")
        assert await session.get(WorkspaceProject, pid)
        assert await session.get(Artifact, aid)
        assert await session.get(Run, rid)
        assert (await session.get(Thread, tid)).metadata_json["deleted_at"]
    for action in (lambda session: repo.update_thread(session, tid, user_id="owner", archived=False),
                   lambda session: repo.create_run(session, thread_id=tid, user_id="owner", goal="blocked")):
        with pytest.raises(ValueError, match="Thread not found"):
            async with database.scope() as session:
                await action(session)

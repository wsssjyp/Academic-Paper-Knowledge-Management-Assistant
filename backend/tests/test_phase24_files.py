"""Offline file routing, immutable releases and copy-only migration."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
from pathlib import Path
import json
import pytest
from app.agent.memory.files import WorkspaceFileRouter
from app.agent.tools.capabilities import ToolContext
from app.workspaces.manifest import ManifestPublisher
from app.workspaces.migrate_user_storage import migrate


@pytest.mark.asyncio
async def test_memory_routing_never_calls_shell_and_requires_revision():
    notes = SimpleNamespace(get=AsyncMock(return_value={"content": "工作笔记", "revision": 4}), agent_edit=AsyncMock())
    sandbox = SimpleNamespace(adownload_files=AsyncMock(), aupload_files=AsyncMock())
    router = WorkspaceFileRouter(ToolContext(user_id="alice", project_id="p"), sandbox=sandbox, notes=notes)
    result = await router.read("/memories/projects/p/achievement.md")
    assert result["revision"] == 4
    with pytest.raises(ValueError):
        await router.write("/memories/achievement.md", "x")
    await router.write("/memories/achievement.md", "x", 4)
    notes.agent_edit.assert_awaited_once()
    sandbox.adownload_files.assert_not_awaited()
    sandbox.aupload_files.assert_not_awaited()


@pytest.mark.asyncio
async def test_subtask_memory_read_only_and_project_isolation():
    notes = SimpleNamespace(get=AsyncMock(return_value={"content": "", "revision": 1}), agent_edit=AsyncMock())
    router = WorkspaceFileRouter(ToolContext(user_id="u", project_id="p", subtask_id="child"), sandbox=object(), notes=notes)
    await router.read("/memories/projects/p/achievement.md")
    for path in ("/memories/projects/other/achievement.md", "/memories/../x", "/memories/secrets"):
        with pytest.raises(PermissionError):
            await router.read(path)
    with pytest.raises(PermissionError):
        await router.write("/memories/achievement.md", "x", 1)


@pytest.mark.asyncio
async def test_file_aliases_and_listing_use_the_current_task_view():
    sandbox = SimpleNamespace(
        amap_path=AsyncMock(return_value="/workspace/projects/p/tasks/run/candidates"),
        als=AsyncMock(return_value=[{"path": "result.txt"}]),
        agrep=AsyncMock(return_value=[]),
        aupload_files=AsyncMock(return_value=[SimpleNamespace(error=None)]))
    router = WorkspaceFileRouter(ToolContext(project_id="p"), sandbox=sandbox, notes=object())
    assert await router.list("/workspace/candidate") == [{"path": "result.txt"}]
    sandbox.als.assert_awaited_once_with("/workspace/projects/p/tasks/run/candidates")
    await router.write("/tasks/group/child/output/result.txt", "answer")
    sandbox.aupload_files.assert_awaited_once_with([("/workspace/tasks/group/child/output/result.txt", b"answer")])


def test_manifest_delta_deletions_and_pinned_releases(tmp_path):
    publisher = ManifestPublisher(tmp_path / "managed")
    first = publisher.publish({"SKILL.md": b"skill", "old.txt": b"old"}, versions={"skill": "1"}, entry="SKILL.md")
    second = publisher.publish({"SKILL.md": b"skill"}, versions={"skill": "2"}, entry="SKILL.md")
    assert second["transferred"] == []
    assert (Path(first["directory"]) / "old.txt").read_bytes() == b"old"
    assert not (Path(second["directory"]) / "old.txt").exists()
    assert publisher.current()["release"] == second["release"]


def test_manifest_corruption_does_not_change_current(tmp_path):
    publisher = ManifestPublisher(tmp_path)
    good = publisher.publish({"AGENTS.md": b"approved"}, versions={}, entry="AGENTS.md")
    (tmp_path / "objects" / good["files"][0]["sha256"]).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="Corrupt"):
        publisher.publish({"AGENTS.md": b"approved"}, versions={"v": "new"}, entry="AGENTS.md")
    assert publisher.current()["release"] == good["release"]
    assert json.loads((tmp_path / "sync.json").read_text())["status"] == "preparing"


def test_migration_preflight_resume_conflict_and_source_preserved(tmp_path):
    source, target = tmp_path / "old", tmp_path / "new"
    source.mkdir()
    (source / "main.tex").write_text("中文", encoding="utf-8")
    assert not migrate(source, target)["applied"]
    assert not target.exists()
    migrate(source, target, apply=True)
    assert migrate(source, target, apply=True)["files"][0]["existing"]
    (target / "main.tex").write_text("conflict", encoding="utf-8")
    with pytest.raises(ValueError, match="conflict"):
        migrate(source, target, apply=True)
    assert (source / "main.tex").read_text(encoding="utf-8") == "中文"

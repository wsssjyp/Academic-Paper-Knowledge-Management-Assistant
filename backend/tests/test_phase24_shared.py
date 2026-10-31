"""Offline user isolation, manual-edit CAS and explicit instruction publication."""
from contextlib import asynccontextmanager

import pytest
from fastapi import HTTPException

from app.workspaces import shared, instructions


def test_reconciliation_with_retained_operations_is_not_reported_as_complete():
    from app.api.sandbox import lifecycle_response
    result = lifecycle_response({'recovered_operation_ids': [], 'retained_operation_ids': ['pending']})
    assert result['status'] == 'unknown'
    assert result['retained_operation_ids'] == ['pending']
    assert lifecycle_response({'recovered_operation_ids': ['done'], 'retained_operation_ids': []})['status'] == 'reconciled'


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(shared.settings, "sandbox_storage_root", str(tmp_path))

    @asynccontextmanager
    async def lock(_user):
        yield

    monkeypatch.setattr(shared, "manual_write", lock)
    monkeypatch.setattr(instructions, "manual_write", lock)
    return shared.SharedFiles(), instructions.ProjectInstructions()


@pytest.mark.asyncio
async def test_shared_files_isolate_users_and_compare_versions(isolated):
    files, _ = isolated
    first = await files.put("alice", "analysis/data.txt", b"first", None)
    assert files.read("alice", "analysis/data.txt") == b"first"
    assert files.list("bob") == []
    with pytest.raises(HTTPException) as stale:
        await files.put("alice", "analysis/data.txt", b"overwrite", None)
    assert stale.value.status_code == 409
    second = await files.put("alice", "analysis/data.txt", b"second", first["version"])
    with pytest.raises(HTTPException) as stale:
        await files.delete("alice", "analysis/data.txt", first["version"])
    assert stale.value.status_code == 409
    await files.rename("alice", "analysis/data.txt", "result.txt", second["version"])
    assert files.list("alice")[0]["path"] == "result.txt"
    await files.delete("alice", "result.txt", second["version"])
    assert files.list("alice") == []


@pytest.mark.asyncio
async def test_path_traversal_is_rejected(isolated):
    files, _ = isolated
    for name in ("../secret", "/secret", "a/../secret", "C:/secret", "a\\secret"):
        with pytest.raises(HTTPException):
            await files.put("alice", name, b"bad", None)


def test_symlinks_are_rejected(isolated, tmp_path):
    files, _ = isolated
    root = files.root("alice")
    root.mkdir(parents=True)
    secret = tmp_path / "secret"
    secret.write_text("private")
    try:
        (root / "escape").symlink_to(secret)
    except OSError:
        pytest.skip("Host does not permit creation of symlinks")
    with pytest.raises(HTTPException):
        files.read("alice", "escape")
    with pytest.raises(HTTPException):
        files.list("alice")


@pytest.mark.asyncio
async def test_instructions_are_explicit_immutable_and_cas_guarded(isolated):
    _, service = isolated
    saved = await service.edit("alice", "project-1", "# Project rules", None)
    assert saved["published"] is None
    with pytest.raises(HTTPException) as missing_confirmation:
        await service.publish("alice", "project-1", saved["revision"], False)
    assert missing_confirmation.value.status_code == 422
    published = await service.publish("alice", "project-1", saved["revision"], True)
    version = published["published"]["version"]
    original = service.root("alice", "project-1") / f"versions/{version}/AGENTS.md"
    updated = await service.edit("alice", "project-1", "# Updated rules", saved["revision"])
    assert updated["published"]["version"] == version
    assert original.read_text() == "# Project rules"
    with pytest.raises(HTTPException) as stale:
        await service.publish("alice", "project-1", saved["revision"], True)
    assert stale.value.status_code == 409
    assert service.preview("alice", "project-2")["published"] is None
    assert service.preview("bob", "project-1")["published"] is None


@pytest.mark.asyncio
async def test_manual_edits_report_busy_without_waiting(monkeypatch):
    class BusySession:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def scalar(self, *args): return False
    monkeypatch.setattr(shared, "lease_session_factory", BusySession)
    with pytest.raises(HTTPException) as busy:
        async with shared.manual_write("alice"):
            pytest.fail("Busy lock must not permit mutation")
    assert busy.value.status_code == 423

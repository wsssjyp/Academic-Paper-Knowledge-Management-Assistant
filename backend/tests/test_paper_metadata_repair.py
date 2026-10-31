import asyncio
import copy
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import fitz
import pytest

from app.services import paper_metadata as repair
from app.services.parser import compute_file_hash


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    source = tmp_path / "old-id.pdf"
    with fitz.open() as doc:
        doc.new_page().insert_text((72, 72), "A Correct Title")
        doc.set_metadata({"title": "A Correct Title", "author": "Alice; Bob"})
        doc.save(source)
    row = SimpleNamespace(paper_id="old-id", title="Wrong Author Line", authors=["arXiv watermark"], year=None,
                          arxiv_id=None, dedup_key="old-id", filename=source.name, status="ready", file_hash=compute_file_hash(source))
    class Session:
        fail_commit = False
        async def get(self, *args, **kwargs):
            return row
        async def flush(self):
            pass
        @asynccontextmanager
        async def begin(self):
            yield
            if self.fail_commit:
                raise RuntimeError("commit failed")
    session = Session()
    @asynccontextmanager
    async def factory():
        yield session
    class Client:
        def __init__(self):
            self.data = {"point1": {"title": row.title, "authors": row.authors, "content": "original text", "paper_id": row.paper_id},
                         "point2": {"title": row.title, "year": 2020, "content": "second text", "paper_id": row.paper_id}}
            self.writes = 0
        def collection_exists(self, collection):
            return True
        def scroll(self, **kwargs):
            return [SimpleNamespace(id=key, payload=copy.deepcopy(payload)) for key, payload in self.data.items()], None
        def set_payload(self, *, payload, points, **kwargs):
            self.writes += 1
            for key in points if isinstance(points, list) else self.data:
                self.data[key].update(copy.deepcopy(payload))
        def delete_payload(self, *, keys, points, **kwargs):
            for key in points:
                for field in keys:
                    self.data[key].pop(field, None)
    client = Client()
    monkeypatch.setattr(repair.paper_repository, "find_by_dedup", AsyncMock(return_value=None))
    return SimpleNamespace(root=tmp_path, row=row, client=client, factory=factory, session=session)


def test_dry_run_does_not_change_database_or_index(fixture):
    f = fixture
    result = asyncio.run(repair.repair_paper_metadata(f.factory, f.client, "papers", f.root, "old-id"))
    assert result["after"]["title"] == "A Correct Title"
    assert result["point_count"] == 2 and not result["applied"]
    assert f.row.title == "Wrong Author Line" and f.client.writes == 0


def test_apply_preserves_paper_and_point_ids_content_and_writes_backup(fixture):
    f = fixture
    before_ids = set(f.client.data)
    path = f.root / "backup.json"
    result = asyncio.run(repair.repair_paper_metadata(f.factory, f.client, "papers", f.root, "old-id", apply=True, backup_path=path))
    assert result["applied"] and f.row.paper_id == "old-id"
    assert f.row.title == "A Correct Title" and f.row.authors == ["Alice", "Bob"]
    assert set(f.client.data) == before_ids
    assert f.client.data["point1"]["content"] == "original text"
    assert all(p["title"] == f.row.title and p["paper_id"] == "old-id" for p in f.client.data.values())
    backup = json.loads(path.read_text(encoding="utf-8"))
    assert backup["status"] == "completed"
    assert backup["before"]["title"] == "Wrong Author Line"


def test_commit_failure_restores_each_points_original_metadata_and_missing_keys(fixture):
    f = fixture
    f.session.fail_commit = True
    before = copy.deepcopy(f.client.data)
    path = f.root / "backup.json"
    with pytest.raises(RuntimeError, match="commit failed"):
        asyncio.run(repair.repair_paper_metadata(f.factory, f.client, "papers", f.root, "old-id", apply=True, backup_path=path))
    assert f.client.data == before
    assert json.loads(path.read_text(encoding="utf-8"))["status"] == "rolled_back"


def test_hash_mismatch_refuses_to_repair(fixture):
    f = fixture
    f.row.file_hash = "changed"
    with pytest.raises(ValueError, match="hash does not match"):
        asyncio.run(repair.repair_paper_metadata(f.factory, f.client, "papers", f.root, "old-id"))
    assert f.client.writes == 0


def test_cancellation_drains_external_write_and_sql_commit_before_returning(fixture):
    from threading import Event
    f = fixture
    started, release = Event(), Event()
    original = f.client.set_payload
    def delayed(**kwargs):
        original(**kwargs)
        started.set()
        assert release.wait(3)
    f.client.set_payload = delayed
    path = f.root / "backup.json"
    async def scenario():
        task = asyncio.create_task(repair.repair_paper_metadata(
            f.factory, f.client, "papers", f.root, "old-id", apply=True, backup_path=path,
        ))
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(scenario())
    assert json.loads(path.read_text(encoding="utf-8"))["status"] == "completed"
    assert f.row.title == "A Correct Title"
    assert all(point["title"] == f.row.title for point in f.client.data.values())

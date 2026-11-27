"""Real spawn smoke tests with explicitly injected offline capacity."""
from contextlib import asynccontextmanager
import fitz
import pytest
from app.services.pdf_process import run_pdf
from app.services.parser_resources import ParserLimits, ParserResourceError


class OfflineResources:
    def __init__(self):
        self.active = 0

    @asynccontextmanager
    async def capacity(self, kind, owner, limits):
        assert kind == "cpu"
        self.active += 1
        try:
            yield
        finally:
            self.active -= 1


def expanding_workspace_child(connection, operation, path, root, state, values, parent_pid):
    """A slow native-writer stand-in whose unfinished output must be supervised."""
    import time
    from pathlib import Path
    time.sleep(.7)
    with (Path(root) / "growing.part").open("wb") as handle:
        while True:
            handle.write(b"x" * 128)
            handle.flush()
            time.sleep(.2)


@pytest.mark.asyncio
async def test_spawn_inspection_and_preparation(tmp_path):
    source = tmp_path / "sample.pdf"
    with fitz.open() as doc:
        for number in range(3):
            doc.new_page().insert_text((50, 50), f"Page {number + 1}")
        doc.save(source)
    provider = OfflineResources()
    limits = ParserLimits(batch_pdf_pages=2, pdf_timeout=30)
    paper = await run_pdf("inspect", source, limits=limits, resources=provider)
    assert paper.file_hash and not paper.full_text
    result = await run_pdf("prepare", source, root=tmp_path / "parsed",
        state={"strategy": "split_only"}, limits=limits, resources=provider)
    assert [(b["start_page"], b["end_page"]) for b in result["batches"]] == [(1, 2), (3, 3)]
    assert provider.active == 0


@pytest.mark.asyncio
async def test_timeout_reaps_child_and_releases_capacity(tmp_path):
    source = tmp_path / "unused.pdf"
    source.write_bytes(b"invalid")
    provider = OfflineResources()
    with pytest.raises(ParserResourceError, match="pdf_process_timeout"):
        await run_pdf("inspect", source, limits=ParserLimits(pdf_timeout=.001), resources=provider)
    assert provider.active == 0


@pytest.mark.asyncio
async def test_invalid_pdf_failure_is_propagated(tmp_path):
    source = tmp_path / "invalid.pdf"
    source.write_bytes(b"not a PDF")
    with pytest.raises(ValueError, match="Cannot open PDF"):
        await run_pdf("inspect", source, limits=ParserLimits(pdf_timeout=30), resources=OfflineResources())


def test_workspace_counter_includes_external_source_and_nested_files(tmp_path):
    from app.services.pdf_process import _workspace_size
    root = tmp_path / "workspace"
    (root / "nested").mkdir(parents=True)
    (root / "nested" / "batch.pdf").write_bytes(b"12345")
    source = tmp_path / "source.pdf"
    source.write_bytes(b"123")
    assert _workspace_size(root, source) == 8
    assert _workspace_size(root, root / "nested" / "batch.pdf") == 5


def test_workspace_counter_does_not_follow_symlinks(tmp_path):
    from app.services.pdf_process import _workspace_size
    root = tmp_path / "workspace"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "large").write_bytes(b"x" * 100)
    source = tmp_path / "source.pdf"
    source.write_bytes(b"pdf")
    try:
        (root / "linked").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("OS does not allow directory symlinks")
    assert _workspace_size(root, source) == 3


@pytest.mark.asyncio
async def test_workspace_watchdog_terminates_spawn_and_releases_capacity(tmp_path):
    import multiprocessing
    source = tmp_path / "sample.pdf"
    with fitz.open() as doc:
        doc.new_page().insert_text((50, 50), "Page")
        doc.save(source)
    root = tmp_path / "parsed"
    root.mkdir()
    (root / "intermediate.part").write_bytes(b"x" * 100)
    provider = OfflineResources()
    before = {child.pid for child in multiprocessing.active_children()}
    with pytest.raises(ParserResourceError, match="parser_workspace_exceeded") as error:
        await run_pdf("prepare", source, root=root, limits=ParserLimits(
            workspace_bytes=source.stat().st_size + 50, pdf_timeout=30), resources=provider)
    assert error.value.status_code == 507
    assert provider.active == 0
    assert {child.pid for child in multiprocessing.active_children()} <= before


@pytest.mark.asyncio
async def test_workspace_watchdog_stops_in_progress_expansion(monkeypatch, tmp_path):
    import multiprocessing
    from app.services import pdf_process
    monkeypatch.setattr(pdf_process, "_child", expanding_workspace_child)
    source = tmp_path / "source.pdf"
    source.write_bytes(b"pdf")
    root = tmp_path / "parsed"
    root.mkdir()
    provider = OfflineResources()
    before = {child.pid for child in multiprocessing.active_children()}
    with pytest.raises(ParserResourceError, match="parser_workspace_exceeded"):
        await run_pdf("prepare", source, root=root, limits=ParserLimits(
            workspace_bytes=100, pdf_timeout=30), resources=provider)
    assert (root / "growing.part").stat().st_size >= 128
    assert provider.active == 0
    assert {child.pid for child in multiprocessing.active_children()} <= before

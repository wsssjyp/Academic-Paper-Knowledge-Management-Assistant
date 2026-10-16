from types import SimpleNamespace
from unittest.mock import AsyncMock
import hashlib
import zipfile
import pytest
from app.workspaces.material_reader import read_material_file, material_path, read_selected_material, check_archive
from app.mcp_tools.arguments import MaterialReadArgs
from app.mcp_tools.contracts import ToolFailure
from app.config import settings

def test_text_pagination(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("first line\nsecond line\n", encoding="utf-8")
    cursor = None
    snippets = []
    while True:
        page = read_material_file(path, material_id="m", filename=path.name, cursor=cursor, max_chars=4)
        snippets += [item["snippet"] for item in page["evidence"]]
        assert all("line" in item["metadata"]["location"] for item in page["evidence"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert "".join(snippets) == path.read_text()

def test_office_and_pdf_locations(tmp_path):
    from docx import Document
    from openpyxl import Workbook
    import fitz
    document = Document()
    document.add_paragraph("paragraph evidence")
    document.add_table(rows=1, cols=1).cell(0, 0).text = "table evidence"
    path = tmp_path / "material.docx"
    document.save(path)
    result = read_material_file(path, material_id="m", filename=path.name)
    assert any(e["metadata"]["location"].get("paragraph") == 1 for e in result["evidence"])
    assert any(e["metadata"]["location"].get("table") == 1 for e in result["evidence"])
    workbook = Workbook()
    workbook.active["A1"] = "=1+1"
    workbook.active["B1"] = "value"
    path = tmp_path / "material.xlsx"
    workbook.save(path)
    result = read_material_file(path, material_id="m", filename=path.name)
    assert "cache missing" in result["evidence"][0]["snippet"]
    assert result["evidence"][1]["metadata"]["location"]["cell"] == "B1"
    path = tmp_path / "paper.pdf"
    with fitz.open() as pdf:
        pdf.new_page().insert_text((50, 50), "Page evidence")
        pdf.save(path)
    assert read_material_file(path, material_id="m", filename=path.name)["evidence"][0]["metadata"]["location"] == {"page": 1}

def test_path_hash_escape_and_no_mkdir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "workspace_storage_dir", str(tmp_path))
    row = SimpleNamespace(id="m", filename="material.txt", sha256=hashlib.sha256(b"hello").hexdigest())
    owner = hashlib.sha256(b"user").hexdigest()
    inputs = tmp_path / owner / "project" / "inputs"
    inputs.mkdir(parents=True)
    (inputs / "m.txt").write_bytes(b"hello")
    assert material_path("user", "project", row).is_file()
    row.sha256 = "wrong"
    with pytest.raises(ToolFailure, match="hash"):
        material_path("user", "project", row)
    with pytest.raises(ToolFailure, match="path"):
        material_path("user", "../other", row)
    with pytest.raises(ToolFailure):
        material_path("user", "missing", row)
    assert not (tmp_path / owner / "missing").exists()

@pytest.mark.asyncio
async def test_selection_and_ownership():
    args = MaterialReadArgs(material_id="m")
    run = SimpleNamespace(user_id="u", input_json={"project_id": "p", "research_options": {}})
    session = SimpleNamespace(get=AsyncMock())
    with pytest.raises(ToolFailure, match="selected"):
        await read_selected_material(session, run, args)
    session.get.assert_not_called()
    run.input_json["research_options"]["selected_material_ids"] = ["m"]
    session.get.side_effect = [SimpleNamespace(user_id="other"), SimpleNamespace(project_id="p")]
    with pytest.raises(ToolFailure, match="owned"):
        await read_selected_material(session, run, args)

@pytest.mark.parametrize("suffix", [".png", ".bad", ".docx"])
def test_unsupported_or_corrupt(tmp_path, suffix):
    path = tmp_path / ("material" + suffix)
    path.write_bytes(b"broken")
    with pytest.raises(ToolFailure):
        read_material_file(path, material_id="m", filename=path.name)

def test_zip_limit(tmp_path, monkeypatch):
    import app.workspaces.material_reader as reader
    path = tmp_path / "unsafe.docx"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("large.xml", "x" * 100)
    monkeypatch.setattr(reader, "MAX_EXPANDED_BYTES", 10)
    with pytest.raises(ToolFailure, match="expansion"):
        check_archive(path)

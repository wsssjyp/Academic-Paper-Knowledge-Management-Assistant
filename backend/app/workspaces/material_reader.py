"""Bounded, read-only material extraction with verifiable source locations."""
from __future__ import annotations
import hashlib
import zipfile
from pathlib import Path
from typing import Any
from app.config import settings
from app.mcp_tools.contracts import ToolFailure
from app.models.workspace import WorkspaceMaterial, WorkspaceProject

TEXT_TYPES = {".txt", ".md", ".tex", ".bib", ".csv", ".json"}
MAX_EXPANDED_BYTES = 100 * 1024 * 1024
MAX_RECORDS = 100_000

def material_path(user_id: str, project_id: str, material) -> Path:
    if any(not value or any(char in value for char in ("/", "\\", ":")) or value in {".", ".."} for value in (project_id, material.id)):
        raise ToolFailure("forbidden", "Invalid material storage path")
    root = Path(settings.workspace_storage_dir).absolute()
    owner = hashlib.sha256(user_id.encode()).hexdigest()
    path = root / owner / project_id / "inputs" / (material.id + Path(material.filename).suffix.lower())
    if not path.absolute().is_relative_to(root) or any(part in {"..", "."} for part in (project_id, material.id)):
        raise ToolFailure("forbidden", "Invalid material storage path")
    for component in (path, *path.parents):
        if component.is_symlink():
            raise ToolFailure("forbidden", "Symlink in material path")
        if component == root:
            break
    if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
        raise ToolFailure("not_found", "Material file unavailable")
    if path.stat().st_size > int(getattr(settings, "workspace_material_max_bytes", 50 * 1024 * 1024)):
        raise ToolFailure("result_too_large", "Material exceeds configured size limit")
    if hashlib.sha256(path.read_bytes()).hexdigest() != material.sha256:
        raise ToolFailure("material_changed", "Material hash mismatch")
    return path

def check_archive(path: Path) -> None:
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries) > 10_000 or sum(item.file_size for item in entries) > MAX_EXPANDED_BYTES:
            raise ToolFailure("result_too_large", "Office archive expansion exceeds limit")
        for item in entries:
            if item.flag_bits & 1 or (item.file_size > 1_000_000 and item.file_size > max(item.compress_size, 1) * 1000):
                raise ToolFailure("invalid_material", "Unsafe Office archive")

def extract_records(path: Path):
    suffix = path.suffix.lower()
    if suffix in TEXT_TYPES:
        for number, line in enumerate(path.read_text(encoding="utf-8-sig", errors="replace").splitlines(), 1):
            yield {"line": number}, line
    elif suffix == ".pdf":
        import fitz
        with fitz.open(path) as document:
            if document.needs_pass:
                raise ToolFailure("invalid_material", "Encrypted PDF is unsupported")
            for number, page in enumerate(document, 1):
                yield {"page": number}, page.get_text()
    elif suffix == ".docx":
        check_archive(path)
        from docx import Document
        document = Document(path)
        for number, paragraph in enumerate(document.paragraphs, 1):
            yield {"paragraph": number}, paragraph.text
        for table_number, table in enumerate(document.tables, 1):
            for row_number, row in enumerate(table.rows, 1):
                for column, cell in enumerate(row.cells, 1):
                    yield {"table": table_number, "row": row_number, "column": column}, cell.text
    elif suffix == ".xlsx":
        check_archive(path)
        from openpyxl import load_workbook
        values = load_workbook(path, read_only=True, data_only=True, keep_links=False)
        formulas = load_workbook(path, read_only=True, data_only=False, keep_links=False)
        try:
            for sheet, formula_sheet in zip(values, formulas):
                if (sheet.max_row or 0) * (sheet.max_column or 0) > MAX_RECORDS:
                    raise ToolFailure("result_too_large", "Worksheet exceeds cell limit")
                scanned = 0
                for row, formula_row in zip(sheet.iter_rows(), formula_sheet.iter_rows()):
                    scanned += len(row)
                    if scanned > MAX_RECORDS:
                        raise ToolFailure("result_too_large", "Worksheet exceeds cell limit")
                    for cell, formula in zip(row, formula_row):
                        value = cell.value
                        if formula.data_type == "f" and value is None:
                            value = "[Formula cache missing; formula was not executed]"
                        if value is not None:
                            yield {"sheet": sheet.title, "cell": cell.coordinate}, str(value)
        finally:
            values.close()
            formulas.close()
    else:
        raise ToolFailure("unsupported_material", "This attachment type is preserved but content reading is unsupported")

def read_material_file(path: Path, *, material_id: str, filename: str, cursor: str | None = None, max_chars: int = 8000) -> dict[str, Any]:
    try:
        offset = int(cursor or "0")
        if offset < 0 or offset > MAX_EXPANDED_BYTES:
            raise ValueError()
    except ValueError:
        raise ToolFailure("invalid_arguments", "Invalid material cursor") from None
    max_chars = min(max(max_chars, 1), 12000)
    evidence = []
    consumed = 0
    budget = max_chars
    more = False
    try:
        records = iter(extract_records(path))
        for index, (location, content) in enumerate(records):
            if index >= MAX_RECORDS:
                raise ToolFailure("result_too_large", "Material has too many records")
            content = content + "\n"
            length = len(content)
            if consumed + length <= offset:
                consumed += length
                continue
            start = max(offset - consumed, 0)
            snippet = content[start:start + budget]
            if snippet:
                evidence.append({"id": f"material:{material_id}:{consumed + start}", "type": "project_material",
                    "title": filename, "snippet": snippet, "metadata": {"material_id": material_id,
                    "location": location, "offset": start}})
                budget -= len(snippet)
            consumed += length
            if budget == 0:
                more = start + len(snippet) < length or next(records, None) is not None
                break
    except ToolFailure:
        raise
    except Exception as exc:
        raise ToolFailure("invalid_material", "Material could not be parsed") from exc
    count = max_chars - budget
    return {"material_id": material_id, "filename": filename, "evidence": evidence,
            "next_cursor": str(offset + count) if more else None}

async def read_selected_material(session, run, args):
    options = run.input_json.get("research_options") or {}
    project_id = run.input_json.get("project_id")
    if args.material_id not in options.get("selected_material_ids", []) or not project_id:
        raise ToolFailure("forbidden", "Material was not selected for this run")
    project = await session.get(WorkspaceProject, project_id)
    material = await session.get(WorkspaceMaterial, args.material_id)
    if project is None or project.user_id != run.user_id or material is None or material.project_id != project_id:
        raise ToolFailure("forbidden", "Material is outside the owned project")
    import asyncio
    path = await asyncio.to_thread(material_path, run.user_id, project_id, material)
    return await asyncio.to_thread(read_material_file, path, material_id=material.id,
        filename=material.filename, cursor=args.cursor, max_chars=args.max_chars)

"""Paper upload and management API."""

import logging
import uuid
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, UploadFile

from app.config import settings
from app.models.paper import ParsedPaper
from app.services.parser import parse_pdf

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/papers", tags=["papers"])

# In-memory dedup registry (phase 1 — will be replaced by Neo4j in phase 3)
_dedup_registry: dict[str, str] = {}  # dedup_key -> paper_id


def _validate_pdf(file: UploadFile) -> None:
    """Raise 422 if the uploaded file is not a PDF."""
    content_type = file.content_type or ""
    if "pdf" not in content_type.lower() and not (
        file.filename and file.filename.lower().endswith(".pdf")
    ):
        raise HTTPException(
            status_code=422,
            detail="File is not a valid PDF. Please upload a .pdf file.",
        )


@router.post("/upload", response_model=ParsedPaper)
async def upload_paper(file: UploadFile = File(...)) -> ParsedPaper:
    """Upload a PDF paper and return its parsed metadata."""
    _validate_pdf(file)

    upload_dir = settings.upload_path
    upload_dir.mkdir(parents=True, exist_ok=True)

    # Save to a temp path first
    temp_name = f"{uuid.uuid4().hex}.pdf"
    temp_path = upload_dir / temp_name
    try:
        content = await file.read()
        temp_path.write_bytes(content)
    except Exception as exc:
        logger.error("Failed to save upload: %s", exc)
        raise HTTPException(status_code=500, detail="Failed to save uploaded file.")

    # Parse immediately to get paper_id and dedup_key
    try:
        paper = parse_pdf(temp_path)
    except ValueError as exc:
        logger.warning("PDF parse error: %s", exc)
        temp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail=str(exc))

    # Dedup check
    if paper.dedup_key in _dedup_registry:
        temp_path.unlink(missing_ok=True)
        existing_id = _dedup_registry[paper.dedup_key]
        raise HTTPException(
            status_code=400,
            detail=f"Duplicate paper detected. Existing paper_id: {existing_id}",
        )

    # Rename to proper paper_id filename and register
    final_path = upload_dir / f"{paper.paper_id}.pdf"
    temp_path.rename(final_path)
    paper.filename = final_path.name
    _dedup_registry[paper.dedup_key] = paper.paper_id

    logger.info("Uploaded and parsed paper: %s (%s)", paper.title, paper.paper_id)
    return paper


@router.get("", response_model=list[ParsedPaper])
async def list_papers() -> list[ParsedPaper]:
    """List all uploaded papers.  Phase 1 stub — returns empty."""
    return []

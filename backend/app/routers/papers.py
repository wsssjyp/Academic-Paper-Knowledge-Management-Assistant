"""Paper upload and management API."""

import logging
import uuid

from fastapi import APIRouter, File, HTTPException, UploadFile

from app.config import settings
from app.models.paper import ParsedPaper
from app.services.parser import parse_pdf
from app.services.graph_store import graph_store

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/papers", tags=["papers"])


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

    # Dedup check against persisted graph data.
    existing_paper = await graph_store.find_paper_by_dedup_key(paper.dedup_key)
    if existing_paper:
        temp_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=400,
            detail=(
                f"Duplicate paper detected. Existing paper_id: "
                f"{existing_paper.get('paper_id', paper.paper_id)}"
            ),
        )

    final_path = upload_dir / f"{paper.paper_id}.pdf"
    if final_path.exists():
        temp_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=400,
            detail=(
                f"Duplicate paper detected. Existing paper_id: "
                f"{paper.paper_id}"
            ),
        )

    # Rename to proper paper_id filename
    temp_path.rename(final_path)
    paper.filename = final_path.name
    logger.info("Uploaded and parsed paper: %s (%s)", paper.title, paper.paper_id)

    # === 完整 pipeline：标签提取 → 图谱写入 → 向量写入 ===
    from app.services.tag_extractor import extract_tags
    from app.services.vector_store import vector_store

    # 1. LLM 标签提取
    tags = None
    try:
        tags = extract_tags(paper)
        paper.tags = tags
    except Exception as exc:
        logger.error("Tag extraction failed for paper %s: %s", paper.paper_id, exc)
        paper.tags = None

    # 2. 写入 Neo4j 图谱（标签提取失败时跳过图谱写入）
    if tags is not None:
        try:
            await graph_store.create_paper(paper, tags)
        except Exception as exc:
            logger.error("Neo4j write failed for paper %s: %s", paper.paper_id, exc)

    # 3. 写入 Qdrant dense + sparse 向量（失败不阻塞）
    try:
        vector_store.index_paper(paper)
    except Exception as exc:
        logger.error("Qdrant write failed for paper %s: %s", paper.paper_id, exc)

    return paper


@router.get("", response_model=list[ParsedPaper])
async def list_papers() -> list[ParsedPaper]:
    """List uploaded papers from the graph."""
    return await graph_store.list_papers()

"""Read one paragraph, chunk, or page from an uploaded paper."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import fitz
from pydantic import BaseModel, Field, field_validator

from app.agent.tools.base import (
    BaseTool,
    IdempotencyStrategy,
    RecoveryStrategy,
    ToolExecutionError,
    ToolMetadata,
    ToolResult,
    ToolRiskLevel,
    ToolValidationError,
)
from app.agent.tools.evidence import paper_read_evidence
from app.config import settings
from app.services.parser import parse_pdf

PAPER_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,255}$")


class PaperReadArgs(BaseModel):
    paper_id: str
    page: int | None = Field(default=None, ge=1)
    chunk_index: int | None = Field(default=None, ge=0)
    max_chars: int = Field(default=12_000, ge=1, le=50_000)

    @field_validator("paper_id")
    @classmethod
    def validate_paper_id(cls, value: str) -> str:
        if not PAPER_ID_PATTERN.fullmatch(value.strip()):
            raise ValueError(
                "paper_id must be a concrete safe filename stem",
            )
        return value.strip()


class PaperReadTool(BaseTool[PaperReadArgs]):
    metadata = ToolMetadata(
        name="paper_read",
        description="Read a page, chunk, or excerpt from one uploaded paper.",
        args_model=PaperReadArgs,
        read_only=True,
        side_effect=False,
        risk_level=ToolRiskLevel.LOW,
        idempotency_strategy=IdempotencyStrategy.ACTION_ID,
        recovery_strategy=RecoveryStrategy.RETRY,
        timeout_ms=15_000,
        max_retries=1,
        evidence_supported=True,
        cost_estimate=0.0,
    )
    evidence_extractor = paper_read_evidence

    def __init__(self, upload_dir: str | Path | None = None) -> None:
        self.upload_dir = Path(
            upload_dir if upload_dir is not None else settings.upload_path
        ).resolve()

    async def execute(self, args: PaperReadArgs) -> ToolResult:
        path = self.upload_dir / f"{args.paper_id}.pdf"
        if not path.exists():
            raise ToolExecutionError(
                f"paper file not found: {args.paper_id}",
                details={"paper_id": args.paper_id},
            )

        if args.page is not None:
            text, title = await asyncio.to_thread(self._read_page, path, args.page)
            chunk_id = None
            page = args.page
        else:
            paper = await asyncio.to_thread(parse_pdf, path)
            title = paper.title
            if args.chunk_index is not None:
                if args.chunk_index >= len(paper.chunks):
                    raise ToolValidationError(
                        "chunk_index is outside the paper chunk range",
                        details={
                            "paper_id": args.paper_id,
                            "chunk_index": args.chunk_index,
                            "chunk_count": len(paper.chunks),
                        },
                    )
                text = paper.chunks[args.chunk_index]
                chunk_id = f"{args.paper_id}:chunk:{args.chunk_index}"
            else:
                text = paper.full_text[: args.max_chars]
                chunk_id = f"{args.paper_id}:excerpt"
            page = None

        text = text.strip()
        if not text:
            raise ToolExecutionError(
                "paper contains no readable text",
                details={"paper_id": args.paper_id},
            )
        return ToolResult(
            data={
                "paper_id": args.paper_id,
                "title": title,
                "page": page,
                "chunk_id": chunk_id,
                "text": text,
                "excerpt": text[: args.max_chars],
            },
            summary=f"Read {args.paper_id}",
        )

    @staticmethod
    def _read_page(path: Path, page_number: int) -> tuple[str, str]:
        document = fitz.open(str(path))
        try:
            if page_number > document.page_count:
                raise ToolValidationError(
                    "page is outside the paper page range",
                    details={"page": page_number},
                )
            text = document.load_page(page_number - 1).get_text()
            title = ""
            if document.page_count:
                first_page = document.load_page(0).get_text().splitlines()
                title = next(
                    (line.strip() for line in first_page if line.strip()),
                    path.stem,
                )
            return text, title
        finally:
            document.close()

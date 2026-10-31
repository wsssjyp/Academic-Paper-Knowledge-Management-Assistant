"""Run isolated real protocol/model smoke; never writes the application library.

Usage: python scripts/verify_mineru_smoke.py --output <new-directory> [--pdf sample.pdf]
This is a smoke check, not the real-paper quality/large-file acceptance matrix.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings
from app.services.mineru import parse_document
from app.services.semantic_chunking import enrich_paper, serialize_evidence


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--pdf", type=Path)
    parser.add_argument("--resume", action="store_true", help="resume the known task in this isolated directory")
    args = parser.parse_args()
    root = args.output.resolve()
    if args.resume:
        if not root.is_dir():
            raise ValueError("resume directory is missing")
    else:
        root.mkdir(parents=True, exist_ok=False)
    settings.upload_dir = str(root)
    settings.mineru_batch_timeout = 120
    source = args.pdf
    if source is None:
        import fitz
        source = root / "synthetic.pdf"
        if not args.resume:
            with fitz.open() as doc:
                page = doc.new_page()
                page.insert_text((72, 72), "A Synthetic Retrieval Study", fontsize=18)
                page.insert_text((72, 115), "Abstract", fontsize=14)
                page.insert_text((72, 140), "We examine retrieval over a small synthetic document collection.")
                page.insert_text((72, 185), "1 Introduction", fontsize=14)
                page.insert_text((72, 210), "This document is an isolated protocol test. It reports no empirical result.")
                doc.set_metadata({"title": "A Synthetic Retrieval Study"})
                doc.save(source)
    result = {"fixture": "provided" if args.pdf else "synthetic", "status": "running"}
    started = time.monotonic()
    try:
        paper = await parse_document(source)
        result["mineru"] = "passed"
        paper = await enrich_paper(paper)
        for content, metadata in zip(paper.chunks, paper.chunk_metadata, strict=True):
            serialize_evidence(content, metadata)
        result.update(status="passed", model_prefixes="passed", chunks=len(paper.chunks), paper_id=paper.paper_id)
    except Exception as exc:
        result.update(status="failed", error_type=type(exc).__name__)
    finally:
        result["elapsed_seconds"] = round(time.monotonic() - started, 2)
        (root / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(result, ensure_ascii=True))
    if result["status"] != "passed":
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())

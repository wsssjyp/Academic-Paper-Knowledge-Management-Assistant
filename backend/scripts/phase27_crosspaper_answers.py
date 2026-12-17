"""Generate paired answers to a frozen retrieval report, without gold injection.

This is retrieval + controlled generation, not autonomous Agent tool selection.
Gold answers are never sent to the model. Citations are checked for identity and
paper coverage, not automatically certified as supporting every natural claim.
"""
import argparse
import asyncio
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from openai import AsyncOpenAI
from sqlalchemy import select

from app.config import settings
from app.db import close_db, session_scope
from app.maintenance.graph_eval import Dataset, verify_review_sources
from app.models.orm import Paper, PaperChunk
from app.services.graph_retrieval import SEARCHABLE_STATUSES
from scripts.phase27_quality_pilot import answer


def citation_coverage(result, case, paper_by_chunk):
    cited = {item["evidence_id"] for item in result.get("citations", [])}
    papers = {paper_by_chunk[key] for key in cited if key in paper_by_chunk}
    required = set(case.required_paper_ids)
    return {"cited_paper_ids": sorted(papers), "missing_cited_paper_ids": sorted(required - papers),
        "all_required_papers_cited": bool(required) and required <= papers,
        "gold_evidence_citation_recall": len(cited & set(case.evidence_ids)) / len(case.evidence_ids),
        "all_gold_evidence_cited": set(case.evidence_ids) <= cited}


async def run(dataset, retrieval, review, output):
    if any(not case.required_paper_ids for case in dataset.cases):
        raise ValueError("This answer harness requires explicit multi-paper cases")
    digest = hashlib.sha256(dataset.model_dump_json().encode()).hexdigest()
    if retrieval["dataset_sha256"] != digest or review["dataset_sha256"] != digest:
        raise ValueError("Retrieval/review fingerprints must match the answer dataset")
    if retrieval["evaluation_mode"] != "query_only_retrieval":
        raise ValueError("Cross-paper answer acceptance requires query-only retrieval")
    indexed = {row["id"]: row for row in retrieval["cases"]}
    if len(indexed) != len(retrieval["cases"]) or set(indexed) != {case.id for case in dataset.cases}:
        raise ValueError("Retrieval cases must exactly match the dataset")
    await verify_review_sources(review)
    identifiers = {key for row in retrieval["cases"] if "error" not in row
        for variant in ("baseline", "graph") for key in row[variant]["chunk_ids"]}
    async with session_scope() as session:
        records = (await session.execute(select(PaperChunk).join(Paper, Paper.paper_id == PaperChunk.paper_id).where(
            PaperChunk.chunk_id.in_(identifiers), Paper.status.in_(SEARCHABLE_STATUSES)))).scalars().all()
    chunks = {row.chunk_id: row.content for row in records}
    paper_by_chunk = {row.chunk_id: row.paper_id for row in records}
    if identifiers - set(chunks):
        raise ValueError("Retrieved source is no longer available; do not generate from stale snapshots")
    report = {"status": "running", "dataset_sha256": digest, "corpus_snapshot": dataset.corpus_snapshot,
        "evaluated_at": datetime.now(timezone.utc).isoformat(), "model": settings.chat_model,
        "embedding_model": settings.embedding_model, "generation": retrieval["generation"],
        "top_k": retrieval["top_k"], "evaluation_mode": "query_only_retrieval_plus_controlled_generation",
        "formal_acceptance": False, "independent_answer_review": "pending",
        "protocol": {"temperature": 0, "context_chars": 32000, "per_chunk_chars": 8000,
            "max_completion_tokens_per_attempt": 4096, "summary_chars": 400, "parallel_requests": 2,
            "provider_timeout_seconds": 60, "provider_max_retries": 0, "max_format_corrections": 2},
        "source_content_sha256": {key: hashlib.sha256(text.encode()).hexdigest() for key, text in chunks.items()},
        "cases": [{"id": case.id, "query": case.query, "reasoning_type": case.reasoning_type,
            "required_paper_ids": case.required_paper_ids, "evidence_ids": case.evidence_ids,
            "retrieval": indexed[case.id], "baseline": {}, "graph": {}} for case in dataset.cases]}
    def save():
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    save()
    slots = asyncio.Semaphore(2)
    async with AsyncOpenAI(api_key=settings.resolved_chat_api_key, base_url=settings.chat_base_url,
                           timeout=60, max_retries=0) as client:
        async def generate(case, target, variant):
            if "error" in indexed[case.id]:
                target[variant] = {"error": "retrieval_failed"}
                save()
                return
            async with slots:
                try:
                    result = await answer(client, case.query, indexed[case.id][variant]["chunk_ids"], chunks,
                        context_chars=32000, per_chunk_chars=8000, max_tokens=4096, summary_chars=400)
                    result.update(citation_coverage(result, case, paper_by_chunk))
                    target[variant] = result
                except Exception as exc:
                    target[variant] = {"error": type(exc).__name__}
                save()
                print(f"answered={case.id} variant={variant} valid={target[variant].get('reference_valid', False)}", flush=True)
        await asyncio.gather(*(generate(case, target, variant)
            for case, target in zip(dataset.cases, report["cases"], strict=True) for variant in ("baseline", "graph")))
    for row in report["cases"]:
        row["identical_contexts"] = row["baseline"].get("context", {}).get("text") == row["graph"].get("context", {}).get("text")
    report["status"] = "completed"
    report["summary"] = {}
    for variant in ("baseline", "graph"):
        outputs = [row[variant] for row in report["cases"]]
        report["summary"][variant] = {"cases": len(outputs),
            "errors": sum(bool(row.get("error")) for row in outputs),
            "reference_valid": sum(bool(row.get("reference_valid")) for row in outputs),
            "first_attempt_reference_valid": sum(bool((row.get("attempts") or [{}])[0].get("reference_valid")) for row in outputs),
            "all_required_papers_cited": sum(bool(row.get("all_required_papers_cited")) for row in outputs),
            "all_gold_evidence_cited": sum(bool(row.get("all_gold_evidence_cited")) for row in outputs),
            "format_corrections": sum(row.get("corrections", 0) for row in outputs),
            "prompt_tokens": sum(row.get("prompt_tokens", 0) for row in outputs),
            "completion_tokens": sum(row.get("completion_tokens", 0) for row in outputs)}
    save()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("retrieval_report", type=Path)
    parser.add_argument("review_file", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Output already exists; select a new report path")
    dataset = Dataset.model_validate_json(args.dataset.read_text(encoding="utf-8"))
    async def execute():
        try:
            return await run(dataset, json.loads(args.retrieval_report.read_text(encoding="utf-8")),
                json.loads(args.review_file.read_text(encoding="utf-8")), args.output)
        finally:
            await close_db()
    report = asyncio.run(execute())
    print(json.dumps(report["summary"], ensure_ascii=False))
    if any(row["errors"] or row["reference_valid"] != row["cases"] for row in report["summary"].values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()

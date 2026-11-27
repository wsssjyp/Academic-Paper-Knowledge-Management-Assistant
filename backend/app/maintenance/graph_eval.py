"""Compare hybrid and graph-assisted retrieval against labeled paper evidence."""

import argparse
import asyncio
import hashlib
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from app.config import settings
from app.db import session_scope
from app.models.orm import Paper, PaperChunk
from app.services.graph_experiments import read_comparison
from app.services.graph_generation import active_generation, validate_generation
from app.services.graph_lineage import read_lineage
from app.services.graph_retrieval import SEARCHABLE_STATUSES, expand_chunks, wants_relations
from app.services.vector_store import vector_store

Category = Literal["lineage", "comparison", "related", "fact", "unanswerable"]
MINIMUMS = {"lineage": 15, "comparison": 15, "related": 10, "fact": 10, "unanswerable": 10}
MULTI_PAPER_TYPES = ("multi_paper_comparison", "cross_paper_synthesis", "cross_paper_lineage", "cross_paper_boundary")


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: str = Field(min_length=1, max_length=100)
    category: Category
    query: str = Field(min_length=1, max_length=2000)
    anchor_paper_id: str | None = Field(default=None, min_length=1, max_length=160)
    evidence_ids: list[str] = Field(max_length=100)
    reasoning_type: Literal["single_paper", "multi_paper_comparison", "cross_paper_synthesis",
                            "cross_paper_lineage", "cross_paper_boundary"] = "single_paper"
    required_paper_ids: list[str] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def validate_labels(self):
        if self.category in {"lineage", "comparison"} and not self.anchor_paper_id:
            raise ValueError("lineage and comparison cases require an anchor paper")
        if self.category != "unanswerable" and not self.evidence_ids:
            raise ValueError("answerable cases require labeled evidence")
        if len(set(self.evidence_ids)) != len(self.evidence_ids) or any(
            not key or len(key) > 220 for key in self.evidence_ids
        ):
            raise ValueError("evidence IDs must be valid and unique")
        if (len(set(self.required_paper_ids)) != len(self.required_paper_ids)
                or any(not key.strip() or len(key) > 160 for key in self.required_paper_ids)):
            raise ValueError("required paper IDs must be valid and unique")
        if self.reasoning_type != "single_paper":
            if len(self.required_paper_ids) < 2 or len(self.evidence_ids) < 2:
                raise ValueError("multi-paper cases require at least two papers and source evidence")
            if self.anchor_paper_id and self.anchor_paper_id not in self.required_paper_ids:
                raise ValueError("multi-paper anchor must belong to required papers")
        elif self.required_paper_ids:
            raise ValueError("required_paper_ids needs an explicit multi-paper reasoning type")
        return self


class Dataset(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    corpus_snapshot: str = Field(min_length=1, max_length=200)
    cases: list[Case] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_ids(self):
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("case IDs must be unique")
        return self


def require_formal_review(dataset, review):
    """Reject count-only, self-reviewed or changed datasets before paid queries."""
    if not isinstance(review, dict):
        raise ValueError("Review must be a JSON object")
    counts = {kind: sum(case.category == kind for case in dataset.cases) for kind in MINIMUMS}
    if any(counts[kind] < minimum for kind, minimum in MINIMUMS.items()):
        raise ValueError("Formal evaluation requires all category minimums")
    digest = hashlib.sha256(dataset.model_dump_json().encode()).hexdigest()
    if review.get("dataset_sha256") != digest:
        raise ValueError("Independent review does not match this dataset")
    if (review.get("status") != "approved" or review.get("held_out") is not True
            or not review.get("reviewer_id") or not review.get("author_id")
            or review["reviewer_id"] == review["author_id"]):
        raise ValueError("Formal evaluation requires approved independent review of a held-out dataset")
    records = review.get("cases", [])
    if (not isinstance(records, list) or any(not isinstance(r, dict) for r in records)
            or len(records) != len(dataset.cases) or len({r.get("case_id") for r in records}) != len(records)
            or {r.get("case_id") for r in records} != {c.id for c in dataset.cases}
            or any(r.get("decision") != "accepted" or not r.get("expected_answer") for r in records)):
        raise ValueError("Every formal case needs an accepted answer rubric")
    expected = {key for case in dataset.cases for key in case.evidence_ids}
    if set(review.get("evidence_sha256", {})) != expected:
        raise ValueError("Formal review must freeze every labeled evidence revision")


async def verify_review_sources(review):
    hashes = review["evidence_sha256"]
    async with session_scope() as session:
        rows = await session.execute(select(PaperChunk.chunk_id, PaperChunk.content).where(PaperChunk.chunk_id.in_(hashes)))
        current = {key: hashlib.sha256(content.encode()).hexdigest() for key, content in rows}
    if current != hashes:
        raise ValueError("Reviewed evidence is missing or has changed")


def ranked_ids(rows, limit):
    return list(dict.fromkeys(row["chunk_id"] for row in rows))[:limit]


def score(ids, labels):
    gold = set(labels)
    matched = gold.intersection(ids)
    return {
        "chunk_ids": ids,
        "recall": len(matched) / len(gold) if gold else None,
        "missed_evidence_ids": sorted(gold - matched),
    }


def score_case(rows, case, limit):
    ids = ranked_ids(rows, limit)
    result = score(ids, case.evidence_ids)
    if case.required_paper_ids:
        # Use authority-returned paper IDs, never guess an owner from ID syntax.
        retrieved = {row.get("paper_id") for row in rows if row["chunk_id"] in ids and row.get("paper_id")}
        required = set(case.required_paper_ids)
        result.update(paper_coverage_recall=len(required & retrieved) / len(required),
            missing_paper_ids=sorted(required - retrieved),
            all_required_papers_retrieved=required <= retrieved,
            complete_evidence=not result["missed_evidence_ids"])
    return result


async def validate_corpus(dataset):
    evidence = {key for case in dataset.cases for key in case.evidence_ids}
    anchors = {case.anchor_paper_id for case in dataset.cases if case.anchor_paper_id}
    async with session_scope() as session:
        sources = dict((await session.execute(select(PaperChunk.chunk_id, PaperChunk.paper_id).join(
            Paper, Paper.paper_id == PaperChunk.paper_id,
        ).where(PaperChunk.chunk_id.in_(evidence), Paper.status.in_(SEARCHABLE_STATUSES)))).all())
        found = set(sources)
        papers = set(await session.scalars(select(Paper.paper_id).where(
            Paper.paper_id.in_(anchors), Paper.status.in_(SEARCHABLE_STATUSES),
        )))
    if evidence - found or anchors - papers:
        raise ValueError(f"missing corpus evidence={sorted(evidence - found)} anchors={sorted(anchors - papers)}")
    for case in dataset.cases:
        if case.required_paper_ids and {sources[key] for key in case.evidence_ids} != set(case.required_paper_ids):
            raise ValueError(f"{case.id}: labeled evidence must cover exactly the declared required papers")


async def evaluate_case(case, generation, limit, *, use_anchor=True):
    start = monotonic()
    async with asyncio.timeout(30), session_scope() as session:
        baseline = await vector_store.hybrid_search(session, case.query, limit)
    baseline_ms = round((monotonic() - start) * 1000)

    start = monotonic()
    status = []
    extra = []
    async with asyncio.timeout(10), session_scope() as session:
        if use_anchor or wants_relations(case.query):
            expanded, coverage = await expand_chunks(session, baseline, limit, generation=generation, query=case.query)
        else:
            expanded, coverage = baseline, {"status": "not_requested"}
        status.append(coverage["status"])
        if use_anchor and case.category == "lineage" and case.anchor_paper_id:
            info, extra = await read_lineage(session, case.anchor_paper_id, depth=2, generation=generation)
            status.append(info["status"])
        if use_anchor and case.category == "comparison" and case.anchor_paper_id:
            info, extra = await read_comparison(session, case.anchor_paper_id, generation=generation)
            status.append(info["status"])
    graph_ms = round((monotonic() - start) * 1000)
    return {
        "id": case.id,
        "category": case.category,
        "reasoning_type": case.reasoning_type,
        "required_paper_ids": case.required_paper_ids,
        "rerank": baseline[0].get("rerank", {"status": "disabled"}) if baseline else {"status": "no_results"},
        "anchor_provided": bool(use_anchor and case.anchor_paper_id),
        "baseline": {**score_case(baseline, case, limit), "elapsed_ms": baseline_ms},
        "graph": {
            **score_case([*extra, *expanded], case, limit),
            "elapsed_ms": baseline_ms + graph_ms,
            "incremental_ms": graph_ms,
            "status": status,
        },
    }


def summarize(rows):
    def p95(values):
        ordered = sorted(values)
        return ordered[math.ceil(len(ordered) * 0.95) - 1] if ordered else None

    output = {}
    for category in (*MINIMUMS, "relations", "all", "multi_document", *MULTI_PAPER_TYPES):
        selected = [
            row for row in rows
            if category == "all" or row["category"] == category
            or (category == "relations" and row["category"] in {"lineage", "comparison", "related"})
            or (category == "multi_document" and row.get("reasoning_type") in MULTI_PAPER_TYPES)
            or (category in MULTI_PAPER_TYPES and row.get("reasoning_type") == category)
        ]
        successes = [row for row in selected if "error" not in row]
        scored = [row for row in successes if row["baseline"]["recall"] is not None]
        multi_selected = [row for row in selected if row.get("reasoning_type") in MULTI_PAPER_TYPES]
        multi_scored = [row for row in successes if "all_required_papers_retrieved" in row["baseline"]]
        output[category] = {
            "cases": len(selected),
            "errors": len(selected) - len(successes),
            "degraded": sum(
                any(status.endswith("unavailable") for status in row["graph"]["status"])
                for row in successes
            ),
            "scored": len(scored),
            "baseline_recall": sum(row["baseline"]["recall"] for row in scored) / len(scored) if scored else None,
            "graph_recall": sum(row["graph"]["recall"] for row in scored) / len(scored) if scored else None,
            "baseline_p95_ms": p95([row["baseline"]["elapsed_ms"] for row in successes]),
            "graph_p95_ms": p95([row["graph"]["elapsed_ms"] for row in successes]),
            "graph_incremental_p95_ms": p95([row["graph"]["incremental_ms"] for row in successes]),
            "multi_paper_cases": len(multi_selected),
            # Failed cases remain in these denominators; retrieving one source
            # cannot count as a completed cross-paper question.
            **{f"{variant}_{metric}_rate": sum(bool(row[variant].get(metric)) for row in multi_scored) / len(multi_selected)
               if multi_selected else None
               for variant in ("baseline", "graph")
               for metric in ("all_required_papers_retrieved", "complete_evidence")},
        }
    return output


async def run(dataset, limit, generation, *, use_anchor=True, review=None):
    if review is not None:
        require_formal_review(dataset, review)
        await verify_review_sources(review)
    await validate_corpus(dataset)
    if generation is None:
        async with session_scope() as session:
            generation = await active_generation(session)
    generation = validate_generation(generation)
    rows = []
    for case in dataset.cases:
        try:
            rows.append(await evaluate_case(case, generation, limit, use_anchor=use_anchor))
        except Exception as exc:
            rows.append({"id": case.id, "category": case.category, "reasoning_type": case.reasoning_type,
                         "required_paper_ids": case.required_paper_ids, "error": type(exc).__name__})
    summary = summarize(rows)
    return {
        "corpus_snapshot": dataset.corpus_snapshot, "generation": generation, "top_k": limit,
        "evaluation_mode": "given_anchor" if use_anchor else "query_only_retrieval",
        "retrieval_pipeline": {"embedding_model": settings.embedding_model,
            "rerank_enabled": settings.rerank_enabled, "rerank_model": settings.rerank_model,
            "rerank_candidate_limit": settings.rerank_candidate_limit},
        "dataset_sha256": hashlib.sha256(dataset.model_dump_json().encode()).hexdigest(),
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
        "category_shortfalls": {
            kind: minimum - summary[kind]["cases"]
            for kind, minimum in MINIMUMS.items() if summary[kind]["cases"] < minimum
        },
        "summary": summary, "cases": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--generation")
    parser.add_argument("--top-k", type=int, default=16)
    parser.add_argument("--query-only", action="store_true", help="Do not supply labeled anchor papers to retrieval (not an Agent end-to-end test)")
    parser.add_argument("--formal", action="store_true", help="Require independent held-out review and frozen evidence revisions")
    parser.add_argument("--review-file", type=Path)
    parser.add_argument("--output", type=Path, help="Write JSON separately from provider/service logs")
    args = parser.parse_args()
    if not 2 <= args.top_k <= 30:
        parser.error("--top-k must be between 2 and 30")
    try:
        dataset = Dataset.model_validate_json(args.dataset.read_text(encoding="utf-8"))
        review = None
        if args.formal:
            if not args.review_file:
                raise ValueError("--formal requires --review-file")
            review = json.loads(args.review_file.read_text(encoding="utf-8"))
            require_formal_review(dataset, review)
        if args.generation is not None:
            validate_generation(args.generation)
        report = asyncio.run(run(dataset, args.top_k, args.generation, use_anchor=not args.query_only, review=review))
        report["formal_review_passed"] = args.formal
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if args.output:
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"evaluated={len(report['cases'])} formal_review_passed={args.formal}")
    else:
        print(json.dumps(report, ensure_ascii=True, indent=2))
    if report["summary"]["all"]["errors"] or report["summary"]["all"]["degraded"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

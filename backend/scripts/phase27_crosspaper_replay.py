"""Reconstruct the frozen case-03 candidate display from the isolated corpus."""

import argparse
import asyncio
import json
import os
from hashlib import sha256
from pathlib import Path

from sqlalchemy import select

from app.config import settings
from app.db import close_db, session_scope
from app.maintenance.graph_eval import verify_review_sources
from app.mcp_tools.business import _chunk_evidence
from app.models.orm import PaperChunk
from app.repositories.paper import chunk_to_dict
from app.services.crosspaper_evidence import (
    Assessment, EvidencePlan, EXCERPT_V2, INCREMENTAL_V2, NUMBERED_STRATEGIES,
    OPTIMIZED_STRATEGY, candidate_window, retrieve_evidence,
)

TARGETS = {
    1: ("regional:p05", "In the inductive setting, we trained on the Pascal VOC 2012, Pascal Context, "
                       "and COCO-Stuff 164K datasets for 40K, 40K, and 80K iterations, respectively."),
    2: ("survey:p02", "By minimally altering the inference pipeline, this approach incurs no additional training cost"),
    3: ("regional:p05", "we introduce the training-only Recovery De- coder with Recovery Loss (RDL)."),
}


async def replay(report, rubric):
    if not settings.postgres_url.endswith("/phase27_quality"):
        raise ValueError("Use the isolated phase27_quality database")
    await verify_review_sources(rubric)
    case = next(row for row in report["cases"] if row["id"] == "cross-paper-03")
    variant = case["variants"]["incremental"]
    plan = EvidencePlan.model_validate(case["plan"])
    traces = {(row["query"], row["paper_id"], row["bridge"]): row for row in variant["trace"]["queries"]}
    identifiers = {key for trace in traces.values() for key in (*trace["ranked"], *trace["fused"])}
    async with session_scope() as session:
        chunks = {chunk.chunk_id: _chunk_evidence(chunk_to_dict(chunk)) for chunk in
                  await session.scalars(select(PaperChunk).where(PaperChunk.chunk_id.in_(identifiers)))}
    if set(chunks) != identifiers:
        raise ValueError("The isolated corpus is missing frozen candidates")
    for key, quote in TARGETS.values():
        if quote not in chunks[key]["snippet"]:
            raise ValueError(f"Frozen target differs from current isolated text for {key}")
    frozen = {}
    for key, trace in traces.items():
        rows = []
        for identifier in dict.fromkeys([*trace["fused"], *trace["ranked"]]):
            chunk = chunks[identifier]
            source = chunk["snippet"]
            offset, snippet = candidate_window(source, key[0])
            rows.append({**chunk, "snippet": snippet, "metadata": {
                "source_start": offset, "source_sha256": sha256(source.encode()).hexdigest()}})
        frozen[key] = {"evidence": rows, "retrieval_trace": trace}

    results = {}
    for strategy in (OPTIMIZED_STRATEGY, EXCERPT_V2, INCREMENTAL_V2):
        used = set()

        async def search(*, query, paper_id, bridge, index):
            key = query, paper_id, bridge
            used.add(key)
            return frozen[key]

        async def assess(plan, visible, previous):
            findings = []
            for index, (key, quote) in TARGETS.items():
                row = next((row for row in visible if row["chunk_id"] == key and quote in row["text"]), None)
                if row:
                    findings.append({"need": index, "status": "supported", "proofs": [
                        {"paper_id": row["paper_id"], "chunk_id": key,
                         "quote": row["text"] if strategy in NUMBERED_STRATEGIES else quote}]})
                else:
                    direct = next((call[0] for call in traces if call[1] == plan.needs[index - 1].paper_id
                                   and traces[call]["round"] and call not in used), None)
                    findings.append({"need": index, "status": "missing", "direct_query": direct})
            return Assessment.model_validate({"findings": findings})

        result = await retrieve_evidence(plan, search, assess, strategy=strategy, diagnostics=True)
        for number, audit in enumerate(result["trace"]["diagnostics"]["assessments"]):
            if number == 0:
                searched = [key for key in traces if traces[key]["round"] == 0]
            else:
                query_indexes = set(audit["queries"])
                searched.extend((row["query"], row["paper_id"], row["bridge"])
                                for row in result["trace"]["queries"] if row["index"] in query_indexes)
            for fact in audit["facts"]:
                key, quote = TARGETS[fact["need"]]
                recalled = [row for query in searched for row in frozen[query]["evidence"] if row["chunk_id"] == key]
                visible = [row for row in audit["visible"] if row["chunk_id"] == key]
                fact["gold_probe"] = {
                    "chunk_id": key, "recalled": bool(recalled),
                    "in_recalled_window": any(quote in row["snippet"] for row in recalled),
                    "selectable": any(quote in row["text"] for row in visible),
                    "as_context": any(quote in (row.get("before", "") + row["text"] + row.get("after", "")) for row in visible),
                }
                probe = fact["gold_probe"]
                if probe["selectable"]:
                    probe["step"] = fact["step"]
                elif probe["as_context"]:
                    probe["step"] = "shown_as_context_only"
                elif probe["in_recalled_window"]:
                    probe["step"] = "recalled_quote_not_displayed"
                elif probe["recalled"]:
                    probe["step"] = "quote_outside_recalled_window"
                else:
                    probe["step"] = "source_not_recalled"
        results[strategy] = {"coverage": result["coverage"], "trace": result["trace"]}
    return {"case": case["id"], "mode": "frozen_candidates_exact_quote_oracle",
            "historical_raw_assessments_available": False, "strategies": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("rubric", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def run():
        try:
            result = await replay(json.loads(args.report.read_text(encoding="utf-8")),
                                  json.loads(args.rubric.read_text(encoding="utf-8")))
            with args.output.open("x", encoding="utf-8") as output:
                json.dump(result, output, ensure_ascii=False, indent=2)
        finally:
            await close_db()

    asyncio.run(run())


if __name__ == "__main__":
    main()

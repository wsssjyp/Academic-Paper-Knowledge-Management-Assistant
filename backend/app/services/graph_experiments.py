"""Compare cited experiment records from papers sharing a dataset."""

import asyncio
import re

from neo4j.exceptions import DriverError, Neo4jError
from pydantic import ValidationError
from sqlalchemy import select

from app.models.orm import Paper, PaperChunk
from app.models.paper import ExperimentRecord
from app.repositories.paper import chunk_to_dict
from app.services.graph_lineage import _read_candidates
from app.services.graph_retrieval import SEARCHABLE_STATUSES, driver, mentions, normalize
from app.services.research_records import locate_span

PEERS = """
MATCH (anchor:ResearchPaper {id: $paper_id})-[:RESEARCH_TAG]->(d:ResearchTag {kind: 'dataset'})
WHERE d.name IN $datasets
CALL (anchor, d) {
    MATCH (d)<-[:RESEARCH_TAG]-(peer:ResearchPaper)
    WHERE peer <> anchor
    RETURN peer.id AS paper_id LIMIT 8
}
RETURN DISTINCT paper_id LIMIT 8
"""

CONDITIONS = ("task", "dataset_version", "split", "unit", "protocol")
REQUIRED = ("method", "dataset", "metric", "value")
ADDITIONAL_CONDITIONS = ("backbone", "extra_training_data", "input_resolution")


def _has_value(quote, value, unit=""):
    # Reject numeric prefixes and implicit percentage conversions.
    tail = r"(?!\w|\.\d)" if unit == "%" else r"(?!\w|\.\d|\s*%)"
    return bool(value and re.search(rf"(?<![\w.+−-]){re.escape(value)}{tail}", quote))


def _assets(chunk):
    metadata = getattr(chunk, "metadata_json", None) or {}
    return set(metadata.get("related_asset_ids") or []) | ({metadata["table_id"]} if metadata.get("table_id") else set())


def _same_experiment(anchor, source, span, record):
    if anchor.chunk_id == source.chunk_id:
        return True
    anchor_revision = (getattr(anchor, "metadata_json", None) or {}).get("parsing_revision")
    source_revision = (getattr(source, "metadata_json", None) or {}).get("parsing_revision")
    if anchor_revision != source_revision:
        return False
    if _assets(anchor) & _assets(source):
        return True
    scope = record.get("scope", "")
    return bool(scope and mentions(anchor.content, scope) and mentions(span.quote, scope))


def verified_experiments(paper, chunks):
    rows = []
    for item in (paper.experiments or [])[:32]:
        try:
            record = ExperimentRecord.model_validate(item).model_dump()
        except (ValidationError, TypeError):
            continue
        quote = record["evidence_quote"]
        if record["evidence"]:
            model = ExperimentRecord.model_validate(item)
            primary = next((span for span in model.evidence
                            if span.quote == quote and {"method", "value"}.issubset(span.fields)), None)
            anchor = locate_span(primary, chunks, paper.paper_id) if primary else None
            if anchor is None or not mentions(quote, record["method"]) or not _has_value(quote, record["value"], record["unit"]):
                continue
            supported, sources, field_evidence = set(), {}, {}
            for span in model.evidence:
                source = locate_span(span, chunks, paper.paper_id)
                if source is None or not _same_experiment(anchor, source, span, record):
                    continue
                for field in span.fields:
                    value = record[field].strip()
                    valid = _has_value(span.quote, value, record["unit"]) if field == "value" else mentions(span.quote, value)
                    if not value or not valid:
                        continue
                    supported.add(field)
                    sources[source.chunk_id] = source
                    field_evidence.setdefault(field, []).append({
                        "chunk_id": source.chunk_id, "quote": span.quote,
                        "source_revision": span.source_revision, "content_hash": span.content_hash,
                    })
            if not set(REQUIRED).issubset(supported):
                continue
            fields = {key: record[key] if key in supported else "" for key in (*CONDITIONS, *ADDITIONAL_CONDITIONS)}
            rows.append(({**record, **fields, "paper_id": paper.paper_id, "chunk_id": anchor.chunk_id,
                          "source_chunk_ids": sorted(sources), "field_evidence": field_evidence,
                          "kind": "extracted_source_assertion"}, anchor))
            continue
        if any(not normalize(record[key]) or not mentions(quote, normalize(record[key]))
               for key in REQUIRED if key != "value"):
            continue
        value = record["value"].strip()
        if not _has_value(quote, value):
            continue
        for chunk in chunks:
            if chunk.paper_id != paper.paper_id or quote not in chunk.content:
                continue
            # An unsupported optional field must never count toward comparability.
            fields = {
                key: record[key] if record[key].strip() and mentions(quote, normalize(record[key])) else ""
                for key in (*CONDITIONS, *ADDITIONAL_CONDITIONS)
            }
            rows.append(({**record, **fields, "paper_id": paper.paper_id, "chunk_id": chunk.chunk_id}, chunk))
            break
    return rows


def compare(left, right):
    conditions = (*CONDITIONS, *(key for key in ADDITIONAL_CONDITIONS if left.get(key) or right.get(key)))
    missing = [key for key in conditions if not left.get(key, "").strip() or not right.get(key, "").strip()]
    different = [
        key for key in ("dataset", "metric", *conditions)
        if key not in missing and " ".join(left[key].split()) != " ".join(right[key].split())
    ]
    status = "different_conditions" if different else "unknown_conditions" if missing else "matching_reported_conditions"
    return {"status": status, "missing": missing, "different": different}


async def _include_sources(session, evidence, records, paper):
    ids = {key for row, _ in records for key in row.get("source_chunk_ids", [])} - evidence.keys()
    if ids:
        chunks = await session.scalars(select(PaperChunk).where(
            PaperChunk.paper_id == paper.paper_id, PaperChunk.chunk_id.in_(ids),
        ))
        for chunk in chunks:
            evidence[chunk.chunk_id] = {**chunk_to_dict(chunk), "title": paper.title}


async def _read_records(session, paper):
    if not paper.experiments:
        return []
    chunks = list(await session.scalars(select(PaperChunk).where(
        PaperChunk.paper_id == paper.paper_id,
    ).order_by(PaperChunk.chunk_index).limit(512)))
    return verified_experiments(paper, chunks)


async def read_comparison(session, paper_id, *, generation=None):
    anchor = await session.scalar(select(Paper).where(
        Paper.paper_id == paper_id, Paper.status.in_(SEARCHABLE_STATUSES),
    ))
    base = await _read_records(session, anchor) if anchor else []
    if not base:
        return {"status": "no_current_experiments", "comparisons": []}, []
    evidence = {
        chunk.chunk_id: {**chunk_to_dict(chunk), "title": anchor.title}
        for _, chunk in base
    }
    await _include_sources(session, evidence, base, anchor)
    result = {"status": "ready", "experiments": [row for row, _ in base], "comparisons": []}
    try:
        async with asyncio.timeout(1.5), driver() as graph:
            peers = await _read_candidates(
                graph, PEERS, generation=generation, paper_id=paper_id,
                datasets=sorted({normalize(row["dataset"]) for row, _ in base}),
            )
    except (TimeoutError, DriverError, Neo4jError):
        result["status"] = "graph_unavailable"
        return result, list(evidence.values())
    papers = await session.scalars(select(Paper).where(
        Paper.paper_id.in_({row["paper_id"] for row in peers} - {paper_id}),
        Paper.status.in_(SEARCHABLE_STATUSES),
    ).order_by(Paper.paper_id))
    for paper in papers:
        records = await _read_records(session, paper)
        for right, chunk in records:
            for left, _ in base:
                if normalize(left["dataset"]) != normalize(right["dataset"]):
                    continue
                result["comparisons"].append({"left": left, "right": right, **compare(left, right)})
                evidence[chunk.chunk_id] = {**chunk_to_dict(chunk), "title": paper.title}
                await _include_sources(session, evidence, [(right, chunk)], paper)
                if len(result["comparisons"]) == 8:
                    return result, list(evidence.values())
    if not result["comparisons"]:
        result["status"] = "no_verified_peers"
    return result, list(evidence.values())

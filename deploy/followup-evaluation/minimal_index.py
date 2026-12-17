"""Read-only chunk/vector integrity and two retrieval smoke checks, not quality scoring."""
import asyncio
import json
from pathlib import Path


async def main():
    from sqlalchemy import select, func
    from app.config import settings
    from app.db import session_scope, close_db
    from app.models.orm import PaperChunk
    from app.services.vector_store import vector_store
    from qdrant_client import models
    assert settings.postgres_url.endswith("/followup_acceptance")
    source = json.loads(Path("/evaluation-output/live-ingestion.json").read_text(encoding="utf-8"))
    target = Path("/evaluation-output/index-integrity.json")
    with target.open("x", encoding="utf-8") as handle:
        json.dump({"status": "running"}, handle)
    report = {"checks": [], "scope": "two repaired papers, service smoke only; not MCP/Agent retrieval quality"}
    queries = {"dpr": "Dense Passage Retrieval dual encoder BM25 top-20 accuracy",
               "mpnn": "Message Passing Neural Networks molecular quantum chemistry"}
    try:
        for entry in source["ingestion"]:
            paper_id = entry["admission"]["paper_id"]
            query_filter = models.Filter(must=[models.FieldCondition(key="paper_id", match=models.MatchValue(value=paper_id))])
            async with session_scope() as session:
                chunks = await session.scalar(select(func.count()).select_from(PaperChunk).where(PaperChunk.paper_id == paper_id))
                points, offset = [], None
                for _ in range(20):
                    batch, offset = vector_store._client.scroll(collection_name=vector_store._collection,
                        scroll_filter=query_filter, offset=offset, limit=128, with_vectors=True, with_payload=False)
                    points.extend(batch)
                    if offset is None:
                        break
                assert offset is None, "Vector evidence exceeded bounded pagination"
                found = await vector_store.hybrid_search(session, queries[entry["key"]], k=3)
            names_ok = bool(points) and all(isinstance(point.vector, dict) and {"dense", "sparse"} <= point.vector.keys() for point in points)
            item = {"key": entry["key"], "paper_id": paper_id, "chunks": chunks, "points": len(points),
                    "named_vectors_present": names_ok, "query": queries[entry["key"]],
                    "top3_paper_ids": [row["paper_id"] for row in found]}
            item["passed"] = entry["paper"]["status"] == "ready" and chunks > 20 and len(points) == chunks and names_ok and paper_id in item["top3_paper_ids"]
            report["checks"].append(item)
        report["status"] = "passed" if len(report["checks"]) == 2 and all(item["passed"] for item in report["checks"]) else "not_passed"
    except Exception as exc:
        report.update(status="not_passed", error=type(exc).__name__ + ": " + str(exc)[:500])
    finally:
        target.write_text(json.dumps(report, indent=2), encoding="utf-8")
        await close_db()
    print(json.dumps(report))


asyncio.run(main())

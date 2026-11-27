"""Real provider regression for an existing deployment configured with batch 32."""
import asyncio
import json
from pathlib import Path


async def main():
    from app.config import settings
    from app.services.vector_store import vector_store
    assert settings.postgres_url.endswith("/followup_acceptance")
    assert settings.qdrant_collection == "followup_acceptance_papers"
    target = Path("/evaluation-output/embedding-live45.json")
    with target.open("x", encoding="utf-8") as handle:
        json.dump({"status": "running"}, handle)
    settings.embedding_batch_size = 32
    original = vector_store._embedding_client.embeddings.create
    batches = []

    async def observed(**kwargs):
        batches.append(len(kwargs["input"]))
        return await original(**kwargs)

    vector_store._embedding_client.embeddings.create = observed
    report = {"configured_batch_size": 32, "configured_cap": settings.embedding_max_batch_size,
              "batches": batches, "money_cost": None, "embedding_usage": "not_aggregated"}
    try:
        vectors = await vector_store._embed_texts([f"Synthetic embedding batch regression input {i}." for i in range(45)])
        assert batches == [20, 20, 5]
        assert len(vectors) == 45 and all(len(vector) == len(vectors[0]) for vector in vectors)
        report.update(status="passed", vector_count=len(vectors), dimension=len(vectors[0]))
    except Exception as exc:
        report.update(status="not_passed", error=type(exc).__name__ + ": " + str(exc)[:500])
    finally:
        vector_store._embedding_client.embeddings.create = original
        await vector_store._embedding_client.close()
        target.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report))


asyncio.run(main())

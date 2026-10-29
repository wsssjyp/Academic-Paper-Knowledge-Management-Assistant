"""Rebuildable, versioned memory vectors. PostgreSQL remains the authority.

No synchronous Qdrant calls or network work happen at module import. Collection
names encode the entire embedding space, and a manifest point validates it even
on older Qdrant servers which do not support collection metadata.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

from qdrant_client import AsyncQdrantClient
from qdrant_client.http import models as qm

logger = logging.getLogger(__name__)
INDEX_VERSION = "memory-v1"
MANIFEST_ID = str(uuid5(NAMESPACE_URL, "paper-assistant:memory-index-manifest-v1"))
MAX_ATTEMPTS = 5


def point_id(entry_id: str, revision: int) -> str:
    return str(uuid5(NAMESPACE_URL, f"paper-assistant:memory:{entry_id}:{revision}"))


def scope_filter(user_id: str, project_id: str | None) -> qm.Filter:
    """Never accept identity/scope filters from an agent or from vector payloads."""
    if not user_id:
        raise ValueError("An authenticated memory owner is required")
    branches = [qm.Filter(must=[
        qm.FieldCondition(key="scope", match=qm.MatchValue(value="global")),
        qm.FieldCondition(key="kind", match=qm.MatchValue(value="preference")),
    ])]
    if project_id:
        branches.append(qm.Filter(must=[
            qm.FieldCondition(key="scope", match=qm.MatchValue(value="project")),
            qm.FieldCondition(key="project_id", match=qm.MatchValue(value=project_id)),
        ]))
    return qm.Filter(must=[
        qm.FieldCondition(key="user_id", match=qm.MatchValue(value=user_id)),
        qm.Filter(should=branches),
    ])


@dataclass(frozen=True)
class EmbeddingSpace:
    model: str
    dimension: int
    endpoint: str
    version: str = INDEX_VERSION

    @property
    def manifest(self) -> dict[str, Any]:
        return {"index_version": self.version, "embedding_model": self.model,
                "embedding_dimension": self.dimension,
                "endpoint_hash": hashlib.sha256(self.endpoint.encode()).hexdigest()}

    @property
    def collection(self) -> str:
        identity = f"{self.version}:{self.model}:{self.dimension}:{self.endpoint}"
        return f"memory_v1_{hashlib.sha256(identity.encode()).hexdigest()[:16]}_{self.dimension}"


class MemoryVectorIndex:
    def __init__(self, *, client=None, embedder=None, model=None, dimension=None, endpoint=None):
        from app.config import settings
        self.model = model or settings.embedding_model
        self.dimension = dimension if dimension is not None else settings.embedding_dim
        self.endpoint = endpoint or settings.resolved_embedding_base_url
        self._client = client
        self._embedder = embedder
        self._embedding_client = None
        self._validated: set[str] = set()
        self._init_lock = asyncio.Lock()

    @property
    def client(self):
        if self._client is None:
            from app.config import settings
            self._client = AsyncQdrantClient(url=settings.qdrant_url,
                api_key=settings.qdrant_api_key, check_compatibility=False, timeout=10)
        return self._client

    async def embed(self, text: str) -> list[float]:
        if self._embedder is not None:
            vector = list(await self._embedder(text))
        else:
            if self._embedding_client is None:
                from openai import AsyncOpenAI
                from app.config import settings
                if not settings.resolved_embedding_api_key:
                    raise RuntimeError("Memory embedding credentials are unavailable")
                self._embedding_client = AsyncOpenAI(
                    api_key=settings.resolved_embedding_api_key,
                    base_url=self.endpoint, max_retries=0, timeout=10)
            response = await self._embedding_client.embeddings.create(model=self.model, input=[text])
            vector = list(response.data[0].embedding)
        if not vector:
            raise ValueError("Empty memory embedding")
        if self.dimension is not None and len(vector) != self.dimension:
            raise ValueError("Memory embedding dimension changed; rebuild into a new collection")
        self.dimension = len(vector)
        return vector

    def space(self) -> EmbeddingSpace:
        if not self.dimension or self.dimension < 1:
            raise ValueError("Memory embedding dimension is not initialized")
        return EmbeddingSpace(self.model, self.dimension, self.endpoint)

    async def initialize(self, *, create: bool = True) -> EmbeddingSpace:
        if self.dimension is None:
            await self.embed("memory index dimension probe")
        space = self.space()
        if space.collection in self._validated:
            return space
        async with self._init_lock:
            exists = await self.client.collection_exists(space.collection)
            if not exists:
                if not create:
                    raise RuntimeError("Memory index has not been initialized")
                try:
                    await self.client.create_collection(collection_name=space.collection,
                        vectors_config=qm.VectorParams(size=space.dimension, distance=qm.Distance.COSINE))
                except Exception:
                    # Concurrent worker creation is safe only after validation.
                    if not await self.client.collection_exists(space.collection):
                        raise
                for field in ("user_id", "project_id", "scope", "kind", "entry_id"):
                    await self.client.create_payload_index(collection_name=space.collection,
                        field_name=field, field_schema=qm.PayloadSchemaType.KEYWORD, wait=True)
                await self.client.create_payload_index(collection_name=space.collection,
                    field_name="revision", field_schema=qm.PayloadSchemaType.INTEGER, wait=True)
                await self.client.upsert(collection_name=space.collection, wait=True, points=[
                    qm.PointStruct(id=MANIFEST_ID, vector=[1.0] + [0.0] * (space.dimension - 1),
                                   payload={"memory_manifest": space.manifest})])
            info = await self.client.get_collection(space.collection)
            config = info.config.params.vectors
            if isinstance(config, dict) or config.size != space.dimension:
                raise RuntimeError("Memory collection vector configuration mismatch")
            manifest = await self.client.retrieve(collection_name=space.collection,
                ids=[MANIFEST_ID], with_payload=True, with_vectors=False)
            if len(manifest) != 1 or (manifest[0].payload or {}).get("memory_manifest") != space.manifest:
                raise RuntimeError("Memory collection embedding manifest mismatch")
            self._validated.add(space.collection)
        return space

    async def search(self, user_id: str, project_id: str | None, query: str, *, limit=40) -> list[dict]:
        vector = await self.embed(query)
        space = await self.initialize(create=False)
        result = await self.client.query_points(collection_name=space.collection, query=vector,
            query_filter=scope_filter(user_id, project_id), limit=min(max(limit, 1), 40),
            with_payload=["entry_id", "revision"], with_vectors=False)
        # Payload text, identity and permissions are never consumed as facts.
        output = []
        for point in result.points:
            payload = point.payload or {}
            if isinstance(payload.get("entry_id"), str) and isinstance(payload.get("revision"), int):
                output.append({"id": payload["entry_id"], "revision": payload["revision"],
                               "score": point.score})
        return output

    async def upsert(self, entry: dict, *, vector: list[float] | None = None):
        vector = vector if vector is not None else await self.embed(entry["content"])
        if len(vector) != self.space().dimension:
            raise ValueError("Memory vector does not belong to the configured space")
        space = await self.initialize()
        payload = {key: entry.get(key) for key in
                   ("id", "revision", "user_id", "project_id", "scope", "kind")}
        payload["entry_id"] = payload.pop("id")
        payload.update(space.manifest)
        await self.client.upsert(collection_name=space.collection, wait=True,
            points=[qm.PointStruct(id=point_id(entry["id"], entry["revision"]),
                                   vector=vector, payload=payload)])

    async def delete(self, *, user_id: str, entry_id: str, revision: int):
        # Removing revision N never removes a later explicit restoration N+1.
        space = await self.initialize(create=False)
        await self.client.delete(collection_name=space.collection, wait=True,
            points_selector=qm.FilterSelector(filter=qm.Filter(must=[
                qm.FieldCondition(key="user_id", match=qm.MatchValue(value=user_id)),
                qm.FieldCondition(key="entry_id", match=qm.MatchValue(value=entry_id)),
                qm.FieldCondition(key="revision", range=qm.Range(lte=revision)),
            ])))

    async def close(self):
        if self._client is not None:
            await self._client.close()
        if self._embedding_client is not None:
            await self._embedding_client.close()


memory_index = MemoryVectorIndex()


def lease_is_current(job, token: str, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    return bool(job and job.status == "working" and job.lease_token == token
                and job.lease_until and job.lease_until > now)


async def process_index_jobs(limit=10, *, index=None, service=None) -> int:
    """Claim briefly; embed outside transactions; fence SQL acknowledgment.

    Each version has a different vector point ID. Even a late network response
    after lease expiration cannot overwrite the current version's vector, and
    recall always checks PostgreSQL version/state before using any text.
    """
    from sqlalchemy import and_, or_, select
    from app.db import session_scope
    from app.models.structured_memory import MemoryIndexJob
    from app.models.orm import utcnow
    from app.agent.memory.structured import structured_memory
    service = service or structured_memory
    index = index or memory_index
    async with session_scope() as session:
        now = utcnow()
        jobs = list(await session.scalars(select(MemoryIndexJob).where(or_(
            and_(MemoryIndexJob.status.in_(["pending", "retry_pending"]),
                 MemoryIndexJob.next_attempt_at <= now),
            and_(MemoryIndexJob.status == "working", MemoryIndexJob.lease_until <= now)))
            .order_by(MemoryIndexJob.created_at).limit(max(1, min(limit, 100)))
            .with_for_update(skip_locked=True)))
        claims = []
        for job in jobs:
            if job.attempts >= MAX_ATTEMPTS:
                job.status, job.error = "failed", "Index lease retry limit reached"
                continue
            job.status, job.lease_token = "working", str(uuid4())
            job.attempts += 1
            job.lease_until, job.updated_at = now + timedelta(minutes=2), now
            claims.append({"id": job.id, "token": job.lease_token, "user_id": job.user_id,
                "project_id": job.project_id, "entry_id": job.entry_id,
                "revision": job.revision, "operation": job.operation})
    for claim in claims:
        error = None
        try:
            if claim["operation"] == "upsert":
                rows = await service.candidates(claim["user_id"], claim["project_id"], ids=[claim["entry_id"]])
                entry = next((row for row in rows if row["revision"] == claim["revision"]), None)
                if entry:
                    vector = await index.embed(entry["content"])
                    # Check again after the external await, before sending a write.
                    rows = await service.candidates(claim["user_id"], claim["project_id"], ids=[entry["id"]])
                    async with session_scope() as session:
                        job = await session.get(MemoryIndexJob, claim["id"])
                        leased = lease_is_current(job, claim["token"])
                    if leased and any(row["revision"] == claim["revision"] for row in rows):
                        await index.upsert(entry, vector=vector)
            elif claim["operation"] == "delete":
                async with session_scope() as session:
                    job = await session.get(MemoryIndexJob, claim["id"])
                    leased = lease_is_current(job, claim["token"])
                if leased:
                    await index.delete(user_id=claim["user_id"], entry_id=claim["entry_id"],
                                       revision=claim["revision"])
            else:
                raise ValueError("Unsupported memory index operation")
        except Exception as exc:
            logger.warning("Memory index task %s failed: %s", claim["id"], type(exc).__name__)
            error = f"{type(exc).__name__}: {str(exc)[:1000]}"
        async with session_scope() as session:
            job = await session.get(MemoryIndexJob, claim["id"], with_for_update=True)
            if not lease_is_current(job, claim["token"]):
                continue
            job.updated_at, job.lease_token, job.lease_until = utcnow(), None, None
            job.error = error
            if error:
                job.status = "failed" if job.attempts >= MAX_ATTEMPTS else "retry_pending"
                job.next_attempt_at = utcnow() + timedelta(seconds=min(3600, 30 * 2 ** job.attempts))
            else:
                job.status = "applied"
    return len(claims)

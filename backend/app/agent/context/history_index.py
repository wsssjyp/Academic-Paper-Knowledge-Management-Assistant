"""Conversation-only semantic candidates. SQL always revalidates returned IDs."""
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid5

from qdrant_client.http import models as qm
from app.agent.memory.index import MemoryVectorIndex, EmbeddingSpace

HISTORY_MANIFEST_ID = str(uuid5(NAMESPACE_URL, "paper-assistant:history-index-manifest-v1"))


class HistoryVectorIndex(MemoryVectorIndex):
    """Reuse the configured embedding client, never a paper/memory collection."""

    def space(self):
        if not self.dimension:
            raise ValueError("History embedding dimension is not initialized")
        base = EmbeddingSpace(self.model, self.dimension, self.endpoint, version="history-v1")
        class Space:
            dimension = base.dimension
            manifest = base.manifest
            collection = "history_v1_" + sha256(str(base.manifest).encode()).hexdigest()[:20]
        return Space()

    async def initialize(self, *, create=True):
        if self.dimension is None:
            await self.embed("history index dimension probe")
        space = self.space()
        if space.collection in self._validated:
            return space
        async with self._init_lock:
            if space.collection in self._validated:
                return space
            exists = await self.client.collection_exists(space.collection)
            if not exists:
                if not create:
                    raise RuntimeError("History index has not been initialized")
                try:
                    await self.client.create_collection(collection_name=space.collection,
                        vectors_config=qm.VectorParams(size=space.dimension, distance=qm.Distance.COSINE))
                except Exception:
                    if not await self.client.collection_exists(space.collection):
                        raise
                await self.client.upsert(collection_name=space.collection, wait=True, points=[qm.PointStruct(
                    id=HISTORY_MANIFEST_ID, vector=[1.0] + [0.0] * (space.dimension - 1),
                    payload={"history_manifest": space.manifest})])
            info = await self.client.get_collection(space.collection)
            vectors = info.config.params.vectors
            if isinstance(vectors, dict) or vectors.size != space.dimension:
                raise RuntimeError("History collection vector configuration mismatch")
            manifest = await self.client.retrieve(collection_name=space.collection,
                ids=[HISTORY_MANIFEST_ID], with_payload=True, with_vectors=False)
            if len(manifest) != 1 or (manifest[0].payload or {}).get("history_manifest") != space.manifest:
                raise RuntimeError("History collection embedding manifest mismatch")
            for field in ("user_id", "thread_id", "source_id", "chunk_id"):
                await self.client.create_payload_index(collection_name=space.collection,
                    field_name=field, field_schema=qm.PayloadSchemaType.KEYWORD, wait=True)
            self._validated.add(space.collection)
        return space

    async def search(self, user_id, thread_id, query, *, limit=40):
        vector = await self.embed(query)
        space = await self.initialize(create=False)
        result = await self.client.query_points(collection_name=space.collection, query=vector,
            query_filter=qm.Filter(must=[
                qm.FieldCondition(key="user_id", match=qm.MatchValue(value=user_id)),
                qm.FieldCondition(key="thread_id", match=qm.MatchValue(value=thread_id))]),
            limit=min(40, limit), with_payload=["chunk_id"], with_vectors=False)
        return [str(p.payload["chunk_id"]) for p in result.points if isinstance((p.payload or {}).get("chunk_id"), str)]

    async def upsert_chunk(self, chunk):
        vector = await self.embed(chunk["content"])
        space = await self.initialize()
        await self.client.upsert(collection_name=space.collection, wait=True, points=[qm.PointStruct(
            id=str(uuid5(NAMESPACE_URL, "history-v1:" + chunk["id"])), vector=vector,
            payload={key: chunk[key] for key in ("id", "user_id", "thread_id", "source_id")} | {"chunk_id": chunk["id"]})])

    async def delete_thread(self, user_id, thread_id):
        space = await self._deletion_space()
        if space is None:
            return
        await self.client.delete(collection_name=space.collection, wait=True,
            points_selector=qm.FilterSelector(filter=qm.Filter(must=[
                qm.FieldCondition(key="user_id", match=qm.MatchValue(value=user_id)),
                qm.FieldCondition(key="thread_id", match=qm.MatchValue(value=thread_id))])))

    async def delete_source(self, user_id, thread_id, source_id):
        space = await self._deletion_space()
        if space is None:
            return
        await self.client.delete(collection_name=space.collection, wait=True,
            points_selector=qm.FilterSelector(filter=qm.Filter(must=[
                qm.FieldCondition(key="user_id", match=qm.MatchValue(value=user_id)),
                qm.FieldCondition(key="thread_id", match=qm.MatchValue(value=thread_id)),
                qm.FieldCondition(key="source_id", match=qm.MatchValue(value=source_id))])))

    async def _deletion_space(self):
        if self.dimension is None:
            await self.embed("history deletion dimension probe")
        if not await self.client.collection_exists(self.space().collection):
            return None  # Nothing to delete; do not create an empty collection.
        return await self.initialize(create=False)

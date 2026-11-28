"""Qdrant dense + BM25 hybrid retrieval for the domain."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable

from openai import AsyncOpenAI
from qdrant_client import QdrantClient
from qdrant_client.http import models as qdrant_models
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from sqlalchemy import select
from app.models.orm import Paper
from app.models.paper import ParsedPaper
from app.services.bm25 import postgres_bm25_repository

logger = logging.getLogger(__name__)

DENSE_VECTOR_NAME = "dense"
SPARSE_VECTOR_NAME = "sparse"
RRF_RANK_CONSTANT = 60
TAG_LIST_FIELDS = (
    "directions",
    "proposed_methods",
    "compared_methods",
    "datasets",
    "result_summaries",
    "innovations",
    "raw_keywords",
)


def _empty_tags() -> dict[str, list[str]]:
    return {field: [] for field in TAG_LIST_FIELDS}


def _normalize_tags(value: object) -> dict[str, list[str]]:
    if not isinstance(value, dict):
        return _empty_tags()
    output: dict[str, list[str]] = {}
    for field in TAG_LIST_FIELDS:
        raw_items = value.get(field)
        output[field] = (
            [
                item.strip()
                for item in raw_items
                if isinstance(item, str) and item.strip()
            ]
            if isinstance(raw_items, list)
            else []
        )
    return output


class VectorStore:
    """Qdrant collection client with Postgres-backed BM25 statistics."""

    def __init__(self) -> None:
        self._client = QdrantClient(
            url=settings.qdrant_url,
            api_key=settings.qdrant_api_key,
            check_compatibility=False,
        )
        self._collection = settings.qdrant_collection
        self._embedding_client = AsyncOpenAI(
            api_key=settings.resolved_embedding_api_key,
            base_url=settings.resolved_embedding_base_url,
            max_retries=0,
        )

    async def init_collection(self, session: AsyncSession) -> None:
        await session.commit()
        if not self._client.collection_exists(self._collection):
            dimension = settings.embedding_dim
            if dimension is None:
                dimension = len((await self._embed_texts(["dimension probe"]))[0])
            self._create_collection(dimension)
        await self._sync_bm25(session)

    async def index_paper(self, session: AsyncSession, paper: ParsedPaper) -> None:
        chunks = self._chunk_records(paper)
        if not chunks:
            return
        await session.commit()
        dense_vectors = await self._embed_texts(
            [chunk["text"] for chunk in chunks]
        )
        await self.delete_paper(session, paper.paper_id)
        if not self._client.collection_exists(self._collection):
            self._create_collection(len(dense_vectors[0]))

        await postgres_bm25_repository.upsert_documents(
            session,
            {chunk["chunk_id"]: chunk["text"] for chunk in chunks},
        )
        bm25 = await postgres_bm25_repository.load(session)
        await session.commit()
        self._client.upsert(
            collection_name=self._collection,
            points=[
                qdrant_models.PointStruct(
                    id=self._point_id(chunk["chunk_id"]),
                    vector=self._point_vectors(
                        dense_vector=vector,
                        sparse_vector=bm25.document_sparse_vector(chunk["text"]),
                    ),
                    payload=self._chunk_payload(paper, chunk),
                )
                for chunk, vector in zip(chunks, dense_vectors, strict=True)
            ],
            wait=True,
        )
        await self._refresh_all_sparse_vectors(session)

    async def delete_paper(self, session: AsyncSession, paper_id: str) -> None:
        await session.commit()
        if self._client.collection_exists(self._collection):
            points = self._scroll_points(
                qdrant_models.Filter(
                    must=[
                        qdrant_models.FieldCondition(
                            key="paper_id",
                            match=qdrant_models.MatchValue(value=paper_id),
                        )
                    ]
                )
            )
            self._client.delete(
                collection_name=self._collection,
                points_selector=qdrant_models.FilterSelector(
                    filter=qdrant_models.Filter(
                        must=[
                            qdrant_models.FieldCondition(
                                key="paper_id",
                                match=qdrant_models.MatchValue(value=paper_id),
                            )
                        ]
                    )
                ),
                wait=True,
            )
            await postgres_bm25_repository.remove_documents(
                session,
                [self._point_document_id(point) for point in points],
            )

    async def hybrid_search(
        self,
        session: AsyncSession,
        query: str,
        k: int = 10,
        *,
        paper_id: str | None = None,
        trace: dict | None = None,
    ) -> list[dict]:
        if not query.strip() or not self._client.collection_exists(self._collection):
            return []
        if k <= 0:
            return []
        candidate_limit = max(k * 4, 20)
        if settings.rerank_enabled:
            candidate_limit = max(k, min(candidate_limit, settings.rerank_candidate_limit))
        query_filter = (
            qdrant_models.Filter(
                must=[
                    qdrant_models.FieldCondition(
                        key="paper_id",
                        match=qdrant_models.MatchValue(value=paper_id),
                    )
                ]
            )
            if paper_id
            else None
        )
        dense = (await self._dense_search(query, candidate_limit, query_filter)
                 if settings.retrieval_mode == "hybrid" else [])
        sparse = await self._sparse_search(
            session,
            query,
            candidate_limit,
            query_filter,
        )
        candidates = {item["paper_id"] for item in [*dense, *sparse] if item.get("paper_id")}
        ready = set((await session.scalars(select(Paper.paper_id).where(
            Paper.paper_id.in_(candidates), Paper.status.in_(("ready", "indexed")),
        ))).all()) if candidates else set()
        dense = [item for item in dense if item.get("paper_id") in ready]
        sparse = [item for item in sparse if item.get("paper_id") in ready]
        pool = self._reciprocal_rank_fusion(dense, sparse,
            max(k, settings.rerank_candidate_limit) if settings.rerank_enabled else k)
        from app.services.reranking import rerank_candidates
        results = await rerank_candidates(query, pool, k)
        rerank_trace = results[0].get("rerank", {"status": "disabled"}) if results else None
        if settings.rerank_enabled and results:
            # A provider request may take seconds. Honor withdrawal/deletion
            # committed while waiting instead of returning a stale paper.
            still_ready = set((await session.scalars(select(Paper.paper_id).where(
                Paper.paper_id.in_({row["paper_id"] for row in results}),
                Paper.status.in_(("ready", "indexed")),
            ))).all())
            results = [row for row in results if row["paper_id"] in still_ready]
        if trace is not None:
            def ranked(rows):
                return [row["chunk_id"] for row in rows if row.get("chunk_id")]

            trace.update(mode=settings.retrieval_mode, dense=ranked(dense), sparse=ranked(sparse),
                         rrf=ranked(pool), ranked=ranked(results),
                         dense_query_attempts=int(settings.retrieval_mode == "hybrid"),
                         rerank=rerank_trace)
        return results

    async def _embed_texts(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        batch_size = min(settings.embedding_batch_size, settings.embedding_max_batch_size)
        for start in range(0, len(texts), batch_size):
            batch = texts[start : start + batch_size]
            from app.reliability.guards import service_protection
            from app.reliability.retry import remaining
            async with service_protection.protect("embedding"):
                response = await self._embedding_client.embeddings.create(
                    model=settings.embedding_model, input=batch, timeout=remaining(30))
            items = sorted(response.data, key=lambda item: item.index)
            if [item.index for item in items] != list(range(len(batch))):
                raise ValueError("embedding response indices do not match the input batch")
            vectors.extend(list(item.embedding) for item in items)
        return vectors

    async def _dense_search(
        self,
        query: str,
        limit: int,
        query_filter: qdrant_models.Filter | None,
    ) -> list[dict]:
        try:
            vector = (await self._embed_texts([query]))[0]
            result = self._client.query_points(
                collection_name=self._collection,
                query=vector,
                using=DENSE_VECTOR_NAME,
                limit=limit,
                with_payload=True,
                query_filter=query_filter,
            )
        except Exception as exc:
            logger.warning("dense retrieval failed: %s", exc)
            return []
        return [self._to_result(point) for point in result.points]

    async def _sparse_search(
        self,
        session: AsyncSession,
        query: str,
        limit: int,
        query_filter: qdrant_models.Filter | None,
    ) -> list[dict]:
        bm25 = await postgres_bm25_repository.load(session)
        indices, values = bm25.query_sparse_vector(query)
        await session.commit()
        if not indices:
            return []
        try:
            result = self._client.query_points(
                collection_name=self._collection,
                query=qdrant_models.SparseVector(
                    indices=indices,
                    values=values,
                ),
                using=SPARSE_VECTOR_NAME,
                limit=limit,
                with_payload=True,
                query_filter=query_filter,
            )
        except Exception as exc:
            logger.warning("sparse retrieval failed: %s", exc)
            return []
        return [self._to_result(point) for point in result.points]

    async def _sync_bm25(self, session: AsyncSession) -> None:
        await session.commit()
        points = self._scroll_points()
        document_ids = [self._point_document_id(point) for point in points]
        bm25 = await postgres_bm25_repository.load(session)
        if bm25.validate(document_ids):
            return
        await postgres_bm25_repository.rebuild(
            session,
            {
                self._point_document_id(point): self._point_text(point)
                for point in points
            },
        )
        await self._refresh_all_sparse_vectors(session)

    async def _refresh_all_sparse_vectors(self, session: AsyncSession) -> None:
        await session.commit()
        points = self._scroll_points()
        if not points:
            return
        bm25 = await postgres_bm25_repository.load(session)
        await session.commit()
        updates: list[qdrant_models.PointVectors] = []
        for point in points:
            indices, values = bm25.document_sparse_vector(self._point_text(point))
            if not indices:
                continue
            updates.append(
                qdrant_models.PointVectors(
                    id=point.id,
                    vector={
                        SPARSE_VECTOR_NAME: qdrant_models.SparseVector(
                            indices=indices,
                            values=values,
                        )
                    },
                )
            )
        if updates:
            self._client.update_vectors(
                collection_name=self._collection,
                points=updates,
                wait=True,
            )

    def _scroll_points(self, query_filter: qdrant_models.Filter | None = None) -> list:
        points = []
        offset = None
        while True:
            batch, offset = self._client.scroll(
                collection_name=self._collection,
                limit=256,
                offset=offset,
                scroll_filter=query_filter,
                with_payload=True,
                with_vectors=False,
            )
            points.extend(batch)
            if offset is None:
                return points

    def _create_collection(self, dimension: int) -> None:
        if dimension <= 0:
            raise ValueError("embedding dimension must be positive")
        self._client.create_collection(
            collection_name=self._collection,
            vectors_config={
                DENSE_VECTOR_NAME: qdrant_models.VectorParams(
                    size=dimension,
                    distance=qdrant_models.Distance.COSINE,
                )
            },
            sparse_vectors_config={
                SPARSE_VECTOR_NAME: qdrant_models.SparseVectorParams()
            },
        )

    @staticmethod
    def _point_vectors(
        *,
        dense_vector: list[float],
        sparse_vector: tuple[list[int], list[float]],
    ) -> dict:
        vectors: dict = {DENSE_VECTOR_NAME: dense_vector}
        indices, values = sparse_vector
        if indices:
            vectors[SPARSE_VECTOR_NAME] = qdrant_models.SparseVector(
                indices=indices,
                values=values,
            )
        return vectors

    @staticmethod
    def _reciprocal_rank_fusion(
        dense_results: Iterable[dict],
        sparse_results: Iterable[dict],
        k: int,
    ) -> list[dict]:
        scores: dict[str, float] = {}
        details: dict[str, dict] = {}
        for results in (dense_results, sparse_results):
            for rank, result in enumerate(results, start=1):
                paper_id = result["paper_id"]
                document_id = result.get("chunk_id") or paper_id
                details.setdefault(document_id, result)
                scores[document_id] = scores.get(document_id, 0.0) + (
                    1.0 / (RRF_RANK_CONSTANT + rank)
                )
        ordered = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
        return [
            {**details[document_id], "rank": rank, "score": score}
            for rank, (document_id, score) in enumerate(ordered[:k], start=1)
        ]

    @staticmethod
    def _to_result(point) -> dict:
        payload = point.payload or {}
        return {
            **(payload.get("metadata") or {}),
            **payload,
            "paper_id": str(payload.get("paper_id") or point.id),
            "chunk_id": str(payload.get("chunk_id") or ""),
            "title": str(payload.get("title", "")),
            "abstract": str(payload.get("abstract", "")),
            "content": str(payload.get("content") or payload.get("text") or ""),
            "page_start": payload.get("page_start"),
            "page_end": payload.get("page_end"),
            "section": str(payload.get("section") or ""),
            "tags": _normalize_tags(payload.get("tags")),
        }

    @staticmethod
    def _chunk_payload(paper: ParsedPaper, chunk: dict) -> dict:
        return {
            **chunk.get("metadata", {}),
            "metadata": chunk.get("metadata", {}),
            "paper_id": paper.paper_id,
            "chunk_id": chunk["chunk_id"],
            "chunk_index": chunk["chunk_index"],
            "title": paper.title,
            "abstract": paper.abstract,
            "authors": paper.authors,
            "year": paper.year,
            "arxiv_id": paper.arxiv_id,
            "content": chunk["content"],
            "evidence_text": chunk["text"],
            "text": chunk["text"],
            "page_start": chunk.get("page_start"),
            "page_end": chunk.get("page_end"),
            "section": chunk.get("section") or "",
            "tags": (
                _normalize_tags(paper.tags.model_dump())
                if paper.tags is not None
                else _empty_tags()
            ),
        }

    @staticmethod
    def _chunk_records(paper: ParsedPaper) -> list[dict]:
        chunks = list(paper.chunks)
        if not chunks:
            text = " ".join(
                part.strip()
                for part in (paper.title, paper.abstract)
                if part and part.strip()
            )
            if not text:
                return []
            chunks = [text]
        records: list[dict] = []
        for index, content in enumerate(chunks):
            metadata = (
                paper.chunk_metadata[index]
                if index < len(paper.chunk_metadata)
                else {}
            )
            chunk_id = metadata.get("chunk_id") or f"{paper.paper_id}:c{index:04d}"
            text = content
            if metadata.get("parsing_revision"):
                from app.services.semantic_chunking import serialize_evidence
                text = serialize_evidence(content, metadata)
            if len(text) > getattr(settings, "index_max_chars", 8000):
                raise ValueError(f"index text exceeds limit: {chunk_id}")
            records.append(
                {
                    **metadata,
                    "metadata": dict(metadata),
                    "chunk_id": chunk_id,
                    "chunk_index": index,
                    "content": content,
                    "text": text,
                    "page_start": metadata.get("page_start"),
                    "page_end": metadata.get("page_end"),
                    "section": metadata.get("section") or "",
                }
            )
        return records

    @staticmethod
    def _point_id(chunk_id: str) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"paper-assistant:{chunk_id}"))

    @staticmethod
    def _point_document_id(point) -> str:
        payload = point.payload or {}
        return str(payload.get("chunk_id") or payload.get("paper_id") or point.id)

    @staticmethod
    def _point_text(point) -> str:
        payload = point.payload or {}
        text = str(payload.get("text", "")).strip()
        if text:
            return text
        return " ".join(
            str(payload.get(key, "")).strip()
            for key in ("title", "abstract")
            if str(payload.get(key, "")).strip()
        )


vector_store = VectorStore()


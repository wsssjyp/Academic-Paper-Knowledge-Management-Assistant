"""Qdrant dense + BM25 hybrid retrieval for the v2 domain."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable

from openai import AsyncOpenAI
from qdrant_client import QdrantClient
from qdrant_client.http import models as qdrant_models
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.paper import ParsedPaper
from app.v2.services.bm25 import postgres_bm25_repository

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


class V2VectorStore:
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
        )

    async def init_collection(self, session: AsyncSession) -> None:
        if not self._client.collection_exists(self._collection):
            dimension = settings.embedding_dim
            if dimension is None:
                dimension = len((await self._embed_texts(["dimension probe"]))[0])
            self._create_collection(dimension)
        await self._sync_bm25(session)

    async def index_paper(self, session: AsyncSession, paper: ParsedPaper) -> None:
        text = self._paper_text(paper)
        if not text:
            return
        dense = (await self._embed_texts([text]))[0]
        if not self._client.collection_exists(self._collection):
            self._create_collection(len(dense))

        await postgres_bm25_repository.upsert_document(session, paper.paper_id, text)
        bm25 = await postgres_bm25_repository.load(session)
        sparse_indices, sparse_values = bm25.document_sparse_vector(text)
        vector_payload: dict = {DENSE_VECTOR_NAME: dense}
        if sparse_indices:
            vector_payload[SPARSE_VECTOR_NAME] = qdrant_models.SparseVector(
                indices=sparse_indices,
                values=sparse_values,
            )
        self._client.upsert(
            collection_name=self._collection,
            points=[
                qdrant_models.PointStruct(
                    id=self._point_id(paper.paper_id),
                    vector=vector_payload,
                    payload=self._paper_payload(paper, text),
                )
            ],
            wait=True,
        )
        await self._refresh_all_sparse_vectors(session)

    async def delete_paper(self, session: AsyncSession, paper_id: str) -> None:
        if self._client.collection_exists(self._collection):
            self._client.delete(
                collection_name=self._collection,
                points_selector=qdrant_models.PointIdsList(
                    points=[self._point_id(paper_id)]
                ),
                wait=True,
            )
        await postgres_bm25_repository.remove_document(session, paper_id)

    async def hybrid_search(
        self,
        session: AsyncSession,
        query: str,
        k: int = 10,
    ) -> list[dict]:
        if not query.strip() or not self._client.collection_exists(self._collection):
            return []
        candidate_limit = max(k * 4, 20)
        dense = await self._dense_search(query, candidate_limit)
        sparse = await self._sparse_search(session, query, candidate_limit)
        return self._reciprocal_rank_fusion(dense, sparse, k)

    async def _embed_texts(self, texts: list[str]) -> list[list[float]]:
        response = await self._embedding_client.embeddings.create(
            model=settings.embedding_model,
            input=texts,
        )
        return [list(item.embedding) for item in response.data]

    async def _dense_search(self, query: str, limit: int) -> list[dict]:
        try:
            vector = (await self._embed_texts([query]))[0]
            result = self._client.query_points(
                collection_name=self._collection,
                query=vector,
                using=DENSE_VECTOR_NAME,
                limit=limit,
                with_payload=True,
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
    ) -> list[dict]:
        bm25 = await postgres_bm25_repository.load(session)
        indices, values = bm25.query_sparse_vector(query)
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
            )
        except Exception as exc:
            logger.warning("sparse retrieval failed: %s", exc)
            return []
        return [self._to_result(point) for point in result.points]

    async def _sync_bm25(self, session: AsyncSession) -> None:
        points = self._scroll_points()
        paper_ids = [self._point_id_to_paper_id(point) for point in points]
        bm25 = await postgres_bm25_repository.load(session)
        if bm25.validate(paper_ids):
            return
        await postgres_bm25_repository.rebuild(
            session,
            {
                self._point_id_to_paper_id(point): self._point_text(point)
                for point in points
            },
        )
        await self._refresh_all_sparse_vectors(session)

    async def _refresh_all_sparse_vectors(self, session: AsyncSession) -> None:
        points = self._scroll_points()
        if not points:
            return
        bm25 = await postgres_bm25_repository.load(session)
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

    def _scroll_points(self) -> list:
        points = []
        offset = None
        while True:
            batch, offset = self._client.scroll(
                collection_name=self._collection,
                limit=256,
                offset=offset,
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
                details.setdefault(paper_id, result)
                scores[paper_id] = scores.get(paper_id, 0.0) + (
                    1.0 / (RRF_RANK_CONSTANT + rank)
                )
        ordered = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
        return [
            {
                "paper_id": paper_id,
                "title": details[paper_id].get("title", ""),
                "abstract": details[paper_id].get("abstract", ""),
                "tags": details[paper_id].get("tags") or _empty_tags(),
                "rank": rank,
                "score": score,
            }
            for rank, (paper_id, score) in enumerate(ordered[:k], start=1)
        ]

    @staticmethod
    def _to_result(point) -> dict:
        payload = point.payload or {}
        return {
            "paper_id": str(payload.get("paper_id") or point.id),
            "title": str(payload.get("title", "")),
            "abstract": str(payload.get("abstract", "")),
            "tags": _normalize_tags(payload.get("tags")),
        }

    @staticmethod
    def _paper_text(paper: ParsedPaper) -> str:
        return " ".join(
            part.strip()
            for part in (paper.title, paper.abstract)
            if part and part.strip()
        )

    @staticmethod
    def _paper_payload(paper: ParsedPaper, text: str) -> dict:
        return {
            "paper_id": paper.paper_id,
            "title": paper.title,
            "abstract": paper.abstract,
            "authors": paper.authors,
            "year": paper.year,
            "arxiv_id": paper.arxiv_id,
            "text": text,
            "tags": (
                _normalize_tags(paper.tags.model_dump())
                if paper.tags is not None
                else _empty_tags()
            ),
        }

    @staticmethod
    def _point_id(paper_id: str) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"paper-assistant:{paper_id}"))

    @staticmethod
    def _point_id_to_paper_id(point) -> str:
        payload = point.payload or {}
        return str(payload.get("paper_id") or point.id)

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


vector_store_v2 = V2VectorStore()


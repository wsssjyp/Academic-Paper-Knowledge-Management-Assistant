"""Qdrant-backed dense and BM25 hybrid retrieval."""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Iterable

from openai import OpenAI
from qdrant_client import QdrantClient
from qdrant_client.http import models as qdrant_models

from app.config import settings
from app.models.paper import ParsedPaper
from app.services.bm25_index import Bm25Index

logger = logging.getLogger(__name__)

EMBEDDING_MODEL = settings.embedding_model
RRF_RANK_CONSTANT = 60
SPARSE_VECTOR_NAME = "sparse"
DENSE_VECTOR_NAME = "dense"
TAG_LIST_FIELDS = (
    "directions",
    "proposed_methods",
    "compared_methods",
    "datasets",
    "result_summaries",
    "innovations",
    "raw_keywords",
)


def _build_embedding_client() -> OpenAI:
    """Create an OpenAI-compatible client for embeddings."""
    return OpenAI(
        api_key=settings.resolved_embedding_api_key,
        base_url=settings.resolved_embedding_base_url,
    )


def _empty_tags() -> dict[str, list[str]]:
    return {field: [] for field in TAG_LIST_FIELDS}


def _normalize_tags(value: object) -> dict[str, list[str]]:
    if not isinstance(value, dict):
        return _empty_tags()
    output: dict[str, list[str]] = {}
    for field in TAG_LIST_FIELDS:
        raw_items = value.get(field)
        if not isinstance(raw_items, list):
            output[field] = []
            continue
        output[field] = [
            item.strip()
            for item in raw_items
            if isinstance(item, str) and item.strip()
        ]
    return output


class VectorStore:
    """Manage Qdrant collections with dense vectors and BM25 sparse vectors."""

    def __init__(self) -> None:
        self._client = QdrantClient(
            url=settings.qdrant_url,
            api_key=settings.qdrant_api_key,
        )
        self._collection_name = settings.qdrant_collection
        self._bm25 = Bm25Index(
            settings.bm25_path,
            k1=settings.bm25_k1,
            b=settings.bm25_b,
        )
        self._write_lock = threading.RLock()
        logger.info(
            "Qdrant client initialized, url=%s, collection=%s",
            settings.qdrant_url,
            self._collection_name,
        )

    def init_collection(self) -> None:
        """Ensure the Qdrant collection and BM25 statistics are consistent."""
        if not self._client.collection_exists(self._collection_name):
            dimension = settings.embedding_dim
            if dimension is None:
                dimension = len(self._embed_texts(["dimension probe"])[0])
            self._create_collection(dimension)

        self._sync_bm25_with_qdrant()
        logger.info(
            "Qdrant collection '%s' ready, count=%d",
            self._collection_name,
            self._client.count(self._collection_name).count,
        )

    def index_paper(self, paper: ParsedPaper) -> None:
        """Index one paper using dense and BM25 sparse vectors."""
        text = self._paper_text(paper)
        if not text:
            logger.info("Skipping vector index for paper %s: no text", paper.paper_id)
            return

        try:
            dense_vector = self._embed_texts([text])[0]
        except Exception as exc:
            logger.error(
                "Embedding failed for paper %s: %s",
                paper.paper_id,
                exc,
            )
            return

        with self._write_lock:
            self._ensure_collection(len(dense_vector))
            self._bm25.upsert_document(paper.paper_id, text)
            sparse_indices, sparse_values = self._bm25.document_sparse_vector(text)
            vectors: dict = {DENSE_VECTOR_NAME: dense_vector}
            if sparse_indices:
                vectors[SPARSE_VECTOR_NAME] = qdrant_models.SparseVector(
                    indices=sparse_indices,
                    values=sparse_values,
                )
            point = qdrant_models.PointStruct(
                id=self._point_id(paper.paper_id),
                vector=vectors,
                payload=self._paper_payload(paper, text),
            )
            try:
                self._client.upsert(
                    collection_name=self._collection_name,
                    points=[point],
                    wait=True,
                )
            except Exception:
                self._bm25.remove_document(paper.paper_id)
                raise
            try:
                self._refresh_all_sparse_vectors()
            except Exception as exc:
                logger.error(
                    "Sparse vector refresh failed after paper %s: %s",
                    paper.paper_id,
                    exc,
                )

        logger.info("Paper %s indexed in Qdrant", paper.paper_id)

    def hybrid_search(self, query: str, k: int = 10) -> list[dict]:
        """Search dense and sparse vectors, then fuse results with RRF."""
        if not query.strip() or not self._collection_exists():
            return []

        candidate_limit = max(k * 4, 20)
        dense_results = self._dense_search(query, candidate_limit)
        sparse_results = self._sparse_search(query, candidate_limit)
        if not dense_results and not sparse_results:
            return []
        return self._reciprocal_rank_fusion(dense_results, sparse_results, k)

    def delete_paper(self, paper_id: str) -> None:
        """Remove a paper from Qdrant and BM25 statistics."""
        with self._write_lock:
            self._client.delete(
                collection_name=self._collection_name,
                points_selector=qdrant_models.PointIdsList(
                    points=[self._point_id(paper_id)]
                ),
                wait=True,
            )
            self._bm25.remove_document(paper_id)

    def _create_collection(self, dimension: int) -> None:
        if dimension <= 0:
            raise ValueError("Embedding dimension must be positive")
        self._client.create_collection(
            collection_name=self._collection_name,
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
        logger.info(
            "Created Qdrant collection '%s' with dense dimension %d",
            self._collection_name,
            dimension,
        )

    def _ensure_collection(self, dimension: int) -> None:
        if not self._client.collection_exists(self._collection_name):
            self._create_collection(dimension)

    def _collection_exists(self) -> bool:
        try:
            return self._client.collection_exists(self._collection_name)
        except Exception as exc:
            logger.error("Qdrant collection check failed: %s", exc)
            return False

    def _embed_texts(self, texts: list[str]) -> list[list[float]]:
        client = _build_embedding_client()
        response = client.embeddings.create(
            model=settings.embedding_model,
            input=texts,
        )
        return [list(item.embedding) for item in response.data]

    def _dense_search(self, query: str, limit: int) -> list[dict]:
        try:
            query_vector = self._embed_texts([query])[0]
            response = self._client.query_points(
                collection_name=self._collection_name,
                query=query_vector,
                using=DENSE_VECTOR_NAME,
                limit=limit,
                with_payload=True,
            )
        except Exception as exc:
            logger.error("Dense retrieval failed: %s", exc)
            return []
        return [self._to_result(point) for point in response.points]

    def _sparse_search(self, query: str, limit: int) -> list[dict]:
        indices, values = self._bm25.query_sparse_vector(query)
        if not indices:
            return []
        try:
            response = self._client.query_points(
                collection_name=self._collection_name,
                query=qdrant_models.SparseVector(
                    indices=indices,
                    values=values,
                ),
                using=SPARSE_VECTOR_NAME,
                limit=limit,
                with_payload=True,
            )
        except Exception as exc:
            logger.error("BM25 retrieval failed: %s", exc)
            return []
        return [self._to_result(point) for point in response.points]

    def _sync_bm25_with_qdrant(self) -> None:
        points = self._scroll_points(with_payload=True)
        chunk_ids = [self._paper_id_from_point(point) for point in points]
        if self._bm25.validate(chunk_ids):
            return

        documents = {
            self._paper_id_from_point(point): self._point_text(point)
            for point in points
        }
        self._bm25.rebuild(documents)
        self._refresh_all_sparse_vectors()
        logger.info("Rebuilt BM25 statistics from %d Qdrant points", len(documents))

    def _refresh_all_sparse_vectors(self) -> None:
        points = self._scroll_points(with_payload=True)
        updates = []
        for point in points:
            indices, values = self._bm25.document_sparse_vector(
                self._point_text(point)
            )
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
                collection_name=self._collection_name,
                points=updates,
                wait=True,
            )

    def _scroll_points(self, with_payload: bool):
        points = []
        offset = None
        while True:
            batch, offset = self._client.scroll(
                collection_name=self._collection_name,
                limit=256,
                offset=offset,
                with_payload=with_payload,
                with_vectors=False,
            )
            points.extend(batch)
            if offset is None:
                return points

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
                current = details.setdefault(paper_id, result)
                current_tags = current.get("tags") or {}
                result_tags = result.get("tags") or {}
                if not any(current_tags.values()) and any(result_tags.values()):
                    current["tags"] = result_tags
                scores[paper_id] = scores.get(paper_id, 0.0) + (
                    1.0 / (RRF_RANK_CONSTANT + rank)
                )

        ordered = sorted(
            scores.items(),
            key=lambda item: (-item[1], item[0]),
        )
        output: list[dict] = []
        for rank, (paper_id, score) in enumerate(ordered[:k], start=1):
            detail = details[paper_id]
            output.append(
                {
                    "paper_id": paper_id,
                    "title": detail.get("title", ""),
                    "abstract": detail.get("abstract", ""),
                    "tags": detail.get("tags") or _empty_tags(),
                    "rank": rank,
                    "score": score,
                }
            )
        return output

    @staticmethod
    def _to_result(point) -> dict:
        payload = point.payload or {}
        return {
            "paper_id": str(payload.get("paper_id") or point.id),
            "title": str(payload.get("title", "")),
            "abstract": str(payload.get("abstract") or payload.get("text", "")),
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
    def _paper_id_from_point(point) -> str:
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

    @staticmethod
    def _point_id(paper_id: str) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"paper-assistant:{paper_id}"))


# Module-level singleton
vector_store = VectorStore()

"""BM25 state stored in Postgres JSONB."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.orm import Bm25State

TOKEN_PATTERN = re.compile(r"[a-z0-9]+")
STATE_KEY = "corpus"


def tokenize(text: str) -> list[str]:
    """Tokenize English paper text into lower-case alphanumeric terms."""
    if not text:
        return []
    return TOKEN_PATTERN.findall(text.lower())


class Bm25StateIndex:
    """In-memory BM25 statistics with JSON-serializable state."""

    def __init__(self, k1: float = 1.5, b: float = 0.75) -> None:
        self._k1 = k1
        self._b = b
        self._doc_count = 0
        self._total_length = 0
        self._chunks: dict[str, dict[str, Any]] = {}
        self._document_frequency: dict[str, int] = {}
        self._token_ids: dict[str, int] = {}
        self._next_token_id = 0

    @classmethod
    def from_payload(cls, payload: object, k1: float, b: float) -> Bm25StateIndex:
        index = cls(k1=k1, b=b)
        index.load_payload(payload)
        return index

    def load_payload(self, payload: object) -> None:
        if not isinstance(payload, dict):
            self._reset()
            return
        chunks = payload.get("chunks", {})
        document_frequency = payload.get("document_frequency", {})
        token_ids = payload.get("token_ids", {})
        if (
            not isinstance(chunks, dict)
            or not isinstance(document_frequency, dict)
            or not isinstance(token_ids, dict)
        ):
            self._reset()
            return
        self._chunks = {
            str(chunk_id): {
                "tokens": [
                    str(token)
                    for token in record.get("tokens", [])
                    if isinstance(token, str)
                ],
                "length": int(record.get("length", 0)),
            }
            for chunk_id, record in chunks.items()
            if isinstance(record, dict)
        }
        self._document_frequency = {
            str(token): int(frequency)
            for token, frequency in document_frequency.items()
        }
        self._token_ids = {
            str(token): int(token_id)
            for token, token_id in token_ids.items()
        }
        self._doc_count = int(payload.get("doc_count", len(self._chunks)))
        self._total_length = int(payload.get("total_length", 0))
        self._next_token_id = max(
            int(payload.get("next_token_id", 0)),
            max(self._token_ids.values(), default=-1) + 1,
        )

    def to_payload(self) -> dict[str, Any]:
        return {
            "version": 1,
            "doc_count": self._doc_count,
            "total_length": self._total_length,
            "chunks": self._chunks,
            "document_frequency": self._document_frequency,
            "token_ids": self._token_ids,
            "next_token_id": self._next_token_id,
        }

    def upsert_document(self, chunk_id: str, text: str) -> None:
        self._remove_document(chunk_id)
        tokens = tokenize(text)
        unique_tokens = sorted(set(tokens))
        self._chunks[chunk_id] = {
            "tokens": unique_tokens,
            "length": len(tokens),
        }
        for token in unique_tokens:
            self._document_frequency[token] = (
                self._document_frequency.get(token, 0) + 1
            )
            self._ensure_token_id(token)
        self._doc_count += 1
        self._total_length += len(tokens)

    def remove_document(self, chunk_id: str) -> None:
        self._remove_document(chunk_id)

    def rebuild(self, documents: Mapping[str, str]) -> None:
        self._reset()
        for chunk_id, text in documents.items():
            self.upsert_document(chunk_id, text)

    def validate(self, expected_chunk_ids: Iterable[str]) -> bool:
        expected = set(expected_chunk_ids)
        return self._doc_count == len(expected) and set(self._chunks) == expected

    def document_sparse_vector(self, text: str) -> tuple[list[int], list[float]]:
        tokens = tokenize(text)
        if not tokens:
            return [], []
        term_counts = Counter(tokens)
        doc_length = len(tokens)
        indices: list[int] = []
        values: list[float] = []
        average_length = self._average_document_length()
        for token, term_frequency in sorted(term_counts.items()):
            token_id = self._token_ids.get(token)
            frequency = self._document_frequency.get(token, 0)
            if token_id is None or frequency == 0:
                continue
            denominator = term_frequency + self._k1 * (
                1 - self._b + self._b * doc_length / average_length
            )
            weight = (
                self._idf(frequency)
                * (term_frequency * (self._k1 + 1))
                / denominator
            )
            if weight > 0:
                indices.append(token_id)
                values.append(weight)
        return indices, values

    def query_sparse_vector(self, query: str) -> tuple[list[int], list[float]]:
        term_counts = Counter(tokenize(query))
        indices: list[int] = []
        values: list[float] = []
        for token, term_frequency in sorted(term_counts.items()):
            token_id = self._token_ids.get(token)
            if token_id is None or self._document_frequency.get(token, 0) == 0:
                continue
            indices.append(token_id)
            values.append(float(term_frequency))
        return indices, values

    def _remove_document(self, chunk_id: str) -> None:
        record = self._chunks.pop(chunk_id, None)
        if record is None:
            return
        for token in record.get("tokens", []):
            remaining = self._document_frequency.get(token, 0) - 1
            if remaining > 0:
                self._document_frequency[token] = remaining
            else:
                self._document_frequency.pop(token, None)
        self._doc_count = max(0, self._doc_count - 1)
        self._total_length = max(
            0,
            self._total_length - int(record.get("length", 0)),
        )

    def _ensure_token_id(self, token: str) -> int:
        token_id = self._token_ids.get(token)
        if token_id is not None:
            return token_id
        token_id = self._next_token_id
        self._token_ids[token] = token_id
        self._next_token_id += 1
        return token_id

    def _average_document_length(self) -> float:
        if self._doc_count == 0:
            return 1.0
        return max(1.0, self._total_length / self._doc_count)

    def _idf(self, document_frequency: int) -> float:
        return math.log(
            1
            + (self._doc_count - document_frequency + 0.5)
            / (document_frequency + 0.5)
        )

    def _reset(self) -> None:
        self._doc_count = 0
        self._total_length = 0
        self._chunks = {}
        self._document_frequency = {}
        self._token_ids = {}
        self._next_token_id = 0


class PostgresBm25Repository:
    """Load and update BM25 JSONB state under a row lock."""

    def __init__(self, *, k1: float = 1.5, b: float = 0.75) -> None:
        self._k1 = k1
        self._b = b

    async def load(self, session: AsyncSession, *, for_update: bool = False) -> Bm25StateIndex:
        statement = select(Bm25State).where(Bm25State.key == STATE_KEY)
        if for_update:
            statement = statement.with_for_update()
        row = (await session.execute(statement)).scalar_one_or_none()
        return Bm25StateIndex.from_payload(
            row.payload if row else {},
            self._k1,
            self._b,
        )

    async def save(self, session: AsyncSession, index: Bm25StateIndex) -> None:
        row = await session.get(Bm25State, STATE_KEY, with_for_update=True)
        if row is None:
            row = Bm25State(key=STATE_KEY, payload=index.to_payload())
            session.add(row)
        else:
            row.payload = index.to_payload()
        await session.flush()

    async def upsert_document(
        self,
        session: AsyncSession,
        chunk_id: str,
        text: str,
    ) -> None:
        index = await self.load(session, for_update=True)
        index.upsert_document(chunk_id, text)
        await self.save(session, index)

    async def upsert_documents(
        self,
        session: AsyncSession,
        documents: Mapping[str, str],
    ) -> None:
        if not documents:
            return
        index = await self.load(session, for_update=True)
        for chunk_id, text in documents.items():
            index.upsert_document(chunk_id, text)
        await self.save(session, index)

    async def remove_document(
        self,
        session: AsyncSession,
        chunk_id: str,
    ) -> None:
        index = await self.load(session, for_update=True)
        index.remove_document(chunk_id)
        await self.save(session, index)

    async def remove_documents(
        self,
        session: AsyncSession,
        chunk_ids: Iterable[str],
    ) -> None:
        ids = [chunk_id for chunk_id in chunk_ids if chunk_id]
        if not ids:
            return
        index = await self.load(session, for_update=True)
        for chunk_id in ids:
            index.remove_document(chunk_id)
        await self.save(session, index)

    async def rebuild(
        self,
        session: AsyncSession,
        documents: Mapping[str, str],
    ) -> None:
        index = await self.load(session, for_update=True)
        index.rebuild(documents)
        await self.save(session, index)


postgres_bm25_repository = PostgresBm25Repository()


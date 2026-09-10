"""Persistent BM25 statistics used to build Qdrant sparse vectors."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import tempfile
import threading
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

TOKEN_PATTERN = re.compile(r"[a-z0-9]+")
STATS_VERSION = 1


def tokenize(text: str) -> list[str]:
    """Tokenize English paper text into lower-case alphanumeric terms."""
    if not text:
        return []
    return TOKEN_PATTERN.findall(text.lower())


class Bm25Index:
    """Maintain corpus-level BM25 statistics with atomic JSON persistence."""

    def __init__(self, path: Path, k1: float = 1.5, b: float = 0.75) -> None:
        self._path = Path(path)
        self._k1 = k1
        self._b = b
        self._lock = threading.RLock()
        self._doc_count = 0
        self._total_length = 0
        self._chunks: dict[str, dict[str, Any]] = {}
        self._document_frequency: dict[str, int] = {}
        self._token_ids: dict[str, int] = {}
        self._next_token_id = 0
        self.load()

    @property
    def doc_count(self) -> int:
        with self._lock:
            return self._doc_count

    @property
    def average_document_length(self) -> float:
        with self._lock:
            return self._average_document_length_locked()

    def load(self) -> None:
        """Load statistics from disk, resetting when the file is missing or invalid."""
        with self._lock:
            if not self._path.exists():
                self._reset_locked()
                return
            try:
                payload = json.loads(self._path.read_text(encoding="utf-8"))
                self._load_payload_locked(payload)
            except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
                logger.warning("BM25 index load failed, starting empty: %s", exc)
                self._reset_locked()

    def save(self) -> None:
        """Atomically persist the current statistics."""
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": STATS_VERSION,
                "doc_count": self._doc_count,
                "total_length": self._total_length,
                "chunks": self._chunks,
                "document_frequency": self._document_frequency,
                "token_ids": self._token_ids,
                "next_token_id": self._next_token_id,
            }
            temp_path: str | None = None
            try:
                fd, temp_path = tempfile.mkstemp(
                    prefix=f".{self._path.name}.",
                    suffix=".tmp",
                    dir=str(self._path.parent),
                )
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp_path, self._path)
            finally:
                if temp_path:
                    Path(temp_path).unlink(missing_ok=True)

    def upsert_document(self, chunk_id: str, text: str) -> None:
        """Add or replace one document and persist updated statistics."""
        tokens = tokenize(text)
        unique_tokens = sorted(set(tokens))
        with self._lock:
            self._remove_document_locked(chunk_id)
            self._chunks[chunk_id] = {
                "tokens": unique_tokens,
                "length": len(tokens),
            }
            for token in unique_tokens:
                self._document_frequency[token] = (
                    self._document_frequency.get(token, 0) + 1
                )
                self._ensure_token_id_locked(token)
            self._doc_count += 1
            self._total_length += len(tokens)
            self.save()

    def remove_document(self, chunk_id: str) -> None:
        """Remove one document and persist decremented statistics."""
        with self._lock:
            if chunk_id not in self._chunks:
                return
            self._remove_document_locked(chunk_id)
            self.save()

    def rebuild(self, documents: Mapping[str, str]) -> None:
        """Replace all statistics from a complete chunk-to-text mapping."""
        with self._lock:
            self._reset_locked()
            for chunk_id, text in documents.items():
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
                    self._ensure_token_id_locked(token)
                self._doc_count += 1
                self._total_length += len(tokens)
            self.save()

    def validate(self, expected_chunk_ids: Iterable[str]) -> bool:
        """Return whether the persisted document IDs match the external index."""
        expected = set(expected_chunk_ids)
        with self._lock:
            return self._doc_count == len(expected) and set(self._chunks) == expected

    def document_frequency(self, token: str) -> int:
        """Return the document frequency for a token."""
        with self._lock:
            return self._document_frequency.get(token, 0)

    def idf(self, token: str) -> float:
        """Return the BM25 inverse document frequency for a token."""
        with self._lock:
            return self._idf_locked(self._document_frequency.get(token, 0))

    def document_sparse_vector(self, text: str) -> tuple[list[int], list[float]]:
        """Build a BM25-weighted sparse vector for a document."""
        tokens = tokenize(text)
        if not tokens:
            return [], []

        term_counts = Counter(tokens)
        doc_length = len(tokens)
        indices: list[int] = []
        values: list[float] = []
        with self._lock:
            average_length = self._average_document_length_locked()
            for token, term_frequency in sorted(term_counts.items()):
                token_id = self._token_ids.get(token)
                frequency = self._document_frequency.get(token, 0)
                if token_id is None or frequency == 0:
                    continue
                denominator = term_frequency + self._k1 * (
                    1 - self._b + self._b * doc_length / average_length
                )
                weight = (
                    self._idf_locked(frequency)
                    * (term_frequency * (self._k1 + 1))
                    / denominator
                )
                if weight > 0:
                    indices.append(token_id)
                    values.append(weight)
        return indices, values

    def query_sparse_vector(self, query: str) -> tuple[list[int], list[float]]:
        """Build a query sparse vector using the persisted token vocabulary."""
        term_counts = Counter(tokenize(query))
        indices: list[int] = []
        values: list[float] = []
        with self._lock:
            for token, term_frequency in sorted(term_counts.items()):
                token_id = self._token_ids.get(token)
                if token_id is None or self._document_frequency.get(token, 0) == 0:
                    continue
                indices.append(token_id)
                values.append(float(term_frequency))
        return indices, values

    def _load_payload_locked(self, payload: Any) -> None:
        if not isinstance(payload, dict):
            raise ValueError("BM25 index payload must be an object")

        chunks = payload.get("chunks", {})
        document_frequency = payload.get("document_frequency", {})
        token_ids = payload.get("token_ids", {})
        if not isinstance(chunks, dict) or not isinstance(document_frequency, dict):
            raise ValueError("BM25 index payload contains invalid dictionaries")
        if not isinstance(token_ids, dict):
            raise ValueError("BM25 index payload contains invalid token IDs")

        self._chunks = {}
        for chunk_id, record in chunks.items():
            if not isinstance(record, dict):
                raise ValueError("BM25 chunk record must be an object")
            tokens = record.get("tokens", [])
            length = record.get("length", 0)
            if not isinstance(tokens, list) or not isinstance(length, int):
                raise ValueError("BM25 chunk record is malformed")
            self._chunks[str(chunk_id)] = {
                "tokens": [str(token) for token in tokens],
                "length": length,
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
        stored_next_token_id = int(
            payload.get("next_token_id", 0)
        )
        next_available_token_id = max(self._token_ids.values(), default=-1) + 1
        self._next_token_id = max(
            stored_next_token_id,
            next_available_token_id,
        )

    def _reset_locked(self) -> None:
        self._doc_count = 0
        self._total_length = 0
        self._chunks = {}
        self._document_frequency = {}
        self._token_ids = {}
        self._next_token_id = 0

    def _remove_document_locked(self, chunk_id: str) -> None:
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
            0, self._total_length - int(record.get("length", 0))
        )

    def _ensure_token_id_locked(self, token: str) -> int:
        token_id = self._token_ids.get(token)
        if token_id is not None:
            return token_id
        token_id = self._next_token_id
        self._token_ids[token] = token_id
        self._next_token_id += 1
        return token_id

    def _average_document_length_locked(self) -> float:
        if self._doc_count == 0:
            return 1.0
        return max(1.0, self._total_length / self._doc_count)

    def _idf_locked(self, document_frequency: int) -> float:
        return math.log(
            1
            + (self._doc_count - document_frequency + 0.5)
            / (document_frequency + 0.5)
        )

"""Provider batch limits and positional integrity for paper embeddings."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.config import Settings, settings
from app.services.vector_store import VectorStore


@pytest.mark.asyncio
@pytest.mark.parametrize("requested,limit,count,sizes", [
    (32, 20, 45, [20, 20, 5]), (3, 20, 7, [3, 3, 1]),
    (32, 20, 20, [20]), (32, 20, 0, []), (40, 40, 41, [40, 1]),
])
async def test_batches_respect_provider_limit_and_preserve_order(monkeypatch, requested, limit, count, sizes):
    monkeypatch.setattr(settings, "embedding_batch_size", requested)
    monkeypatch.setattr(settings, "embedding_max_batch_size", limit)
    monkeypatch.setattr(settings, "service_protection_enabled", False)

    async def create(*, input, **kwargs):
        assert len(input) <= limit
        # Providers may return items in a different order, identified by index.
        return SimpleNamespace(data=[SimpleNamespace(index=i, embedding=[float(value)])
                                     for i, value in reversed(list(enumerate(input)))])

    create = AsyncMock(side_effect=create)
    store = object.__new__(VectorStore)
    store._embedding_client = SimpleNamespace(embeddings=SimpleNamespace(create=create))
    assert await store._embed_texts([str(i) for i in range(count)]) == [[float(i)] for i in range(count)]
    assert [len(call.kwargs["input"]) for call in create.await_args_list] == sizes


@pytest.mark.asyncio
@pytest.mark.parametrize("indices", [[0], [0, 0], [0, 2], [0, 1, 2]])
async def test_incomplete_or_misaligned_response_is_rejected(monkeypatch, indices):
    monkeypatch.setattr(settings, "service_protection_enabled", False)
    store = object.__new__(VectorStore)
    response = SimpleNamespace(data=[SimpleNamespace(index=i, embedding=[1.0]) for i in indices])
    store._embedding_client = SimpleNamespace(embeddings=SimpleNamespace(create=AsyncMock(return_value=response)))
    with pytest.raises(ValueError, match="indices"):
        await store._embed_texts(["first", "second"])


@pytest.mark.parametrize("field", ["embedding_batch_size", "embedding_max_batch_size"])
def test_nonpositive_batch_config_rejected(field):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{field: 0})

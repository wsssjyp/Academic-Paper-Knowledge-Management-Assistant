import os

import pytest

from app.config import settings
from app.services.vector_store import VectorStore


@pytest.mark.integration
def test_configured_embedding_api_is_available() -> None:
    if not os.getenv("RUN_EMBEDDING_API_TEST"):
        pytest.skip("set RUN_EMBEDDING_API_TEST=1 to call the embedding API")
    if not settings.embedding_api_key:
        pytest.fail("EMBEDDING_API_KEY is required for the live embedding test")

    store = VectorStore()
    vectors = store._embed_texts(["embedding availability test"])

    assert len(vectors) == 1
    assert vectors[0]
    assert all(isinstance(value, (int, float)) for value in vectors[0])

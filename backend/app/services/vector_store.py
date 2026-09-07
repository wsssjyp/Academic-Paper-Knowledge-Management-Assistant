"""ChromaDB 向量存储服务，提供论文 abstract 的语义索引和检索。"""

import logging

import chromadb
from openai import OpenAI

from app.config import settings
from app.models.paper import ParsedPaper

logger = logging.getLogger(__name__)

# 向量化模型
EMBEDDING_MODEL = "text-embedding-3-small"


class VectorStore:
    """管理 ChromaDB 论文向量存储，支持初始化和语义搜索。"""

    def __init__(self) -> None:
        """使用 PersistentClient 初始化 ChromaDB，数据持久化到磁盘。"""
        persist_dir = settings.chroma_persist_dir
        self._client = chromadb.PersistentClient(path=persist_dir)
        self._collection = None
        logger.info("ChromaDB client initialized, persist_dir=%s", persist_dir)

    def init_collection(self) -> None:
        """获取或创建 papers 集合，使用 cosine 距离度量。"""
        self._collection = self._client.get_or_create_collection(
            name="papers",
            metadata={"hnsw:space": "cosine"},
        )
        logger.info("ChromaDB collection 'papers' ready, count=%d", self._collection.count())

    def index_paper(self, paper: ParsedPaper) -> None:
        """将论文 abstract 向量化后存入 ChromaDB。

        abstract 为空时跳过。
        """
        if not paper.abstract or not paper.abstract.strip():
            logger.info("Skipping vector index for paper %s: no abstract", paper.paper_id)
            return

        if self._collection is None:
            self.init_collection()

        openai_client = OpenAI(api_key=settings.openai_api_key)
        try:
            response = openai_client.embeddings.create(
                model=EMBEDDING_MODEL,
                input=paper.abstract,
            )
            embedding = response.data[0].embedding
        except Exception as exc:
            logger.error("OpenAI embedding failed for paper %s: %s", paper.paper_id, exc)
            return

        # 构建 metadata
        metadata = {
            "title": paper.title,
            "authors": ", ".join(paper.authors) if paper.authors else "",
            "year": paper.year or 0,
            "arxiv_id": paper.arxiv_id or "",
        }

        # upsert keeps reprocessing a paper idempotent.
        self._collection.upsert(
            ids=[paper.paper_id],
            embeddings=[embedding],
            metadatas=[metadata],
        )
        logger.info("Paper %s indexed in ChromaDB", paper.paper_id)

    def semantic_search(self, query: str, k: int = 10) -> list[dict]:
        """对查询文本向量化后在 ChromaDB 中检索 Top-K 论文。

        Returns:
            list[dict]: 每项包含 paper_id / title / distance。
        """
        if self._collection is None:
            self.init_collection()

        openai_client = OpenAI(api_key=settings.openai_api_key)
        try:
            response = openai_client.embeddings.create(
                model=EMBEDDING_MODEL,
                input=query,
            )
            query_embedding = response.data[0].embedding
        except Exception as exc:
            logger.error("OpenAI embedding failed for search query: %s", exc)
            return []

        results = self._collection.query(
            query_embeddings=[query_embedding],
            n_results=k,
        )

        output: list[dict] = []
        if not results["ids"] or not results["ids"][0]:
            return output

        for i, paper_id in enumerate(results["ids"][0]):
            meta = results["metadatas"][0][i] if results.get("metadatas") and results["metadatas"][0] else {}
            distance = results["distances"][0][i] if results.get("distances") and results["distances"][0] else 0.0
            output.append({
                "paper_id": paper_id,
                "title": meta.get("title", ""),
                "distance": distance,
            })

        return output


# 模块级单例
vector_store = VectorStore()

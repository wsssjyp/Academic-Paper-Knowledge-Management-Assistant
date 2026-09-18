"""Tool-specific evidence extraction."""

from __future__ import annotations

import json
from typing import Any, Protocol

from pydantic import BaseModel, Field

from app.agent.tools.base import ToolResult


class EvidenceDraft(BaseModel):
    """Evidence proposed by a tool before it is persisted."""

    source_type: str
    paper_id: str | None = None
    chunk_id: str | None = None
    page: int | None = None
    excerpt: str
    score: float | None = None
    graph_path: list[str] | None = None


class EvidenceExtractor(Protocol):
    """Convert one tool result into append-only evidence drafts."""

    def extract(
        self,
        args: BaseModel,
        result: ToolResult,
    ) -> list[EvidenceDraft]:
        ...


class PaperReadEvidenceExtractor:
    def extract(
        self,
        args: BaseModel,
        result: ToolResult,
    ) -> list[EvidenceDraft]:
        data = result.data if isinstance(result.data, dict) else {}
        excerpt = str(data.get("excerpt") or data.get("text") or "").strip()
        if not excerpt:
            return []
        return [
            EvidenceDraft(
                source_type="paper",
                paper_id=data.get("paper_id") or getattr(args, "paper_id", None),
                chunk_id=data.get("chunk_id"),
                page=data.get("page"),
                excerpt=excerpt,
            )
        ]


class QdrantEvidenceExtractor:
    def extract(
        self,
        args: BaseModel,
        result: ToolResult,
    ) -> list[EvidenceDraft]:
        data = result.data if isinstance(result.data, dict) else {}
        results = data.get("results")
        if not isinstance(results, list):
            return []
        drafts: list[EvidenceDraft] = []
        for item in results:
            if not isinstance(item, dict):
                continue
            paper_id = item.get("paper_id")
            title = str(item.get("title") or "").strip()
            abstract = str(item.get("abstract") or "").strip()
            excerpt = "\n\n".join(part for part in (title, abstract) if part)
            if not excerpt:
                continue
            drafts.append(
                EvidenceDraft(
                    source_type="vector",
                    paper_id=str(paper_id) if paper_id is not None else None,
                    chunk_id=(
                        f"{paper_id}:summary"
                        if paper_id is not None
                        else None
                    ),
                    excerpt=excerpt,
                    score=(
                        float(item["score"])
                        if item.get("score") is not None
                        else None
                    ),
                )
            )
        return drafts


class Neo4jEvidenceExtractor:
    def extract(
        self,
        args: BaseModel,
        result: ToolResult,
    ) -> list[EvidenceDraft]:
        data = result.data if isinstance(result.data, dict) else {}
        edges = data.get("edges")
        if not isinstance(edges, list):
            return []
        drafts: list[EvidenceDraft] = []
        for edge in edges:
            if not isinstance(edge, dict):
                continue
            source = self._node_label(edge.get("source"))
            target = edge.get("target")
            target_label = self._node_label(target)
            relation = str(edge.get("type") or "")
            if not relation or not source or not target_label:
                continue
            graph_path = [source, relation, target_label]
            excerpt = " -> ".join(graph_path)
            paper_id = self._paper_id(target) or self._paper_id(edge.get("source"))
            if paper_id is None:
                paper_id = getattr(args, "paper_id", None)
            drafts.append(
                EvidenceDraft(
                    source_type="neo4j",
                    paper_id=paper_id,
                    excerpt=excerpt,
                    graph_path=graph_path,
                )
            )
        return drafts

    @staticmethod
    def _node_label(value: Any) -> str:
        if not isinstance(value, dict):
            return ""
        if value.get("paper_id") is not None:
            return f"Paper:{value['paper_id']}"
        if value.get("name") is not None:
            if value.get("paper_count") is not None:
                return f"Method:{value['name']}"
            if "directions" in value or "title" in value:
                return f"Paper:{value.get('paper_id', value.get('name'))}"
            return f"Node:{value['name']}"
        return ""

    @staticmethod
    def _paper_id(value: Any) -> str | None:
        if not isinstance(value, dict):
            return None
        paper_id = value.get("paper_id")
        return str(paper_id) if paper_id is not None else None


paper_read_evidence = PaperReadEvidenceExtractor()
qdrant_evidence = QdrantEvidenceExtractor()
neo4j_evidence = Neo4jEvidenceExtractor()


def evidence_to_text(draft: EvidenceDraft) -> str:
    """Return a compact debug representation of an evidence draft."""
    return json.dumps(draft.model_dump(mode="json"), ensure_ascii=False)

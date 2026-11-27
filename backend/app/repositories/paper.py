"""Postgres-backed paper, relation, and upload persistence."""

from __future__ import annotations

from typing import Any

from sqlalchemy import cast, delete, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.paper import ParsedPaper, TagSet
from app.models.orm import (
    Direction,
    Method,
    Paper,
    PaperChunk,
    PaperRelation,
    Upload,
)


def paper_to_dict(paper: Paper) -> dict[str, Any]:
    """Serialize a Paper row into the API representation."""
    return {
        "paper_id": paper.paper_id,
        "title": paper.title,
        "authors": paper.authors or [],
        "year": paper.year,
        "abstract": paper.abstract,
        "arxiv_id": paper.arxiv_id,
        "filename": paper.filename,
        "dedup_key": paper.dedup_key,
        "file_hash": paper.file_hash,
        "status": paper.status,
        "error": paper.error,
        "raw_keywords": paper.raw_keywords or [],
        "directions": paper.directions or [],
        "proposed_methods": paper.proposed_methods or [],
        "compared_methods": paper.compared_methods or [],
        "innovations": paper.innovations or [],
        "datasets": paper.datasets or [],
        "result_summaries": paper.result_summaries or [],
        "method_improvements": paper.method_improvements or [],
        "tags": {
            "directions": paper.directions or [],
            "proposed_methods": paper.proposed_methods or [],
            "compared_methods": paper.compared_methods or [],
            "datasets": paper.datasets or [],
            "innovations": paper.innovations or [],
            "result_summaries": paper.result_summaries or [],
            "raw_keywords": paper.raw_keywords or [],
            "method_improvements": paper.method_improvements or [],
        },
        "created_at": paper.created_at,
        "updated_at": paper.updated_at,
    }


def chunk_to_dict(chunk: PaperChunk) -> dict[str, Any]:
    """Serialize a chunk into the evidence representation."""
    metadata = chunk.metadata_json or {}
    evidence_text = chunk.content
    if metadata.get("parsing_revision"):
        from app.services.semantic_chunking import serialize_evidence
        evidence_text = serialize_evidence(chunk.content, metadata)
    return {
        **metadata,
        "evidence_text": evidence_text,
        "chunk_id": chunk.chunk_id,
        "paper_id": chunk.paper_id,
        "chunk_index": chunk.chunk_index,
        "content": chunk.content,
        "page_start": chunk.page_start,
        "page_end": chunk.page_end,
        "section": chunk.section,
        "previous_chunk_id": chunk.previous_chunk_id,
        "next_chunk_id": chunk.next_chunk_id,
        "metadata": chunk.metadata_json or {},
        "created_at": chunk.created_at,
    }


class PaperRepository:
    """Durable operations for papers, uploads, and their relations."""

    async def get(self, session: AsyncSession, paper_id: str) -> Paper | None:
        return await session.get(Paper, paper_id)

    async def find_by_dedup(
        self,
        session: AsyncSession,
        dedup_key: str,
    ) -> Paper | None:
        if not dedup_key:
            return None
        result = await session.execute(
            select(Paper).where(
                or_(Paper.dedup_key == dedup_key, Paper.paper_id == dedup_key)
            )
        )
        return result.scalar_one_or_none()

    async def create_upload(
        self,
        session: AsyncSession,
        *,
        user_id: str,
        filename: str,
        file_path: str,
        upload_id: str,
    ) -> Upload:
        upload = Upload(
            id=upload_id,
            user_id=user_id,
            filename=filename,
            file_path=file_path,
            status="queued",
        )
        session.add(upload)
        await session.flush()
        return upload

    async def update_upload(
        self,
        session: AsyncSession,
        upload_id: str,
        *,
        paper_id: str | None = None,
        status: str | None = None,
        error: str | None = None,
    ) -> Upload | None:
        upload = await session.get(Upload, upload_id)
        if upload is None:
            return None
        if paper_id is not None:
            upload.paper_id = paper_id
        if status is not None:
            upload.status = status
        if error is not None:
            upload.error = error
        await session.flush()
        return upload

    async def upsert_paper(
        self,
        session: AsyncSession,
        paper: ParsedPaper,
        *,
        status: str = "ready",
        error: str | None = None,
    ) -> Paper:
        """Create or replace a paper while preserving its relations."""
        tags = paper.tags
        values = {
            "paper_id": paper.paper_id,
            "title": paper.title,
            "authors": paper.authors,
            "year": paper.year,
            "abstract": paper.abstract,
            "arxiv_id": paper.arxiv_id,
            "filename": paper.filename,
            "dedup_key": paper.dedup_key,
            "file_hash": paper.file_hash,
            "status": status,
            "error": error,
            "raw_keywords": tags.raw_keywords if tags else [],
            "directions": tags.directions if tags else [],
            "proposed_methods": tags.proposed_methods if tags else [],
            "compared_methods": tags.compared_methods if tags else [],
            "innovations": tags.innovations if tags else [],
            "datasets": tags.datasets if tags else [],
            "result_summaries": tags.result_summaries if tags else [],
            "experiments": [row.model_dump() for row in tags.experiments] if tags else [],
            "research_relations": [row.model_dump() for row in tags.research_relations] if tags else [],
            "method_improvements": tags.method_improvements if tags else [],
        }
        statement = insert(Paper).values(**values)
        statement = statement.on_conflict_do_update(
            index_elements=[Paper.paper_id],
            set_={
                key: getattr(statement.excluded, key)
                for key in values
                if key != "paper_id"
            },
        )
        await session.execute(statement)
        await session.flush()
        loaded = await session.get(Paper, paper.paper_id)
        if loaded is None:
            raise RuntimeError(f"paper upsert failed for {paper.paper_id}")
        return loaded

    async def save_tags(
        self,
        session: AsyncSession,
        paper_id: str,
        tags: TagSet,
        *,
        status: str = "ready",
    ) -> Paper:
        paper = await session.get(Paper, paper_id)
        if paper is None:
            raise ValueError(f"paper not found: {paper_id}")
        paper.raw_keywords = tags.raw_keywords
        paper.directions = tags.directions
        paper.proposed_methods = tags.proposed_methods
        paper.compared_methods = tags.compared_methods
        paper.innovations = tags.innovations
        paper.datasets = tags.datasets
        paper.result_summaries = tags.result_summaries
        paper.experiments = [row.model_dump() for row in tags.experiments]
        paper.research_relations = [row.model_dump() for row in tags.research_relations]
        paper.method_improvements = tags.method_improvements
        paper.status = status
        paper.error = None
        await session.flush()
        return paper

    async def mark_failed(
        self,
        session: AsyncSession,
        paper_id: str,
        error: str,
    ) -> None:
        paper = await session.get(Paper, paper_id)
        if paper is not None:
            paper.status = "failed"
            paper.error = error[:2000]
            await session.flush()

    async def list(self, session: AsyncSession) -> list[Paper]:
        result = await session.execute(select(Paper).order_by(Paper.title))
        return list(result.scalars().all())

    async def delete(self, session: AsyncSession, paper_id: str) -> bool:
        paper = await session.get(Paper, paper_id)
        if paper is None:
            return False
        await session.execute(delete(PaperChunk).where(PaperChunk.paper_id == paper_id))
        await session.execute(
            delete(PaperRelation).where(
                or_(
                    (PaperRelation.source_type == "Paper")
                    & (PaperRelation.source_id == paper_id),
                    (PaperRelation.target_type == "Paper")
                    & (PaperRelation.target_id == paper_id),
                )
            )
        )
        await session.execute(delete(Paper).where(Paper.paper_id == paper_id))
        return True

    async def replace_chunks(
        self,
        session: AsyncSession,
        paper: ParsedPaper,
    ) -> list[PaperChunk]:
        """Replace stored chunks for a paper using stable chunk identifiers."""
        await session.execute(
            delete(PaperChunk).where(PaperChunk.paper_id == paper.paper_id)
        )
        chunks: list[PaperChunk] = []
        for index, content in enumerate(paper.chunks):
            metadata = (
                paper.chunk_metadata[index]
                if index < len(paper.chunk_metadata)
                else {}
            )
            chunk = PaperChunk(
                chunk_id=metadata.get("chunk_id") or f"{paper.paper_id}:c{index:04d}",
                paper_id=paper.paper_id,
                chunk_index=index,
                content=content,
                page_start=metadata.get("page_start"),
                page_end=metadata.get("page_end"),
                section=str(metadata.get("section") or "")[:300],
                metadata_json={
                    key: value
                    for key, value in metadata.items()
                    if key
                    not in {
                        "chunk_index",
                        "page_start",
                        "page_end",
                        "section",
                    }
                },
            )
            chunks.append(chunk)
            session.add(chunk)
        for index, chunk in enumerate(chunks):
            chunk.previous_chunk_id = chunks[index - 1].chunk_id if index else None
            chunk.next_chunk_id = (
                chunks[index + 1].chunk_id if index + 1 < len(chunks) else None
            )
        await session.flush()
        return chunks

    async def list_chunks(
        self,
        session: AsyncSession,
        paper_id: str,
    ) -> list[PaperChunk]:
        result = await session.execute(
            select(PaperChunk)
            .where(PaperChunk.paper_id == paper_id)
            .order_by(PaperChunk.chunk_index.asc())
        )
        return list(result.scalars().all())

    async def get_chunk(
        self,
        session: AsyncSession,
        chunk_id: str,
    ) -> PaperChunk | None:
        return await session.get(PaperChunk, chunk_id)

    async def get_chunk_context(
        self,
        session: AsyncSession,
        chunk_id: str,
        *,
        radius: int = 1,
    ) -> list[PaperChunk]:
        chunk = await session.get(PaperChunk, chunk_id)
        if chunk is None:
            return []
        result = await session.execute(
            select(PaperChunk)
            .where(
                PaperChunk.paper_id == chunk.paper_id,
                PaperChunk.chunk_index >= max(0, chunk.chunk_index - radius),
                PaperChunk.chunk_index <= chunk.chunk_index + radius,
            )
            .order_by(PaperChunk.chunk_index.asc())
        )
        return list(result.scalars().all())

    async def replace_relations(
        self,
        session: AsyncSession,
        paper: Paper,
        tags: TagSet,
    ) -> None:
        """Replace the paper's direct graph relations using the compact schema."""
        await session.execute(
            delete(PaperRelation).where(
                or_(
                    (PaperRelation.source_type == "Paper")
                    & (PaperRelation.source_id == paper.paper_id),
                    (PaperRelation.source_type == "Method")
                    & (PaperRelation.target_type == "Paper")
                    & (PaperRelation.target_id == paper.paper_id),
                )
            )
        )
        for direction in dict.fromkeys(value[:200] for value in tags.directions):
            await session.execute(insert(Direction).values(name=direction).on_conflict_do_nothing())
            await session.execute(
                insert(PaperRelation).values(
                    relation_type="BELONGS_TO",
                    source_type="Paper",
                    source_id=paper.paper_id,
                    target_type="Direction",
                    target_id=direction,
                ).on_conflict_do_nothing(constraint="uq_paper_relations_edge")
            )
        for method in dict.fromkeys(value[:200] for value in tags.proposed_methods):
            await session.execute(insert(Method).values(name=method).on_conflict_do_nothing())
            await session.execute(
                insert(PaperRelation).values(
                    relation_type="PROPOSES",
                    source_type="Paper",
                    source_id=paper.paper_id,
                    target_type="Method",
                    target_id=method,
                ).on_conflict_do_nothing(constraint="uq_paper_relations_edge")
            )
        for method in dict.fromkeys(value[:200] for value in tags.compared_methods):
            await session.execute(insert(Method).values(name=method).on_conflict_do_nothing())
            await session.execute(
                insert(PaperRelation).values(
                    relation_type="COMPARES_WITH",
                    source_type="Paper",
                    source_id=paper.paper_id,
                    target_type="Method",
                    target_id=method,
                ).on_conflict_do_nothing(constraint="uq_paper_relations_edge")
            )
        improvements: dict[tuple[str, str], list[str]] = {}
        for item in tags.method_improvements:
            if not isinstance(item, dict):
                continue
            improved = str(item.get("improved_method", "")).strip()
            baseline = str(item.get("baseline_method", "")).strip()
            if not improved or not baseline:
                continue
            descriptions = improvements.setdefault((improved[:200], baseline[:200]), [])
            description = str(item.get("description", ""))[:2000]
            if description not in descriptions:
                descriptions.append(description)
        for (improved, baseline), descriptions in improvements.items():
            await session.execute(insert(Method).values(name=improved).on_conflict_do_nothing())
            await session.execute(insert(Method).values(name=baseline).on_conflict_do_nothing())
            statement = insert(PaperRelation).values(
                relation_type="IMPROVES_ON",
                source_type="Method",
                source_id=improved,
                target_type="Method",
                target_id=baseline,
                metadata_json={
                    "description": descriptions[0],
                    "sources": {paper.paper_id: descriptions},
                },
            )
            # Merge provenance atomically: retries replace this paper's evidence,
            # while concurrent papers and legacy metadata remain intact.
            sources = func.coalesce(PaperRelation.metadata_json["sources"], cast({}, JSONB))
            await session.execute(
                statement.on_conflict_do_update(
                    constraint="uq_paper_relations_edge",
                    set_={"metadata": PaperRelation.metadata_json.op("||")(
                        func.jsonb_build_object("sources", sources.op("||")(
                            statement.excluded.metadata["sources"]
                        ))
                    )},
                )
            )
        await session.flush()

    async def create_relation(
        self,
        session: AsyncSession,
        *,
        relation_type: str,
        source_type: str,
        source_id: str,
        target_type: str,
        target_id: str,
        metadata: dict[str, Any] | None = None,
    ) -> PaperRelation:
        """Create one whitelisted relation and return the persisted edge."""
        allowed = {
            "BELONGS_TO": ("Paper", "Direction"),
            "PROPOSES": ("Paper", "Method"),
            "COMPARES_WITH": ("Paper", "Method"),
            "IMPROVES_ON": ("Method", "Method"),
        }
        expected = allowed.get(relation_type)
        if expected is None:
            raise ValueError(f"unsupported relation type: {relation_type}")
        if (source_type, target_type) != expected:
            raise ValueError(
                f"{relation_type} requires {expected[0]} -> {expected[1]}"
            )
        if source_type == "Paper":
            source = await session.get(Paper, source_id)
            if source is None:
                raise ValueError(f"paper not found: {source_id}")
        elif source_type == "Method":
            await session.merge(Method(name=source_id[:200]))
        if target_type == "Direction":
            await session.merge(Direction(name=target_id[:200]))
        elif target_type == "Method":
            await session.merge(Method(name=target_id[:200]))
        relation = PaperRelation(
            relation_type=relation_type,
            source_type=source_type,
            source_id=source_id[:200],
            target_type=target_type,
            target_id=target_id[:200],
            metadata_json=metadata or {},
        )
        session.add(relation)
        await session.flush()
        return relation

    async def graph_subgraph(
        self,
        session: AsyncSession,
        paper_id: str,
        *,
        depth: int = 1,
    ) -> dict[str, Any]:
        """Return a bounded subgraph around a paper using the relational schema."""
        paper = await session.get(Paper, paper_id)
        if paper is None:
            return {"paper": None, "edges": [], "nodes": []}

        direct_edges = list(
            (
                await session.execute(
                    select(PaperRelation).where(
                        PaperRelation.source_type == "Paper",
                        PaperRelation.source_id == paper_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        nodes: list[dict[str, Any]] = [paper_to_dict(paper)]
        seen_nodes = {("Paper", paper_id)}
        edges: list[dict[str, Any]] = []

        for relation in direct_edges:
            target = await self._resolve_target(session, relation)
            if target is None:
                continue
            target_key = (relation.target_type, relation.target_id)
            if target_key not in seen_nodes:
                nodes.append(target)
                seen_nodes.add(target_key)
            if relation.target_type == "Method":
                target["paper_count"] = await self._method_paper_count(
                    session,
                    relation.target_id,
                )
            edges.append(
                {
                    "type": relation.relation_type,
                    "source": paper_id,
                    "source_type": "Paper",
                    "target": relation.target_id,
                    "target_type": relation.target_type,
                }
            )

        if depth > 1:
            method_ids = [
                relation.target_id
                for relation in direct_edges
                if relation.target_type == "Method"
            ]
            if method_ids:
                second_edges = list(
                    (
                        await session.execute(
                            select(PaperRelation).where(
                                PaperRelation.relation_type == "IMPROVES_ON",
                                PaperRelation.source_type == "Method",
                                PaperRelation.source_id.in_(method_ids),
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                for relation in second_edges:
                    edges.append(
                        {
                            "type": relation.relation_type,
                            "source": relation.source_id,
                            "source_type": "Method",
                            "target": relation.target_id,
                            "target_type": "Method",
                        }
                    )
                    if (
                        "Method",
                        relation.source_id,
                    ) not in seen_nodes:
                        nodes.append({"name": relation.source_id, "type": "Method"})
                        seen_nodes.add(("Method", relation.source_id))
                    if (
                        "Method",
                        relation.target_id,
                    ) not in seen_nodes:
                        nodes.append({"name": relation.target_id, "type": "Method"})
                        seen_nodes.add(("Method", relation.target_id))

        # Add a uniform display contract without removing the legacy fields used
        # by business tools and older clients. Typed IDs avoid name collisions.
        labels: dict[tuple[str, str], str] = {}
        for node in nodes:
            kind = str(node.get("type") or "Paper")
            identity = str(node.get("paper_id") or node.get("name") or "")
            label = str(node.get("title") or node.get("name") or identity)
            node.update(id=f"{kind}:{identity}", type=kind, label=label, name=label)
            labels[kind, identity] = label
        for edge in edges:
            source_kind = edge["source_type"]
            target_kind = edge["target_type"]
            edge.update(
                source_id=f"{source_kind}:{edge['source']}",
                target_id=f"{target_kind}:{edge['target']}",
                source_label=labels.get((source_kind, edge["source"]), edge["source"]),
                target_label=labels.get((target_kind, edge["target"]), edge["target"]),
            )
        return {"paper": paper_to_dict(paper), "edges": edges, "nodes": nodes}

    async def _resolve_target(
        self,
        session: AsyncSession,
        relation: PaperRelation,
    ) -> dict[str, Any] | None:
        if relation.target_type == "Direction":
            row = await session.get(Direction, relation.target_id)
            return {"name": row.name, "type": "Direction"} if row else None
        if relation.target_type == "Method":
            row = await session.get(Method, relation.target_id)
            return {"name": row.name, "type": "Method"} if row else None
        if relation.target_type == "Paper":
            row = await session.get(Paper, relation.target_id)
            return paper_to_dict(row) if row else None
        return None

    async def _method_paper_count(
        self,
        session: AsyncSession,
        method_name: str,
    ) -> int:
        result = await session.execute(
            select(PaperRelation.id).where(
                PaperRelation.target_type == "Method",
                PaperRelation.target_id == method_name,
                PaperRelation.source_type == "Paper",
                PaperRelation.relation_type.in_(["PROPOSES", "COMPARES_WITH"]),
            )
        )
        return len(result.scalars().all())


paper_repository = PaperRepository()

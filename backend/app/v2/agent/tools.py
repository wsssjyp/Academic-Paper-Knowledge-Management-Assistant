"""Internal capabilities exposed to the v2 agent runtime."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field
from langgraph.types import interrupt

from app.v2.agent.capabilities import ToolContext, ToolRegistry, ToolSpec
from app.v2.db import session_scope
from app.v2.repositories.paper import paper_repository, paper_to_dict
from app.v2.services.paper_search import external_search_service
from app.v2.services.vector_store import vector_store_v2


class SearchArgs(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    k: int = Field(default=8, ge=1, le=30)


class PaperIdArgs(BaseModel):
    paper_id: str = Field(min_length=1, max_length=300)


class EmptyArgs(BaseModel):
    pass


class GraphQueryArgs(BaseModel):
    paper_id: str = Field(min_length=1, max_length=300)
    depth: int = Field(default=2, ge=1, le=3)


class ChunkSearchArgs(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    paper_id: str | None = Field(default=None, max_length=300)
    k: int = Field(default=8, ge=1, le=30)


class ChunkIdArgs(BaseModel):
    chunk_id: str = Field(min_length=1, max_length=400)


class ChunkContextArgs(BaseModel):
    chunk_id: str = Field(min_length=1, max_length=400)
    radius: int = Field(default=1, ge=1, le=3)


class ExternalSearchArgs(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    sources: list[str] = Field(
        default_factory=lambda: ["arxiv", "openalex", "semantic_scholar"],
        max_length=3,
    )
    limit: int = Field(default=10, ge=1, le=30)


class RelationCreateArgs(BaseModel):
    relation_type: str = Field(pattern="^(BELONGS_TO|PROPOSES|COMPARES_WITH|IMPROVES_ON)$")
    source_type: str = Field(pattern="^(Paper|Method)$")
    source_id: str = Field(min_length=1, max_length=300)
    target_type: str = Field(pattern="^(Direction|Method)$")
    target_id: str = Field(min_length=1, max_length=300)
    reason: str = Field(default="", max_length=2000)


class InformationRequestArgs(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    reason: str = Field(default="", max_length=1000)


def _paper_evidence(paper: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": f"paper:{paper['paper_id']}",
        "type": "paper",
        "paper_id": paper["paper_id"],
        "title": paper["title"],
        "snippet": paper.get("abstract", "")[:2000],
        "metadata": {
            "authors": paper.get("authors", []),
            "year": paper.get("year"),
            "tags": paper.get("tags", {}),
        },
    }


def _chunk_evidence(chunk: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": chunk["chunk_id"],
        "type": "chunk",
        "paper_id": chunk["paper_id"],
        "chunk_id": chunk["chunk_id"],
        "title": chunk.get("title", ""),
        "snippet": chunk.get("content", "")[:4000],
        "metadata": {
            "page_start": chunk.get("page_start"),
            "page_end": chunk.get("page_end"),
            "section": chunk.get("section", ""),
            "rank": chunk.get("rank"),
            "score": chunk.get("score"),
        },
    }


def _external_evidence(paper: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": f"external:{paper['source']}:{paper['source_id']}",
        "type": "external_paper",
        "paper_id": paper["source_id"],
        "title": paper.get("title", ""),
        "snippet": str(paper.get("abstract") or "")[:4000],
        "metadata": {
            "source": paper.get("source"),
            "doi": paper.get("doi"),
            "year": paper.get("year"),
            "url": paper.get("url"),
        },
    }


async def _external_search(
    args: ExternalSearchArgs,
    context: ToolContext,
) -> dict[str, Any]:
    response = await external_search_service.search(
        args.query,
        sources=args.sources,
        limit=args.limit,
    )
    papers = [paper.model_dump() for paper in response.papers]
    return {
        "papers": papers,
        "sources_used": response.sources_used,
        "errors": response.errors,
        "evidence": [_external_evidence(paper) for paper in papers],
    }


async def _search_chunks(
    args: ChunkSearchArgs,
    context: ToolContext,
) -> dict[str, Any]:
    async with session_scope() as session:
        results = await vector_store_v2.hybrid_search(
            session,
            args.query,
            args.k,
            paper_id=args.paper_id,
        )
    return {
        "chunks": results,
        "evidence": [_chunk_evidence(result) for result in results],
    }


async def _read_chunk(args: ChunkIdArgs, context: ToolContext) -> dict[str, Any]:
    async with session_scope() as session:
        chunk = await paper_repository.get_chunk(session, args.chunk_id)
        if chunk is None:
            raise ValueError(f"chunk not found: {args.chunk_id}")
        item = {
            "chunk_id": chunk.chunk_id,
            "paper_id": chunk.paper_id,
            "chunk_index": chunk.chunk_index,
            "content": chunk.content,
            "page_start": chunk.page_start,
            "page_end": chunk.page_end,
            "section": chunk.section,
        }
    return {"chunk": item, "evidence": [_chunk_evidence(item)]}


async def _get_chunk_context(
    args: ChunkContextArgs,
    context: ToolContext,
) -> dict[str, Any]:
    async with session_scope() as session:
        chunks = await paper_repository.get_chunk_context(
            session,
            args.chunk_id,
            radius=args.radius,
        )
    items = [
        {
            "chunk_id": chunk.chunk_id,
            "paper_id": chunk.paper_id,
            "chunk_index": chunk.chunk_index,
            "content": chunk.content,
            "page_start": chunk.page_start,
            "page_end": chunk.page_end,
            "section": chunk.section,
        }
        for chunk in chunks
    ]
    return {
        "chunks": items,
        "evidence": [_chunk_evidence(item) for item in items],
    }


async def _paper_search(
    args: SearchArgs,
    context: ToolContext,
) -> dict[str, Any]:
    async with session_scope() as session:
        results = await vector_store_v2.hybrid_search(session, args.query, args.k)
        papers = []
        evidence = []
        for result in results:
            paper = await paper_repository.get(session, result["paper_id"])
            item = paper_to_dict(paper) if paper else result
            papers.append(item)
            evidence.append(_paper_evidence(item))
    return {"results": papers, "evidence": evidence}


async def _paper_read(args: PaperIdArgs, context: ToolContext) -> dict[str, Any]:
    async with session_scope() as session:
        paper = await paper_repository.get(session, args.paper_id)
        if paper is None:
            raise ValueError(f"paper not found: {args.paper_id}")
        item = paper_to_dict(paper)
        chunk_items = [
            {
                "chunk_id": chunk.chunk_id,
                "paper_id": chunk.paper_id,
                "title": item["title"],
                "content": chunk.content,
                "page_start": chunk.page_start,
                "page_end": chunk.page_end,
                "section": chunk.section,
            }
            for chunk in (
                await paper_repository.list_chunks(session, args.paper_id)
            )[:20]
        ]
    return {
        "paper": item,
        "chunks": chunk_items,
        "evidence": [_paper_evidence(item)]
        + [_chunk_evidence(chunk) for chunk in chunk_items],
    }


async def _list_papers(args: EmptyArgs, context: ToolContext) -> dict[str, Any]:
    async with session_scope() as session:
        papers = [
            paper_to_dict(paper)
            for paper in await paper_repository.list(session)
        ]
    return {"papers": papers}


async def _graph_query(
    args: GraphQueryArgs,
    context: ToolContext,
) -> dict[str, Any]:
    async with session_scope() as session:
        graph = await paper_repository.graph_subgraph(
            session,
            args.paper_id,
            depth=args.depth,
        )
    evidence = []
    if graph.get("paper"):
        evidence.append(_paper_evidence(graph["paper"]))
    return {"graph": graph, "evidence": evidence}


async def _relation_create(
    args: RelationCreateArgs,
    context: ToolContext,
) -> dict[str, Any]:
    async with session_scope() as session:
        relation = await paper_repository.create_relation(
            session,
            relation_type=args.relation_type,
            source_type=args.source_type,
            source_id=args.source_id,
            target_type=args.target_type,
            target_id=args.target_id,
            metadata={"reason": args.reason, "created_by": context.user_id},
        )
    return {
        "relation": {
            "id": relation.id,
            "type": relation.relation_type,
            "source_type": relation.source_type,
            "source_id": relation.source_id,
            "target_type": relation.target_type,
            "target_id": relation.target_id,
        },
        "evidence": [],
    }


async def _request_additional_info(
    args: InformationRequestArgs,
    context: ToolContext,
) -> dict[str, Any]:
    """Pause the graph until the caller supplies missing research context."""
    information = interrupt(
        {
            "type": "information_request",
            "question": args.question,
            "reason": args.reason,
            "run_id": context.run_id,
        }
    )
    return {"information": information}


def register_internal_tools(registry: ToolRegistry) -> ToolRegistry:
    """Register v2 native tools on a registry."""
    registry.register(
        ToolSpec(
            name="paper_search",
            description=(
                "Search indexed papers using Qdrant dense + BM25 hybrid retrieval."
            ),
            args_schema=SearchArgs,
            handler=_paper_search,
            read_only=True,
            idempotent=True,
            timeout_seconds=30,
            visibility="always",
        )
    )
    registry.register(
        ToolSpec(
            name="search_chunks",
            description=(
                "Search chunk-level evidence using dense + BM25 retrieval. "
                "Returns chunk_id and citable source excerpts."
            ),
            args_schema=ChunkSearchArgs,
            handler=_search_chunks,
            read_only=True,
            idempotent=True,
            timeout_seconds=30,
            visibility="always",
        )
    )
    registry.register(
        ToolSpec(
            name="external_paper_search",
            description=(
                "Search arXiv, OpenAlex, and Semantic Scholar for external papers."
            ),
            args_schema=ExternalSearchArgs,
            handler=_external_search,
            read_only=True,
            idempotent=True,
            timeout_seconds=45,
            visibility="intent",
            intents=("search",),
        )
    )
    registry.register(
        ToolSpec(
            name="read_chunk",
            description="Read one exact paper chunk by chunk_id.",
            args_schema=ChunkIdArgs,
            handler=_read_chunk,
            read_only=True,
            idempotent=True,
            visibility="intent",
            intents=("read", "search", "analyse"),
        )
    )
    registry.register(
        ToolSpec(
            name="get_chunk_context",
            description=(
                "Read a chunk and its neighboring chunks to preserve local context."
            ),
            args_schema=ChunkContextArgs,
            handler=_get_chunk_context,
            read_only=True,
            idempotent=True,
            visibility="intent",
            intents=("read", "search", "analyse"),
        )
    )
    registry.register(
        ToolSpec(
            name="paper_read",
            description="Read one indexed paper and return a citable evidence item.",
            args_schema=PaperIdArgs,
            handler=_paper_read,
            read_only=True,
            idempotent=True,
            visibility="intent",
            intents=("read", "analyse", "search"),
        )
    )
    registry.register(
        ToolSpec(
            name="list_papers",
            description="List indexed papers.",
            args_schema=EmptyArgs,
            handler=_list_papers,
            read_only=True,
            idempotent=True,
            visibility="always",
        )
    )
    registry.register(
        ToolSpec(
            name="postgres_graph_query",
            description=(
                "Query the Postgres paper graph for direct and multi-hop context."
            ),
            args_schema=GraphQueryArgs,
            handler=_graph_query,
            read_only=True,
            idempotent=True,
            visibility="always",
        )
    )
    registry.register(
        ToolSpec(
            name="paper_relation_create",
            description=(
                "Create a governed paper graph relation. This write requires approval."
            ),
            args_schema=RelationCreateArgs,
            handler=_relation_create,
            read_only=False,
            requires_approval=True,
            idempotent=True,
            visibility="mode",
            modes=("complex",),
        )
    )
    registry.register(
        ToolSpec(
            name="request_additional_info",
            description=(
                "Pause the run and ask the user for missing information before "
                "continuing. Use only when the task cannot proceed safely."
            ),
            args_schema=InformationRequestArgs,
            handler=_request_additional_info,
            read_only=True,
            idempotent=False,
            visibility="always",
        )
    )
    return registry


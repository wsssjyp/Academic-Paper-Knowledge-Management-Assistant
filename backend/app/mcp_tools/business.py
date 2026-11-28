from hashlib import sha256
from typing import Any
from sqlalchemy import select
from app.mcp_tools.arguments import (
    ExternalSearchArgs, ChunkSearchArgs, ChunkIdArgs, ChunkContextArgs,
    SearchArgs, PaperIdArgs, EmptyArgs, GraphQueryArgs,
)
from app.agent.tools.capabilities import ToolContext
from app.config import settings
from app.db import session_scope
from app.models.orm import Paper, PaperChunk
from app.repositories.paper import paper_repository, paper_to_dict, chunk_to_dict
from app.services.paper_search import external_search_service
from app.services.vector_store import vector_store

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
        "snippet": chunk.get("evidence_text") or chunk.get("content", ""),
        "metadata": {
            **(chunk.get("metadata") or {}),
            "page_start": chunk.get("page_start"),
            "page_end": chunk.get("page_end"),
            "section": chunk.get("section", ""),
            "rank": chunk.get("rank"),
            "score": chunk.get("score"),
            **({"rerank": chunk["rerank"], "rerank_score": chunk.get("rerank_score"),
                "rrf_score": chunk.get("rrf_score")} if "rerank" in chunk else {}),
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
    if response.errors and not response.sources_used:
        from app.mcp_tools.contracts import ToolFailure
        raise ToolFailure("service_unavailable", "All external paper sources are unavailable")
    return {
        "papers": papers,
        "sources_used": response.sources_used,
        "errors": response.errors,
        "error_details": response.error_details,
        "partial": bool(response.errors and response.sources_used),
        "source_attempts": response.source_attempts,
        "evidence": [_external_evidence(paper) for paper in papers],
    }


async def _search_chunks(
    args: ChunkSearchArgs,
    context: ToolContext,
) -> dict[str, Any]:
    from app.services.graph_retrieval import SEARCHABLE_STATUSES, wants_relations
    from app.services.crosspaper_evidence import candidate_window
    from app.mcp_tools.contracts import ToolFailure

    if args.bridge and (not args.candidate_pool or args.paper_id):
        raise ToolFailure("invalid_arguments", "A bridge query requires an unscoped candidate search")
    if args.candidate_pool and not settings.crosspaper_evidence_enabled:
        raise ToolFailure("forbidden", "Cross-paper candidate retrieval is disabled")
    trace = {} if args.candidate_pool else None

    async with session_scope() as session:
        results = await vector_store.hybrid_search(
            session,
            args.query,
            args.k,
            paper_id=args.paper_id,
            **({"trace": trace} if trace is not None else {}),
        )
        baseline = results
        coverage = {}
        relation_query = args.bridge or wants_relations(args.query)
        if settings.effective_graph_rag_mode == "on" and args.paper_id is None and relation_query:
            from app.services.graph_retrieval import expand_chunks

            generation = context.research_graph_generation or settings.graph_read_generation
            results, coverage = await expand_chunks(session, results, args.k, generation=generation,
                query=args.query, **({"trace": trace, "relation_query": relation_query} if trace is not None else {}))
            coverage["generation"] = generation
        elif (settings.effective_graph_rag_mode == "shadow" and args.paper_id is None and relation_query
              and context.submit_graph_shadow is not None):
            context.submit_graph_shadow(
                context.run_id, context.research_graph_generation or settings.graph_read_generation,
                args.k, results, query=args.query,
            )
        if trace is not None:
            trace.setdefault("ranked", [row["chunk_id"] for row in baseline])
            # Preserve reranked baseline candidates even when fusion displaces them.
            trace.setdefault("fused", [row["chunk_id"] for row in results])
            trace["graph_status"] = coverage.get("status", "not_requested")
            trace["added"] = [row["chunk_id"] for row in results if row["chunk_id"] not in trace["ranked"]]
            candidate_rows = {(row["paper_id"], row["chunk_id"]): row for row in [*results, *baseline]}
            current = (await session.execute(select(PaperChunk, Paper.title).join(
                Paper, Paper.paper_id == PaperChunk.paper_id,
            ).where(PaperChunk.chunk_id.in_({key[1] for key in candidate_rows}),
                Paper.status.in_(SEARCHABLE_STATUSES)))).all()
            by_key = {(chunk.paper_id, chunk.chunk_id): {**chunk_to_dict(chunk), "title": title}
                      for chunk, title in current}
            results = [by_key[key] for key in candidate_rows if key in by_key]
            evidence = [_chunk_evidence(row) for row in results]
            # Candidate evidence is private to the bounded researcher workflow.
            for row in evidence:
                source = row["snippet"]
                offset, row["snippet"] = candidate_window(source, args.query)
                row["metadata"] = {key: row["metadata"].get(key) for key in ("page_start", "page_end", "section")}
                row["metadata"].update(source_start=offset, source_sha256=sha256(source.encode()).hexdigest())
            return {"chunks": [], "evidence": evidence, "retrieval_trace": trace}
    return {
        "chunks": results,
        "evidence": [_chunk_evidence(result) for result in results],
        **({"graph_retrieval": coverage} if coverage else {}),
    }


async def _read_chunk(args: ChunkIdArgs, context: ToolContext) -> dict[str, Any]:
    async with session_scope() as session:
        chunk = await paper_repository.get_chunk(session, args.chunk_id)
        if chunk is None:
            raise ValueError(f"chunk not found: {args.chunk_id}")
        item = chunk_to_dict(chunk)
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
    items = [chunk_to_dict(chunk) for chunk in chunks]
    return {
        "chunks": items,
        "evidence": [_chunk_evidence(item) for item in items],
    }


async def _paper_search(
    args: SearchArgs,
    context: ToolContext,
) -> dict[str, Any]:
    async with session_scope() as session:
        results = await vector_store.hybrid_search(session, args.query, args.k)
        if args.metadata_only:
            ids = list(dict.fromkeys(row["paper_id"] for row in results))
            current = dict((await session.execute(select(Paper.paper_id, Paper.title).where(
                Paper.paper_id.in_(ids), Paper.status.in_(("ready", "indexed"))))).all())
            return {"results": [{"paper_id": key, "title": current[key]} for key in ids if key in current]}
        papers = []
        evidence = []
        for result in results:
            paper = await paper_repository.get(session, result["paper_id"])
            item = paper_to_dict(paper) if paper else result
            papers.append({**item, "matched_chunk": result})
            evidence.append(_chunk_evidence(result))
    return {"results": papers, "evidence": evidence}


async def _paper_read(args: PaperIdArgs, context: ToolContext) -> dict[str, Any]:
    async with session_scope() as session:
        paper = await paper_repository.get(session, args.paper_id)
        if paper is None:
            raise ValueError(f"paper not found: {args.paper_id}")
        item = paper_to_dict(paper)
        chunk_items = [
            {**chunk_to_dict(chunk), "title": item["title"]}
            for chunk in (await paper_repository.list_chunks(session, args.paper_id))[:20]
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
        cited_chunks = []
        if settings.effective_graph_rag_mode == "on" and graph.get("paper"):
            from app.services.graph_lineage import read_lineage

            generation = context.research_graph_generation or settings.graph_read_generation
            graph["method_lineage"], lineage_chunks = await read_lineage(
                session, args.paper_id, depth=args.depth, generation=generation,
            )
            graph["method_lineage"]["generation"] = generation
            cited_chunks.extend(lineage_chunks)
            if args.compare_experiments:
                from app.services.graph_experiments import read_comparison

                graph["experiment_comparison"], experiment_chunks = await read_comparison(
                    session, args.paper_id, generation=generation,
                )
                graph["experiment_comparison"]["generation"] = generation
                cited_chunks.extend(experiment_chunks)
    evidence = [_chunk_evidence(chunk) for chunk in {
        chunk["chunk_id"]: chunk for chunk in cited_chunks
    }.values()]
    if graph.get("paper"):
        evidence.append(_paper_evidence(graph["paper"]))
    return {"graph": graph, "evidence": evidence}



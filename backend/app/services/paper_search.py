"""External paper retrieval connectors and aggregation."""

from __future__ import annotations

import asyncio
import logging
import re
import xml.etree.ElementTree as ET
from typing import Any

import httpx
from pydantic import BaseModel, Field

from app.config import settings
from app.reliability.errors import classify
from app.reliability.retry import call_scope, remaining, record_attempt, wait_retry
from app.reliability.guards import service_protection

logger = logging.getLogger(__name__)

ARXIV_API = "https://export.arxiv.org/api/query"
OPENALEX_API = "https://api.openalex.org/works"
SEMANTIC_SCHOLAR_API = "https://api.semanticscholar.org/graph/v1/paper/search"
ATOM_NS = {"atom": "http://www.w3.org/2005/Atom"}


class ExternalPaper(BaseModel):
    source: str
    source_id: str
    title: str
    authors: list[str] = Field(default_factory=list)
    abstract: str = ""
    year: int | None = None
    doi: str | None = None
    url: str | None = None
    pdf_url: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ExternalSearchResponse(BaseModel):
    query: str
    sources_used: list[str] = Field(default_factory=list)
    source_results: dict[str, int] = Field(default_factory=dict)
    error_details: dict[str, dict] = Field(default_factory=dict)
    source_attempts: dict[str, int] = Field(default_factory=dict)
    errors: dict[str, str] = Field(default_factory=dict)
    papers: list[ExternalPaper] = Field(default_factory=list)


def _dedupe_key(paper: ExternalPaper) -> str:
    if paper.doi:
        return f"doi:{paper.doi.lower()}"
    if paper.source == "arxiv" and paper.source_id:
        return f"arxiv:{paper.source_id.lower()}"
    normalized = re.sub(r"\W+", " ", paper.title.lower()).strip()
    return f"title:{normalized}"


def deduplicate_papers(papers: list[ExternalPaper]) -> list[ExternalPaper]:
    """Deduplicate external results while preserving connector order."""
    seen: set[str] = set()
    output: list[ExternalPaper] = []
    for paper in papers:
        key = _dedupe_key(paper)
        if key in seen:
            continue
        seen.add(key)
        output.append(paper)
    return output


def parse_arxiv_atom(xml_text: str, *, limit: int) -> list[ExternalPaper]:
    root = ET.fromstring(xml_text)
    papers: list[ExternalPaper] = []
    for entry in root.findall("atom:entry", ATOM_NS):
        source_id = _text(entry.find("atom:id", ATOM_NS)).rsplit("/", 1)[-1]
        title = _clean(_text(entry.find("atom:title", ATOM_NS)))
        abstract = _clean(_text(entry.find("atom:summary", ATOM_NS)))
        published = _text(entry.find("atom:published", ATOM_NS))
        authors = [
            _clean(_text(author.find("atom:name", ATOM_NS)))
            for author in entry.findall("atom:author", ATOM_NS)
        ]
        pdf_url = None
        for link in entry.findall("atom:link", ATOM_NS):
            if link.attrib.get("title") == "pdf":
                pdf_url = link.attrib.get("href")
        if not title or not source_id:
            continue
        papers.append(
            ExternalPaper(
                source="arxiv",
                source_id=source_id,
                title=title,
                authors=[author for author in authors if author],
                abstract=abstract,
                year=_year(published),
                url=f"https://arxiv.org/abs/{source_id}",
                pdf_url=pdf_url,
            )
        )
        if len(papers) >= limit:
            break
    return papers


def parse_openalex(payload: dict[str, Any], *, limit: int) -> list[ExternalPaper]:
    papers: list[ExternalPaper] = []
    for item in payload.get("results", [])[:limit]:
        if not isinstance(item, dict):
            continue
        source_id = str(item.get("id") or "")
        title = _clean(str(item.get("title") or item.get("display_name") or ""))
        abstract = _clean(str(item.get("abstract") or ""))
        authors = [
            _clean(str(author.get("author", {}).get("display_name") or ""))
            for author in item.get("authorships", [])
            if isinstance(author, dict)
        ]
        doi = str(item.get("doi") or "").removeprefix("https://doi.org/")
        if not title or not source_id:
            continue
        papers.append(
            ExternalPaper(
                source="openalex",
                source_id=source_id,
                title=title,
                authors=[author for author in authors if author],
                abstract=abstract,
                year=item.get("publication_year"),
                doi=doi or None,
                url=item.get("id"),
                metadata={"cited_by_count": item.get("cited_by_count", 0)},
            )
        )
    return papers


def parse_semantic_scholar(
    payload: dict[str, Any],
    *,
    limit: int,
) -> list[ExternalPaper]:
    papers: list[ExternalPaper] = []
    for item in payload.get("data", [])[:limit]:
        if not isinstance(item, dict):
            continue
        source_id = str(item.get("paperId") or "")
        title = _clean(str(item.get("title") or ""))
        abstract = _clean(str(item.get("abstract") or ""))
        authors = [
            _clean(str(author.get("name") or ""))
            for author in item.get("authors", [])
            if isinstance(author, dict)
        ]
        if not title or not source_id:
            continue
        papers.append(
            ExternalPaper(
                source="semantic_scholar",
                source_id=source_id,
                title=title,
                authors=[author for author in authors if author],
                abstract=abstract,
                year=item.get("year"),
                doi=item.get("externalIds", {}).get("DOI"),
                url=item.get("url"),
                metadata={
                    "citation_count": item.get("citationCount", 0),
                    "venue": item.get("venue") or "",
                },
            )
        )
    return papers


class ExternalPaperSearchService:
    """Query external sources concurrently and return a unified result."""

    SOURCES = ("arxiv", "openalex", "semantic_scholar")

    def __init__(self) -> None:
        self._semaphore = asyncio.Semaphore(
            max(1, settings.external_search_concurrency)
        )

    async def search(
        self,
        query: str,
        *,
        sources: list[str] | None = None,
        limit: int = 10,
    ) -> ExternalSearchResponse:
        selected = sources or list(self.SOURCES)
        invalid = [source for source in selected if source not in self.SOURCES]
        if invalid:
            raise ValueError(f"unsupported paper sources: {', '.join(invalid)}")
        response = ExternalSearchResponse(query=query)
        async with httpx.AsyncClient(
            timeout=settings.external_search_timeout_seconds,
            follow_redirects=True,
            headers={"User-Agent": "paper-assistant/1.0"},
        ) as client:
            async def _safe_search(source: str) -> list[ExternalPaper] | Exception:
                with call_scope(settings.external_search_timeout_seconds * 2, new_call=True):
                    for attempt in range(2):
                        try:
                            async with service_protection.protect(f"external:{source}"):
                                async with asyncio.timeout(remaining()):
                                    await record_attempt()
                                    response.source_attempts[source] = response.source_attempts.get(source, 0) + 1
                                    return await self._search_one(client, source, query, limit)
                        except Exception as exc:
                            if attempt == 0 and classify(exc).retryable:
                                try:
                                    await wait_retry(exc, attempt)
                                    continue
                                except Exception as waiting_error:
                                    return waiting_error
                            logger.warning("external paper source failed: %s code=%s", source, classify(exc).code)
                            return exc

            outcomes = await asyncio.gather(
                *[_safe_search(source) for source in selected]
            )
        merged: list[ExternalPaper] = []
        for source, outcome in zip(selected, outcomes, strict=True):
            if isinstance(outcome, Exception):
                detail = classify(outcome)
                response.errors[source] = detail.message
                response.error_details[source] = detail.model_dump(mode="json")
                response.source_results[source] = 0
                continue
            response.sources_used.append(source)
            response.source_results[source] = len(outcome)
            merged.extend(outcome)
        response.papers = deduplicate_papers(merged)[:limit]
        return response

    async def _search_one(
        self,
        client: httpx.AsyncClient,
        source: str,
        query: str,
        limit: int,
    ) -> list[ExternalPaper]:
        async with self._semaphore:
            if source == "arxiv":
                response = await client.get(
                    ARXIV_API,
                    params={
                        "search_query": f"all:{query}",
                        "start": 0,
                        "max_results": limit,
                        "sortBy": "relevance",
                    },
                )
                response.raise_for_status()
                return parse_arxiv_atom(response.text, limit=limit)
            if source == "openalex":
                params: dict[str, Any] = {
                    "search": query,
                    "per-page": limit,
                }
                if settings.openalex_api_key:
                    params["api_key"] = settings.openalex_api_key
                response = await client.get(OPENALEX_API, params=params)
                response.raise_for_status()
                return parse_openalex(response.json(), limit=limit)
            headers = {}
            if settings.semantic_scholar_api_key:
                headers["x-api-key"] = settings.semantic_scholar_api_key
            response = await client.get(
                SEMANTIC_SCHOLAR_API,
                params={
                    "query": query,
                    "limit": limit,
                    "fields": (
                        "paperId,title,abstract,authors,year,url,"
                        "citationCount,venue,externalIds"
                    ),
                },
                headers=headers,
            )
            response.raise_for_status()
            return parse_semantic_scholar(response.json(), limit=limit)


def _text(node: ET.Element | None) -> str:
    return node.text if node is not None and node.text else ""


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def _year(value: str) -> int | None:
    match = re.search(r"\b(19|20)\d{2}\b", value or "")
    return int(match.group(0)) if match else None


external_search_service = ExternalPaperSearchService()

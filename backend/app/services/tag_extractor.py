"""LLM-based tag extraction service."""

import json
import logging
from collections import defaultdict

from openai import OpenAI

from app.config import settings
from app.models.paper import ParsedPaper, TagSet
from app.prompts.tag_extraction import TAG_EXTRACTION_SYSTEM, TAG_EXTRACTION_USER_TEMPLATE

logger = logging.getLogger(__name__)

# Chunking constants
CHUNK_MAX_CHARS = 8000
CHUNK_OVERLAP = 500


def _build_openai_client() -> OpenAI:
    """Create an OpenAI client from application settings."""
    return OpenAI(
        api_key=settings.resolved_chat_api_key,
        base_url=settings.chat_base_url,
    )


def _call_openai(client: OpenAI, text: str) -> dict | None:
    """Send a chunk to the configured chat model and return parsed JSON."""
    prompt = TAG_EXTRACTION_USER_TEMPLATE.format(text=text)
    try:
        response = client.chat.completions.create(
            model=settings.chat_model,
            messages=[
                {"role": "system", "content": TAG_EXTRACTION_SYSTEM},
                {"role": "user", "content": prompt},
            ],
            response_format={"type": "json_object"},
            temperature=0.1,
        )
    except Exception as exc:
        logger.error("OpenAI API call failed: %s", exc)
        return None

    content = response.choices[0].message.content
    if content is None:
        logger.warning("Empty response from OpenAI for chunk")
        return None

    try:
        return json.loads(content)
    except json.JSONDecodeError as exc:
        logger.error("Failed to parse OpenAI JSON response: %s", exc)
        return None


def _merge_chunk_results(chunk_results: list[dict]) -> TagSet:
    """Merge per-chunk TagSets, deduplicating by canonical name."""
    merge: dict[str, list] = defaultdict(list)

    # Special handling for results: (metric, dataset) dedup key
    seen_results: set[tuple[str, str]] = set()

    for chunk_json in chunk_results:
        for field in ("directions", "proposed_methods", "compared_methods", "datasets", "innovations"):
            for item in chunk_json.get(field, []):
                if isinstance(item, str) and item.strip():
                    merge[field].append(item.strip())

        for result in chunk_json.get("results", []):
            if not isinstance(result, dict):
                continue
            key = (result.get("metric_name", ""), result.get("dataset", ""))
            if key not in seen_results and key[0] and key[1]:
                seen_results.add(key)
                merge["results"].append(result)

        for imp in chunk_json.get("method_improvements", []):
            if isinstance(imp, dict):
                merge["method_improvements"].append(imp)

    # Deduplicate simple string lists while preserving order
    for field in ("directions", "proposed_methods", "compared_methods", "datasets"):
        seen: set[str] = set()
        unique: list[str] = []
        for name in merge[field]:
            canonical = name.lower().strip()
            if canonical not in seen:
                seen.add(canonical)
                unique.append(name)
        merge[field] = unique

    # Deduplicate innovations with canonical names
    seen_innov: set[str] = set()
    unique_innov: list[str] = []
    for text in merge["innovations"]:
        canonical = text.lower().strip()[:80]
        if canonical not in seen_innov:
            seen_innov.add(canonical)
            unique_innov.append(text)
    merge["innovations"] = unique_innov

    return TagSet(
        directions=merge["directions"],
        proposed_methods=merge["proposed_methods"],
        compared_methods=merge["compared_methods"],
        datasets=merge["datasets"],
        innovations=merge["innovations"],
        results=merge["results"],
        method_improvements=merge["method_improvements"],
    )


def extract_tags(paper: ParsedPaper) -> TagSet:
    """Extract structured tags from a parsed paper using LLM.

    Splits paper.full_text into chunks, calls OpenAI for each,
    then merges and deduplicates results.
    """
    if not paper.chunks:
        logger.warning("No chunks available for paper %s, re-chunking", paper.paper_id)
        from app.services.parser import chunk_text
        paper.chunks = chunk_text(paper.full_text, max_chars=CHUNK_MAX_CHARS, overlap=CHUNK_OVERLAP)

    if not paper.chunks:
        logger.error("Paper %s has no text content", paper.paper_id)
        return TagSet()

    client = _build_openai_client()
    chunk_results: list[dict] = []

    for i, chunk in enumerate(paper.chunks):
        logger.info("Processing chunk %d/%d for paper %s", i + 1, len(paper.chunks), paper.paper_id)
        result = _call_openai(client, chunk)
        if result:
            chunk_results.append(result)
        else:
            logger.warning("Chunk %d returned no valid result", i + 1)

    if not chunk_results:
        logger.error("All chunks failed for paper %s", paper.paper_id)
        return TagSet()

    return _merge_chunk_results(chunk_results)

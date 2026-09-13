"""Two-stage LLM tag extraction with deterministic graph constraints."""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict

from openai import OpenAI

from app.config import settings
from app.models.paper import ParsedPaper, TagSet, format_result_summary
from app.prompts.tag_extraction import (
    METHOD_CANDIDATE_SYSTEM,
    METHOD_CANDIDATE_USER_TEMPLATE,
    TAG_MERGE_SYSTEM,
    TAG_MERGE_USER_TEMPLATE,
)
from app.services.entity_canonicalization import (
    canonicalize_method,
    deduplicate_names,
    deduplicate_strings,
)

logger = logging.getLogger(__name__)

CHUNK_MAX_CHARS = 8000
CHUNK_OVERLAP = 500

MAX_DIRECTIONS = 5
MAX_PROPOSED_METHODS = 3
MAX_COMPARED_METHODS = 1
MAX_METHOD_NODES = 4
MAX_METHOD_IMPROVEMENTS = 2
MAX_RAW_KEYWORDS = 50
MIN_CANDIDATE_CONFIDENCE = 0.35

_KEYWORD_HEADING_RE = re.compile(
    r"^\s*(?:keywords?|index\s+terms?)\s*[:.\-\u2013\u2014]?\s*(.*)$",
    re.IGNORECASE,
)
_SECTION_HEADING_RE = re.compile(
    r"^\s*(?:(?:\d+(?:\.\d+)*)[.)]?\s+)?"
    r"(?:abstract|introduction|background|related\s+work|method|methods|"
    r"experiments?|evaluation|results?|conclusion|references?)\b",
    re.IGNORECASE,
)


def _build_openai_client() -> OpenAI:
    """Create an OpenAI client from application settings."""
    return OpenAI(
        api_key=settings.resolved_chat_api_key,
        base_url=settings.chat_base_url,
    )


def _call_openai_prompt(
    client: OpenAI,
    system_prompt: str,
    user_prompt: str,
) -> dict | None:
    """Call the configured chat model and parse a JSON object response."""
    try:
        response = client.chat.completions.create(
            model=settings.chat_model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            response_format={"type": "json_object"},
            temperature=0.1,
        )
    except Exception as exc:
        logger.error("OpenAI API call failed: %s", exc)
        return None

    content = response.choices[0].message.content
    if content is None:
        logger.warning("Empty response from OpenAI")
        return None

    try:
        payload = json.loads(content)
    except (json.JSONDecodeError, TypeError) as exc:
        logger.error("Failed to parse OpenAI JSON response: %s", exc)
        return None
    if not isinstance(payload, dict):
        logger.error("OpenAI returned a non-object JSON payload")
        return None
    return payload


def _call_openai(
    client: OpenAI,
    text: str,
    system_prompt: str = METHOD_CANDIDATE_SYSTEM,
    user_template: str = METHOD_CANDIDATE_USER_TEMPLATE,
) -> dict | None:
    """Send one chunk to the method-candidate extraction prompt."""
    prompt = user_template.format(text=text)
    return _call_openai_prompt(client, system_prompt, prompt)


def _extract_raw_keywords(full_text: str) -> list[str]:
    """Read author keywords or index terms from the full paper text."""
    if not full_text:
        return []

    lines = full_text.splitlines()
    collected: list[str] = []
    for index, line in enumerate(lines):
        match = _KEYWORD_HEADING_RE.match(line)
        if not match:
            continue

        block = [match.group(1).strip()]
        for following in lines[index + 1 :]:
            stripped = following.strip()
            if not stripped:
                break
            if _SECTION_HEADING_RE.match(stripped) or len(stripped) > 300:
                break
            block.append(stripped)

        for value in block:
            collected.extend(
                part.strip(" \t.;")
                for part in re.split(r"[,;|]", value)
                if part.strip(" \t.;")
            )
        break

    return deduplicate_strings(collected, MAX_RAW_KEYWORDS)


def _normalize_string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [
        item.strip()
        for item in value
        if isinstance(item, str) and item.strip()
    ]


def _normalize_candidate(value: object) -> dict | None:
    if not isinstance(value, dict):
        return None

    raw_name = value.get("name")
    raw_role = value.get("role")
    if not isinstance(raw_name, str) or not isinstance(raw_role, str):
        return None

    name = raw_name.strip()
    role = raw_role.strip().lower()
    if not name or role not in {"proposed", "baseline", "related"}:
        return None
    name = canonicalize_method(name)
    if not name:
        return None

    try:
        confidence = float(value.get("confidence", 0.5))
    except (TypeError, ValueError):
        confidence = 0.5
    confidence = max(0.0, min(1.0, confidence))

    return {
        "name": name,
        "role": role,
        "evidence": (
            value.get("evidence", "").strip()
            if isinstance(value.get("evidence"), str)
            else ""
        ),
        "confidence": confidence,
    }


def _normalize_candidates(payload: dict | None) -> list[dict]:
    if not isinstance(payload, dict):
        return []
    raw_candidates = payload.get("candidates", [])
    if not isinstance(raw_candidates, list):
        return []
    return [
        candidate
        for candidate in (
            _normalize_candidate(value) for value in raw_candidates
        )
        if candidate is not None
    ]


def _candidate_methods(
    candidates: list[dict],
    role: str,
    limit: int,
) -> list[str]:
    ranked = sorted(
        (
            candidate
            for candidate in candidates
            if candidate.get("role") == role
            and float(candidate.get("confidence", 0.0))
            >= MIN_CANDIDATE_CONFIDENCE
        ),
        key=lambda candidate: (
            -float(candidate.get("confidence", 0.0)),
            candidate.get("name", "").casefold(),
        ),
    )
    return deduplicate_names(
        [candidate["name"] for candidate in ranked],
        "method",
        limit,
    )


def _normalize_improvements(value: object) -> list[dict]:
    if not isinstance(value, list):
        return []

    output: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for item in value:
        if not isinstance(item, dict):
            continue
        raw_improved = item.get("improved_method")
        raw_baseline = item.get("baseline_method")
        if not isinstance(raw_improved, str) or not isinstance(
            raw_baseline, str
        ):
            continue
        improved = canonicalize_method(raw_improved)
        baseline = canonicalize_method(raw_baseline)
        description = (
            item.get("description", "").strip()
            if isinstance(item.get("description"), str)
            else ""
        )
        if not improved or not baseline:
            continue
        key = (improved.casefold(), baseline.casefold(), description.casefold())
        if key in seen:
            continue
        seen.add(key)
        output.append(
            {
                "improved_method": improved,
                "baseline_method": baseline,
                "description": description,
            }
        )
        if len(output) >= MAX_METHOD_IMPROVEMENTS:
            break
    return output


def _normalize_result_summaries(payload: dict) -> list[str]:
    summaries = deduplicate_strings(
        _normalize_string_list(payload.get("result_summaries", []))
    )
    if summaries:
        return summaries

    legacy_results = payload.get("results", [])
    if not isinstance(legacy_results, list):
        return []
    return deduplicate_strings(
        [
            format_result_summary(result)
            for result in legacy_results
            if isinstance(result, dict) and format_result_summary(result)
        ]
    )


def _legacy_results(payload: dict) -> list[dict]:
    value = payload.get("results", [])
    if not isinstance(value, list):
        return []
    output: list[dict] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        metric_name = item.get("metric_name")
        metric = (
            metric_name
            if isinstance(metric_name, str) and metric_name.strip()
            else item.get("metric")
        )
        result_value = item.get("value")
        if not isinstance(metric, str) or not metric.strip():
            continue
        if not isinstance(result_value, str) or not result_value.strip():
            continue
        output.append(item)
    return output


def _build_tagset_from_merge(
    payload: dict,
    raw_keywords: list[str],
    candidates: list[dict],
) -> TagSet:
    """Apply Phase C hard constraints to a full-paper merge result."""
    merged_keywords = deduplicate_strings(
        raw_keywords + _normalize_string_list(payload.get("raw_keywords", [])),
        MAX_RAW_KEYWORDS,
    )

    direction_values = _normalize_string_list(payload.get("directions", []))
    if not direction_values:
        direction_values = merged_keywords
    directions = deduplicate_names(
        direction_values,
        "direction",
        MAX_DIRECTIONS,
    )

    proposed_methods = deduplicate_names(
        _normalize_string_list(payload.get("proposed_methods", [])),
        "method",
        MAX_PROPOSED_METHODS,
    )
    if not proposed_methods:
        proposed_methods = _candidate_methods(
            candidates,
            "proposed",
            MAX_PROPOSED_METHODS,
        )

    compared_methods = deduplicate_names(
        _normalize_string_list(payload.get("compared_methods", [])),
        "method",
        MAX_COMPARED_METHODS,
    )
    if not compared_methods:
        compared_methods = _candidate_methods(
            candidates,
            "baseline",
            MAX_COMPARED_METHODS,
        )

    proposed_keys = {method.casefold() for method in proposed_methods}
    compared_methods = [
        method
        for method in compared_methods
        if method.casefold() not in proposed_keys
    ][:MAX_COMPARED_METHODS]

    final_methods = deduplicate_names(
        proposed_methods + compared_methods,
        "method",
        MAX_METHOD_NODES,
    )
    final_method_keys = {method.casefold() for method in final_methods}
    proposed_methods = [
        method
        for method in proposed_methods
        if method.casefold() in final_method_keys
    ][:MAX_PROPOSED_METHODS]
    compared_methods = [
        method
        for method in compared_methods
        if method.casefold() in final_method_keys
    ][:MAX_COMPARED_METHODS]

    return TagSet(
        directions=directions,
        proposed_methods=proposed_methods,
        compared_methods=compared_methods,
        datasets=deduplicate_strings(
            _normalize_string_list(payload.get("datasets", []))
        ),
        innovations=deduplicate_strings(
            _normalize_string_list(payload.get("innovations", []))
        ),
        result_summaries=_normalize_result_summaries(payload),
        raw_keywords=merged_keywords,
        results=_legacy_results(payload),
        method_improvements=_normalize_improvements(
            payload.get("method_improvements", [])
        ),
    )


def _merge_chunk_results(chunk_results: list[dict]) -> TagSet:
    """Merge legacy per-chunk tag payloads into a constrained TagSet."""
    merged: dict[str, list] = defaultdict(list)
    for chunk_json in chunk_results:
        if not isinstance(chunk_json, dict):
            continue
        for field in (
            "directions",
            "proposed_methods",
            "compared_methods",
            "datasets",
            "innovations",
            "result_summaries",
            "raw_keywords",
        ):
            merged[field].extend(_normalize_string_list(chunk_json.get(field, [])))
        merged["results"].extend(_legacy_results(chunk_json))
        improvements = chunk_json.get("method_improvements", [])
        if isinstance(improvements, list):
            merged["method_improvements"].extend(improvements)
        merged["candidates"].extend(_normalize_candidates(chunk_json))

    return _build_tagset_from_merge(
        dict(merged),
        raw_keywords=merged["raw_keywords"],
        candidates=merged["candidates"],
    )


def extract_tags(paper: ParsedPaper) -> TagSet:
    """Extract compact graph tags using chunk candidates and full-text merge."""
    raw_keywords = _extract_raw_keywords(paper.full_text)

    if not paper.chunks and paper.full_text:
        from app.services.parser import chunk_text

        paper.chunks = chunk_text(
            paper.full_text,
            max_chars=CHUNK_MAX_CHARS,
            overlap=CHUNK_OVERLAP,
        )

    if not paper.chunks and not any(
        (paper.title, paper.abstract, raw_keywords)
    ):
        logger.error("Paper %s has no text content", paper.paper_id)
        return TagSet(raw_keywords=raw_keywords)

    try:
        client = _build_openai_client()
    except Exception as exc:
        logger.error("Failed to initialize OpenAI client: %s", exc)
        return _build_tagset_from_merge({}, raw_keywords, [])

    candidates: list[dict] = []
    for index, chunk in enumerate(paper.chunks):
        logger.info(
            "Extracting method candidates from chunk %d/%d for paper %s",
            index + 1,
            len(paper.chunks),
            paper.paper_id,
        )
        payload = _call_openai(client, chunk)
        if payload is None:
            logger.warning("Chunk %d returned no valid candidate JSON", index + 1)
            continue
        candidates.extend(_normalize_candidates(payload))

    merge_prompt = TAG_MERGE_USER_TEMPLATE.format(
        title=paper.title,
        abstract=paper.abstract,
        raw_keywords=json.dumps(raw_keywords, ensure_ascii=False),
        candidates=json.dumps(candidates, ensure_ascii=False, sort_keys=True),
    )
    merged = _call_openai_prompt(client, TAG_MERGE_SYSTEM, merge_prompt)
    if merged is None:
        logger.warning(
            "Full-text tag merge failed for paper %s; using safe fallback",
            paper.paper_id,
        )
        return _build_tagset_from_merge({}, raw_keywords, candidates)

    return _build_tagset_from_merge(merged, raw_keywords, candidates)

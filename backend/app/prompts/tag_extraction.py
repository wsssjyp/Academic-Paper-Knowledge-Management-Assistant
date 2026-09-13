"""Prompt templates for two-stage tag extraction."""

METHOD_CANDIDATE_SYSTEM = (
    "You are an expert AI/ML paper analyst. Extract method candidates only "
    "from the provided paper excerpt. Do not infer entities that are not "
    "explicitly mentioned. Return valid JSON only."
)

METHOD_CANDIDATE_USER_TEMPLATE = """\
Read the following excerpt from an AI/ML paper and extract method candidates.

Paper excerpt:
---
{text}
---

Each candidate must contain:
- name: the method name
- role: one of "proposed", "baseline", or "related"
- evidence: a short quote or precise evidence from the excerpt
- confidence: a number from 0 to 1

Return ONLY valid JSON:
{{
  "candidates": [
    {{
      "name": "string",
      "role": "proposed",
      "evidence": "string",
      "confidence": 0.0
    }}
  ]
}}

Rules:
1. Use role "proposed" only for a method introduced or primarily contributed by this paper.
2. Use role "baseline" for an explicit comparison method or baseline.
3. Use role "related" for other methods discussed as context.
4. Do not include generic terms such as "deep learning", "neural network", or "model".
5. Return an empty candidates list when no method is supported by the excerpt.
6. Do not include commentary outside the JSON.
"""

TAG_MERGE_SYSTEM = (
    "You are an expert AI/ML paper analyst. Merge method candidates and paper "
    "metadata into a compact, evidence-grounded tag set. Prefer the paper's own "
    "keywords and core contributions. Return valid JSON only."
)

TAG_MERGE_USER_TEMPLATE = """\
Merge the following paper-level evidence into one structured tag set.

Title:
{title}

Abstract:
{abstract}

Author keywords / index terms:
{raw_keywords}

Chunk method candidates:
{candidates}

Return ONLY valid JSON with this schema:
{{
  "directions": ["string"],
  "proposed_methods": ["string"],
  "compared_methods": ["string"],
  "method_improvements": [
    {{
      "improved_method": "string",
      "baseline_method": "string",
      "description": "string"
    }}
  ],
  "datasets": ["string"],
  "innovations": ["string"],
  "result_summaries": ["Dataset | Metric | Value"],
  "raw_keywords": ["string"]
}}

Rules:
1. Use only entities supported by the title, abstract, keywords, or candidates.
2. Return at most 5 directions, 3 proposed methods, 1 compared method, and 2 method improvements.
3. Method nodes are the union of proposed_methods and compared_methods and must not exceed 4 total.
4. Preserve author keywords in raw_keywords when provided.
5. Return result_summaries as readable strings, for example "WMT14 | BLEU | 28.4".
6. Do not return legacy "results" objects.
7. If a field has no supported entries, return an empty list.
8. Do not include commentary outside the JSON.
"""

# Backwards-compatible names for callers that still import the old constants.
TAG_EXTRACTION_SYSTEM = METHOD_CANDIDATE_SYSTEM
TAG_EXTRACTION_USER_TEMPLATE = METHOD_CANDIDATE_USER_TEMPLATE

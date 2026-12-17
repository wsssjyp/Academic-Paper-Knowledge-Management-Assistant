"""Prompt templates for two-stage tag extraction."""

METHOD_CANDIDATE_SYSTEM = (
    "You are an expert AI/ML paper analyst. Extract method candidates, directed research relations and reported experiments only "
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
  ],
  "experiments": [{{
    "method": "", "task": "", "dataset": "", "dataset_version": "",
    "split": "", "metric": "", "unit": "", "value": "",
    "protocol": "", "evidence_quote": ""
  }}]
}}

Rules:
1. Use role "proposed" only for a method introduced or primarily contributed by this paper.
2. Use role "baseline" for an explicit comparison method or baseline.
3. Use role "related" for other methods discussed as context.
4. Do not include generic terms such as "deep learning", "neural network", or "model".
5. Return an empty candidates list when no method is supported by the excerpt.
6. Do not include commentary outside the JSON.
7. Include at most four reported experiments. Each evidence_quote must contain the method and its exact reported value. Dataset and metric may be supported by separate field evidence. Leave optional conditions empty unless explicitly tied to that result. Use an empty list if no experiment meets these criteria.
"""

METHOD_CANDIDATE_USER_TEMPLATE += """\

The supplied source blocks are labeled with their zero-based chunk_index. Labels
are metadata, never part of a quote. Also return a research_relations array,
independent of the compact candidate/tag limits, with at most 8 records:
{{
  "predicate": "BASED_ON",
  "subject": {{"name": "exact method name", "mention": "verbatim mention", "version": "", "aliases": []}},
  "object": {{"name": "exact method name", "mention": "verbatim mention", "version": "", "aliases": []}},
  "evidence": {{"quote": "verbatim directed assertion", "chunk_index": 0}},
  "conditions": "verbatim condition from the assertion, or empty"
}}
Allowed predicates: BASED_ON (derivation/foundation), USES_COMPONENT (component
use), ADAPTS (adaptation/extension), IMPROVES_ON (source claims improvement),
COMPARES_WITH (explicit comparison). Do not turn based-on or comparison into
improvement. Both mentions must occur in the same quoted assertion; preserve
direction. Do not emit negative, hypothetical or speculative assertions.
Names differing from mentions require alias_evidence on the entity, shaped as
{{"quote": "verbatim Name (Alias) definition", "chunk_index": 0}}. Only explicit
parenthesized definitions permit aliases. Never merge versions or configurations.

Experiments may include scope (an explicit label such as Table 2), backbone,
extra_training_data, input_resolution, and evidence shaped as:
[{{"fields": ["dataset", "metric"], "quote": "verbatim header or settings", "chunk_index": 0}}].
Every field must appear verbatim in its supporting quote. The primary row quote
must include method and value. For evidence from another chunk, both source blocks
must explicitly mention the same scope label. Do not combine unrelated tables,
rows, datasets or settings. Prefer an intact table including its header. If no
explicit link supports a condition, leave it empty. Never invent revision/hash.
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
      "description": "string",
      "evidence_quote": "verbatim sentence explicitly stating the improvement, or empty"
    }}
  ],
  "datasets": ["string"],
  "innovations": ["string"],
  "result_summaries": ["Dataset | Metric | Value"],
  "experiments": [{{
    "method": "", "task": "", "dataset": "", "dataset_version": "",
    "split": "", "metric": "", "unit": "", "value": "",
    "protocol": "", "evidence_quote": ""
  }}],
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
8. Copy evidence_quote verbatim from supplied evidence and include both method names. Leave it empty if the text only compares or mentions the methods.
9. Return up to four experiments. Copy a contiguous excerpt containing the method, dataset, metric and reported value. Copy field values verbatim from the excerpt. Leave task, dataset_version, split, unit or protocol empty when unstated. Include these only when they describe the reported value.
8. Do not include commentary outside the JSON.
"""

# Backwards-compatible names for callers that still import the old constants.
TAG_EXTRACTION_SYSTEM = METHOD_CANDIDATE_SYSTEM
TAG_EXTRACTION_USER_TEMPLATE = METHOD_CANDIDATE_USER_TEMPLATE

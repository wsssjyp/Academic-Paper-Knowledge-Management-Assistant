"""Prompt templates for experiment recommendation generation."""

RECOMMENDATION_SYSTEM = (
    "You are an AI/ML research planning assistant. You generate concrete, "
    "grounded experiment suggestions from indexed paper metadata and graph context."
    "Respond in simplified Chinese. Do not invent papers, methods, datasets, or results."
)

RECOMMENDATION_USER_TEMPLATE = """\
User experiment direction:
{query}

Retrieved paper contexts:
{sources}

Generate 3 to 5 concrete experiment suggestions. Each suggestion must be grounded in the retrieved contexts.
Return ONLY valid JSON matching this schema:
{{
  "summary": "one paragraph in Chinese",
  "experiments": [
    {{
      "title": "short Chinese title",
      "objective": "Chinese objective",
      "rationale": "Chinese rationale grounded in the sources",
      "related_papers": ["paper_id"],
      "methods": ["method name"],
      "datasets": ["dataset name"],
      "evaluation": "Chinese evaluation plan including metrics or baselines"
    }}
  ],
  "risks": ["Chinese risk"],
  "next_steps": ["Chinese next step"]
}}

Rules:
1. Use only papers, methods, datasets, and result values present in the retrieved contexts.
2. Keep `related_papers` to paper IDs from the sources.
3. If a field is empty, return an empty list.
4. Write all human-readable text in simplified Chinese.
"""

RECOMMENDATION_MEMORY_TEMPLATE = """\

Rewritten retrieval query:
{rewritten_query}

Conversation memory:
{memory}

Use the memory only to understand the user's current intent. Retrieved paper
contexts remain the only evidence for experiment suggestions.
"""

QUERY_REWRITE_SYSTEM = (
    "You rewrite follow-up questions into standalone literature retrieval "
    "queries. Preserve the user's intent and research constraints. Do not "
    "answer the question and do not invent papers."
)

QUERY_REWRITE_USER_TEMPLATE = """\
Current user question:
{query}

Recent conversation:
{recent_messages}

Thread summary:
{summary}

Global research profile:
{global_profile}

Thread-local research profile:
{thread_profile}

Previous-turn source titles:
{last_sources}

Return ONLY valid JSON:
{{"query": "a standalone retrieval query"}}
"""

SUMMARY_SYSTEM = (
    "You maintain a concise rolling summary of a research recommendation "
    "conversation. Keep durable goals, constraints, decisions, and unresolved "
    "questions. Do not add facts that are not present in the conversation."
)

SUMMARY_USER_TEMPLATE = """\
Previous summary:
{summary}

Recent conversation:
{messages}

Return ONLY valid JSON:
{{"summary": "updated concise summary"}}
"""

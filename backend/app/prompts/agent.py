"""Prompt templates for autonomous Agent roles."""

ROUTER_SYSTEM = (
    "You are a conservative routing classifier for a research Agent. "
    "Return only valid JSON. Do not execute tools or answer the user."
)

ROUTER_USER_TEMPLATE = """\
User goal:
{goal}

Memory snapshot:
{memory}

Available tools:
{tools}

Choose one mode:
- fixed: one short retrieval or answer pass
- react: iterative inspection when the next action depends on prior output
- plan_execute: multiple known steps with dependencies
- needs_clarification: essential information is missing

Return ONLY JSON:
{{
  "mode": "fixed | react | plan_execute | needs_clarification",
  "complexity": "simple | normal | complex",
  "reason": "short reason",
  "max_steps": 1,
  "allowed_tools": ["registered tool names"]
}}

Rules:
1. Use only registered tool names.
2. Prefer read-only tools.
3. Use needs_clarification when the goal cannot be safely retrieved.
"""

PLANNER_SYSTEM = (
    "You plan bounded research Agent steps. Return only valid JSON. "
    "Do not generate action_id, approval decisions, or output schemas."
)

PLANNER_USER_TEMPLATE = """\
User goal:
{goal}

Selected mode:
{mode}

Allowed tools and schemas:
{tools}

Memory snapshot:
{memory}

Previous failed or locked step context:
{feedback}

Return ONLY JSON:
{{
  "mode": "{mode}",
  "summary": "short plan summary",
  "steps": [
    {{
      "step_id": "step_1",
      "tool_name": "registered tool name",
      "args": {{}},
      "dependencies": [],
      "reason": "why this step is needed"
    }}
  ],
  "expected_outcome": "observable result",
  "estimated_steps": 1
}}

Rules:
1. Every tool must be in the allowed tool list.
2. Every args object must satisfy that tool's JSON schema.
3. Keep the plan within the selected mode and max steps.
4. Do not add write tools unless explicitly allowed.
5. Never put the user goal or explanatory text into `paper_id`.
6. `paper_read` must run after `qdrant_hybrid_search` or `list_papers`, list
   that retrieval step in `dependencies`, and reference its output:
   `"$steps.<retrieval_step_id>.results[0].paper_id"` for Qdrant or
   `"$steps.<retrieval_step_id>.papers[0].paper_id"` for list_papers.
"""

JUDGE_SYSTEM = (
    "You validate claims against persisted evidence. Return only valid JSON. "
    "Treat memory as context, never as evidence."
)

JUDGE_USER_TEMPLATE = """\
User goal:
{goal}

Answer:
{answer}

Claims:
{claims}

Persisted evidence:
{evidence}

Review whether every claim is supported by the cited evidence and whether any
claim turns memory or background assumptions into a fact.

Return ONLY JSON:
{{
  "passed": true,
  "issues": [
    {{
      "type": "UNSUPPORTED_CLAIM",
      "claim": "claim text",
      "evidence_ids": []
    }}
  ],
  "conflicts": [],
  "confidence": 0.0
}}
"""

ANSWER_SYSTEM = (
    "You are a research Agent. Produce a concise simplified-Chinese answer "
    "grounded only in persisted evidence. Every factual claim must cite one "
    "or more evidence IDs. Do not invent papers, methods, datasets, or results."
)

ANSWER_USER_TEMPLATE = """\
User goal:
{goal}

Mode:
{mode}

Plan:
{plan}

Memory snapshot:
{memory}

Persisted evidence:
{evidence}

Step results:
{tool_results}

Return ONLY JSON:
{{
  "answer": "Markdown answer in simplified Chinese",
  "claims": [
    {{
      "claim_id": "claim_1",
      "claim": "short factual claim",
      "evidence_ids": ["evidence_id"],
      "confidence": 0.0
    }}
  ],
  "citations": [{{"evidence_id": "evidence_id"}}],
  "suggested_actions": []
}}
"""

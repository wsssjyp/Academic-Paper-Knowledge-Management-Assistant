"""Bounded source retrieval and quote-backed selection for a research subtask."""

from collections import defaultdict
from collections.abc import Awaitable, Callable
from time import monotonic
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

TOP_K = 4
CANDIDATE_CHARS = 2400
ASSESSMENT_CHARS = 16_000
FINAL_CHARS = 3200
MAX_ROUNDS = 2
MAX_ROUND_QUERIES = 2
Variant = Literal["baseline", "selection", "followup", "combined"]
Key = tuple[str, str]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Need(StrictModel):
    fact: str = Field(min_length=1, max_length=360)
    query: str = Field(min_length=1, max_length=600)
    paper_id: str | None = Field(default=None, min_length=1, max_length=300)
    bridge: bool = False


class EvidencePlan(StrictModel):
    question: str = Field(min_length=1, max_length=2000)
    needs: list[Need] = Field(min_length=1, max_length=8)


class Proof(StrictModel):
    paper_id: str = Field(min_length=1, max_length=300)
    chunk_id: str = Field(min_length=1, max_length=400)
    quote: str = Field(min_length=8, max_length=180)

    @property
    def key(self) -> Key:
        return self.paper_id, self.chunk_id


class Finding(StrictModel):
    need: int = Field(ge=1, le=8)
    status: Literal["supported", "missing", "conflict"]
    proofs: list[Proof] = Field(default_factory=list, max_length=4)
    direct_query: str | None = Field(default=None, min_length=1, max_length=600)
    bridge_terms: list[str] = Field(default_factory=list, max_length=4)


class Assessment(StrictModel):
    findings: list[Finding] = Field(max_length=8)


class RetrievalBudgetReached(RuntimeError):
    """The caller has reserved the remaining budget for finalization."""


def key_of(row) -> Key:
    return row["paper_id"], row["chunk_id"]


def candidate_excerpt(text, query, cap=CANDIDATE_CHARS):
    if len(text) <= cap:
        return text
    from app.services.graph_retrieval import relevance

    starts = list(range(0, len(text) - cap + 1, max(1, cap // 3)))
    starts.append(len(text) - cap)
    windows = (text[start:start + cap] for start in starts)
    return max(windows, key=lambda window: relevance(window, query))


def visible_candidates(rows):
    """Exactly the source views sent to the assessor."""
    cap = min(CANDIDATE_CHARS, ASSESSMENT_CHARS // max(1, len(rows)))
    return [
        {"paper_id": row["paper_id"], "chunk_id": row["chunk_id"], "title": row.get("title"),
         "text": candidate_excerpt(row["snippet"], row["query"], cap)}
        for row in rows
    ]


def verified_proofs(need, finding, views):
    valid = []
    for proof in finding.proofs:
        if need.paper_id is not None and proof.paper_id != need.paper_id:
            continue
        if (any(proof.quote in text for text in views.get(proof.key, ()))
                and proof.key not in {item.key for item in valid}):
            valid.append(proof)
    if finding.status == "conflict":
        return valid[:2] if len(valid) >= 2 else []
    return valid if finding.status == "supported" else []


def choose_context(ranked, findings, limit=TOP_K, *, protect=True):
    """Cover verified facts first and retain both sides of reported conflicts."""
    options = {}
    for index, (status, proofs) in findings.items():
        if status == "conflict":
            for side, proof in enumerate(proofs):
                options[index, side] = {proof.key}
        else:
            options[index, 0] = {proof.key for proof in proofs}

    selected = []
    pending = set(options)
    if protect:
        for _ in range(limit):
            best = max((key for key in ranked if key not in selected),
                       key=lambda key: sum(key in options[item] for item in pending), default=None)
            covered = {item for item in pending if best in options[item]}
            if not covered:
                break
            selected.append(best)
            pending -= covered
    return (selected + [key for key in ranked if key not in selected])[:limit]


def covered_facts(plan, selected, findings):
    coverage = []
    quotes = defaultdict(list)
    for index, need in enumerate(plan.needs, 1):
        status, proofs = findings.get(index, ("missing", []))
        visible = [proof for proof in proofs if proof.key in selected]
        if not visible or (status == "conflict" and len(visible) < 2):
            coverage.append({"need": index, "fact": need.fact, "paper_id": need.paper_id, "status": "missing",
                             "reason": "context_limit" if proofs else "no_verified_quote"})
            continue
        if status == "supported":
            visible = visible[:1]
        for proof in visible:
            if proof.quote not in quotes[proof.key]:
                quotes[proof.key].append(proof.quote)
        coverage.append({"need": index, "fact": need.fact, "paper_id": need.paper_id, "status": status,
                         "sources": [proof.model_dump() for proof in visible]})
    return coverage, quotes


def result_view(plan, selected, rows, findings, windows):
    coverage, quotes = covered_facts(plan, selected, findings)
    # The exact spans survive both child handoff and main-Agent review. Allocate
    # leftover space to context without clipping any verified quote.
    quote_chars = sum(len("\n".join(parts)) for parts in quotes.values())
    extra = max(0, FINAL_CHARS - quote_chars - 2 * len(selected)) // max(1, len(selected))
    evidence = []
    for key in selected:
        row = rows[key]
        snippet = "\n".join(quotes[key])
        if extra:
            window = windows[key]
            excerpt = candidate_excerpt(window["snippet"], window["query"], extra)
            snippet = (snippet + "\n\n" if snippet else "") + excerpt
        if snippet.strip():
            evidence.append({**row, "snippet": snippet, "source_type": "crosspaper_evidence",
                "metadata": {**row.get("metadata", {}), "quotes": quotes[key]}})
    return coverage, evidence


def followup_queries(plan, findings, proposals, views, used):
    result = []
    for index, need in sorted(enumerate(plan.needs, 1), key=lambda item: not item[1].bridge):
        if index in findings or index not in proposals:
            continue
        proposal = proposals[index]
        if proposal.direct_query:
            direct = (proposal.direct_query, need.paper_id, False)
            if direct not in used and direct not in result:
                result.append(direct)
        if need.bridge and len(result) < MAX_ROUND_QUERIES:
            texts = [text.casefold() for passages in views.values() for text in passages]
            terms = [term.strip() for term in proposal.bridge_terms if 2 <= len(term.strip()) <= 80
                     and any(term.strip().casefold() in text for text in texts)]
            if terms:
                bridge = (f"{' '.join(dict.fromkeys(terms))} {need.query}", None, True)
                if bridge not in used and bridge not in result:
                    result.append(bridge)
        if len(result) >= MAX_ROUND_QUERIES:
            break
    return result[:MAX_ROUND_QUERIES]


async def retrieve_evidence(
    plan: EvidencePlan,
    search: Callable[..., Awaitable[dict]],
    assess: Callable[[EvidencePlan, list[dict], list[dict]], Awaitable[Assessment]],
    *,
    variant: Variant = "combined",
    limit: int = TOP_K,
):
    """Run a fixed initial pass and at most two gap-driven follow-up passes."""
    started = monotonic()
    limit = min(TOP_K, max(1, limit))
    protect = variant in {"selection", "combined"}
    supplement = variant in {"followup", "combined"}
    queries = list(dict.fromkeys((need.query, need.paper_id, False) for need in plan.needs)) if protect else [
        (plan.question, None, False)
    ]
    rows, calls, used, priority, findings = {}, [], set(), {}, {}
    windows = {}
    initial_final = []
    followup_final = {}
    stop = "first_pass_only"
    model_calls = 0
    for round_index in range(MAX_ROUNDS + 1):
        exhausted = False
        for query, paper_id, bridge in queries:
            try:
                result = await search(query=query, paper_id=paper_id, bridge=bridge, index=len(calls))
            except RetrievalBudgetReached:
                exhausted = True
                break
            used.add((query, paper_id, bridge))
            trace = result.get("retrieval_trace") or {}
            calls.append({"query": query, "paper_id": paper_id, "bridge": bridge, "round": round_index, **trace})
            ordered = trace.get("fused", [])
            local_order = list(dict.fromkeys([*ordered, *trace.get("ranked", [])]))
            local_ranks = {chunk_id: rank for rank, chunk_id in enumerate(local_order)}
            for evidence in result.get("evidence", []):
                key = key_of(evidence)
                if (paper_id and key[0] != paper_id) or not evidence["snippet"].strip():
                    continue
                rows.setdefault(key, evidence)
                windows[key] = {"snippet": evidence["snippet"], "query": query}
                rank = (local_ranks.get(key[1], len(local_ranks)), len(calls))
                priority[key] = min(rank, priority.get(key, rank))
            if not protect:
                by_id = {key[1]: key for key in rows}
                query_final = [by_id[chunk_id] for chunk_id in ordered[:limit] if chunk_id in by_id]
                if round_index == 0:
                    initial_final = query_final
                else:
                    followup_final[len(calls)] = query_final
        ranked = sorted(rows, key=lambda key: (priority[key], key))
        if not protect:
            latest = [key for query_rows in followup_final.values() for key in query_rows]
            ranked = list(dict.fromkeys([*initial_final, *latest]))
        if variant == "baseline":
            stop = "legacy_top_k"
            break
        # Use a bounded, source-balanced view for assessing candidates. Always
        # retain previously verified spans for conflict checks in later rounds.
        prior = list(dict.fromkeys(proof.key for _, proofs in findings.values() for proof in proofs))
        keys = list(dict.fromkeys([*prior, *(ranked if protect or round_index else initial_final)]))[:20]
        # Source views may get shorter when more candidates arrive. Preserve
        # preceding, actually observed text for already checked quotes.
        passages = [{**rows[key], **windows[key]} for key in keys]
        visible = visible_candidates(passages)
        views = defaultdict(list)
        for row in visible:
            views[key_of(row)].append(row["text"])
        previous, _ = covered_facts(plan, keys, findings)
        for item in previous:
            for source in item.get("sources", []):
                views[key_of(source)].append(source["quote"])
        if not visible:
            stop = "budget_exhausted" if exhausted else "no_candidates"
            break
        before = {index: status for index, (status, _) in findings.items()}
        try:
            model_calls += 1
            assessment = await assess(plan, visible, previous)
        except RetrievalBudgetReached:
            model_calls -= 1
            stop = "budget_exhausted"
            break
        except ValueError:
            stop = "assessment_invalid"
            break
        proposals = {}
        for finding in assessment.findings:
            index = finding.need
            if index > len(plan.needs) or index in proposals:
                continue
            proposals[index] = finding
            proofs = verified_proofs(plan.needs[index - 1], finding, views)
            if not proofs:
                continue
            current = findings.get(index)
            if finding.status == "conflict" or current is None:
                findings[index] = finding.status, proofs
            elif current[0] == "supported":
                existing = {proof.key for proof in current[1]}
                current[1].extend(proof for proof in proofs if proof.key not in existing)
        if all(index in findings for index in range(1, len(plan.needs) + 1)):
            stop = "conflict" if any(status == "conflict" for status, _ in findings.values()) else "complete"
            break
        if exhausted:
            stop = "budget_exhausted"
            break
        if not supplement:
            break
        if round_index and before == {index: status for index, (status, _) in findings.items()}:
            stop = "no_new_evidence"
            break
        if round_index == MAX_ROUNDS:
            stop = "round_limit"
            break
        queries = followup_queries(plan, findings, proposals, views, used)
        if not queries:
            stop = "no_grounded_query"
            break

    # In the follow-up-only variant, append new results ahead of lower-ranked
    # first-pass context. No proof-driven selection is used in this ablation.
    if variant == "followup" and followup_final:
        leading = [keys[0] for keys in followup_final.values() if keys]
        ranked = list(dict.fromkeys([*initial_final[:1], *leading, *ranked]))
    selected = choose_context(ranked, findings, limit, protect=protect)
    coverage, evidence = result_view(plan, selected, rows, findings, windows)
    if stop == "complete" and any(item["status"] == "missing" for item in coverage):
        stop = "context_limit"
    return {
        "coverage": coverage, "evidence": evidence, "stop_reason": stop,
        "trace": {"variant": variant, "queries": calls, "model_calls": model_calls,
                  "additional_rounds": max((item["round"] for item in calls), default=0),
                  "visible_chunk_ids": [item["chunk_id"] for item in evidence],
                  "elapsed_ms": round((monotonic() - started) * 1000)},
    }

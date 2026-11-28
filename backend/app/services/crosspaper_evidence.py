"""Bounded source retrieval and quote-backed selection for a research subtask."""

import asyncio
import re
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from functools import partial
from hashlib import sha256
from itertools import combinations
from time import monotonic
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

TOP_K = 4
CANDIDATE_CHARS = 2400
ASSESSMENT_CHARS = 16_000
FINAL_CHARS = 3200
MAX_ROUNDS = 2
MAX_ROUND_QUERIES = 2
MAX_CANDIDATES = 20
MAX_NUMBERED_QUOTES = 80
LEGACY_STRATEGY = "legacy-v1"
PARALLEL_STRATEGY = "parallel-v1"
EXCERPT_STRATEGY = "excerpts-v1"
OPTIMIZED_STRATEGY = "incremental-v1"
EXCERPT_V2 = "excerpts-v2"
INCREMENTAL_V2 = "incremental-v2"
RECOVERED_STRATEGIES = frozenset({EXCERPT_V2, INCREMENTAL_V2})
RECOVERED_RUN_STRATEGIES = RECOVERED_STRATEGIES | {PARALLEL_STRATEGY}
NUMBERED_STRATEGIES = RECOVERED_STRATEGIES | {EXCERPT_STRATEGY, OPTIMIZED_STRATEGY}
INCREMENTAL_STRATEGIES = frozenset({OPTIMIZED_STRATEGY, INCREMENTAL_V2})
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
    _decisions: list[dict] = PrivateAttr(default_factory=list)


class RetrievalBudgetReached(RuntimeError):
    """The caller has reserved the remaining budget for finalization."""


class QueryFailed(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class AssessmentParseError(ValueError):
    def __init__(self, message, decisions=()):
        super().__init__(message)
        self.decisions = list(decisions)


def key_of(row) -> Key:
    return row["paper_id"], row["chunk_id"]


def candidate_excerpt(text, query, cap=CANDIDATE_CHARS):
    return candidate_window(text, query, cap)[1]


def candidate_window(text, query, cap=CANDIDATE_CHARS):
    if len(text) <= cap:
        return 0, text
    from app.services.graph_retrieval import relevance

    starts = list(range(0, len(text) - cap + 1, max(1, cap // 3)))
    starts.append(len(text) - cap)
    start = max(starts, key=lambda start: relevance(text[start:start + cap], query))
    return start, text[start:start + cap]


def visible_candidates(rows):
    """Exactly the source views sent to the assessor."""
    cap = min(CANDIDATE_CHARS, ASSESSMENT_CHARS // max(1, len(rows)))
    return [
        {"paper_id": row["paper_id"], "chunk_id": row["chunk_id"], "title": row.get("title"),
         "text": candidate_excerpt(row["snippet"], row["query"], cap)}
        for row in rows
    ]


_BOUNDARY = re.compile(r"(?<=[.!?。！？])(?=\s|[^\x00-\x7f]|$)|\n[ \t]*\n")


def original_spans(text):
    """Keep every span contiguous, including PDF line breaks and table cells."""
    cuts = [0, *(match.end() for match in _BOUNDARY.finditer(text)), len(text)]
    sentences = []
    for left, right in zip(cuts, cuts[1:]):
        segment = text[left:right]
        start = left + len(segment) - len(segment.lstrip())
        end = left + len(segment.rstrip())
        if end - start >= 8:
            sentences.append((start, end))
    for index, (start, end) in enumerate(sentences):
        if end - start <= 180:
            yield start, end
            if index and end - sentences[index - 1][0] <= 180:
                yield sentences[index - 1][0], end
            continue
        # Long sentences, formula blocks and PDF tables need an overlapping
        # window. Prefer word boundaries, with a character fallback for CJK.
        while end - start > 180:
            stop = start + 180
            boundary = text.rfind(" ", stop - 30, stop)
            yield start, boundary if boundary >= 0 else stop
            start += 105
            while start < stop and text[start].isspace():
                start += 1
        yield start, end


def numbered_candidates(plan, ranked, windows, associations, seen, previous, *, balanced=False, only_missing=False):
    from app.services.graph_retrieval import relevance

    passages = {}
    for key in ranked:
        for window in windows.get(key, ()):
            text, offset = window["snippet"], window["offset"]
            fingerprint = window["source_hash"]
            for left, right in original_spans(text):
                exact = text[left:right]
                left += len(exact) - len(exact.lstrip())
                right = left + len(exact.strip())
                quote = text[left:right]
                start, end = offset + left, offset + right
                identity = (key, fingerprint, start, end)
                if identity in passages or any(lo <= start and end <= hi for lo, hi in seen.get((key, fingerprint), ())):
                    continue
                context_left, context_right = max(0, left - 75), min(len(text), right + 75)
                passages[identity] = {
                    "paper_id": key[0], "chunk_id": key[1], "start": start, "end": end,
                    "source_sha256": fingerprint, "sha256": sha256(quote.encode()).hexdigest(),
                    "text": quote, "before": text[context_left:left], "after": text[right:context_right],
                    "queries": sorted(associations[key]),
                }
    order = {key: rank for rank, key in enumerate(ranked)}
    targets = [i for i in range(1, len(plan.needs) + 1)
               if not previous or previous[i - 1]["status"] == "missing"]
    if not only_missing:
        targets += [i for i in range(1, len(plan.needs) + 1) if i not in targets]
    queues = []
    for index in targets:
        need = plan.needs[index - 1]
        eligible = [identity for identity, row in passages.items()
                    if need.paper_id is None or row["paper_id"] == need.paper_id]
        scores = {identity: relevance(passages[identity]["text"], f"{need.query} {need.fact}")
                  for identity in eligible}
        ranked_spans = sorted((identity for identity in eligible if not only_missing or scores[identity]),
                              key=lambda identity: (-scores[identity], order[identity[0]], identity[2]))
        if balanced:
            by_source = defaultdict(deque)
            for identity in ranked_spans:
                by_source[identity[0]].append(identity)
            queues.append(deque(group.popleft() for group in round_robin(by_source.values())))
            continue
        # Give distinct papers a turn within each fact as well.
        by_paper = defaultdict(deque)
        for identity in ranked_spans:
            by_paper[identity[0][0]].append(identity)
        queues.append(deque(groups.popleft() for groups in round_robin(by_paper.values())))
    visible, selected, sources = [], set(), set()
    displayed = defaultdict(list)
    space = ASSESSMENT_CHARS - sum(len(source["quote"])
        for item in previous for source in item.get("sources", []))
    for queue in round_robin(queues):
        identity = queue.popleft()
        key, fingerprint, start, end = identity
        if identity in selected or (balanced and key not in sources and len(sources) >= MAX_CANDIDATES):
            continue
        row = passages[identity]
        if balanced:
            previous_ranges = displayed[key, fingerprint]
            if any(lo <= start and end <= hi for lo, hi in previous_ranges):
                continue
            # A short context neighborhood accompanies the first quote from
            # each source. Later quotes spend the budget on selectable text.
            row = {**row, "before": row["before"][-45:] if key not in sources else "",
                   "after": row["after"][:45] if key not in sources else ""}
        size = sum(len(row[field]) for field in ("text", "before", "after"))
        if size > space:
            if len(row["text"]) > space:
                continue
            size = len(row["text"])
            row = {**row, "before": "", "after": ""}
        visible.append({"evidence_id": f"E{len(visible) + 1}", **row})
        selected.add(identity)
        sources.add(key)
        displayed[key, fingerprint].append((start, end))
        space -= size
        if len(visible) >= (MAX_NUMBERED_QUOTES if balanced else MAX_CANDIDATES) or space < 8:
            break
    return visible


def record_visible_ranges(seen, visible, *, include_context=True):
    for row in visible:
        ranges = seen[key_of(row), row["source_sha256"]]
        start, end = row["start"], row["end"]
        if include_context:
            start -= len(row["before"])
            end += len(row["after"])
        merged = []
        for left, right in sorted([*ranges, (start, end)]):
            if merged and left <= merged[-1][1]:
                merged[-1] = merged[-1][0], max(merged[-1][1], right)
            else:
                merged.append((left, right))
        ranges[:] = merged


def round_robin(queues):
    pending = deque(queue for queue in queues if queue)
    while pending:
        queue = pending.popleft()
        yield queue
        if queue:
            pending.append(queue)


async def parallel_searches(queries, search, prepare, start_index):
    """Admit in plan order, fill two slots, and drain them before leaving."""
    pending = {}
    results = []
    stop = None
    next_index = 0

    async def execute(call):
        started = monotonic()
        try:
            return await call(), None, round((monotonic() - started) * 1000)
        except RetrievalBudgetReached:
            code = "budget_exhausted"
        except PermissionError:
            code = "forbidden"
        except QueryFailed as exc:
            code = exc.code
        except TimeoutError:
            code = "timeout"
        return {}, code, round((monotonic() - started) * 1000)

    async with AsyncExitStack() as admitted:
        try:
            while pending or (next_index < len(queries) and not stop):
                while not stop and len(pending) < 2 and next_index < len(queries):
                    query = queries[next_index]
                    index = start_index + next_index
                    next_index += 1
                    args = dict(query=query[0], paper_id=query[1], bridge=query[2], index=index)
                    try:
                        if prepare:
                            call = await admitted.enter_async_context(prepare(**args))
                        else:
                            call = partial(search, **args)
                    except RetrievalBudgetReached:
                        stop = "budget_exhausted"
                        break
                    except QueryFailed as exc:
                        results.append((index, query, {}, exc.code, 0))
                        if exc.code in {"forbidden", "unauthorized"}:
                            stop = "query_forbidden"
                        continue
                    pending[asyncio.create_task(execute(call))] = index, query
                if not pending:
                    break
                done, _ = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for task in sorted(done, key=lambda task: pending[task][0]):
                    index, query = pending.pop(task)
                    result, code, elapsed = task.result()
                    results.append((index, query, result, code, elapsed))
                    if code == "budget_exhausted":
                        stop = code
                    elif not stop and code in {"forbidden", "permission_denied", "unauthorized"}:
                        stop = "query_forbidden"
                if stop == "budget_exhausted" and any(row[3] == stop for row in results):
                    for task in pending:
                        task.cancel()
                    await asyncio.gather(*pending, return_exceptions=True)
                    results.extend((index, query, {}, "cancelled", None) for index, query in pending.values())
                    pending.clear()
        finally:
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
    return sorted(results), stop


def verified_proofs(need, finding, views, *, joint=False):
    valid = []
    for proof in finding.proofs:
        if need.paper_id is not None and proof.paper_id != need.paper_id:
            continue
        distinct = proof not in valid if joint and finding.status == "supported" else proof.key not in {item.key for item in valid}
        if distinct and any(proof.quote in text for text in views.get(proof.key, ())):
            valid.append(proof)
    if finding.status == "conflict":
        return valid[:2] if len(valid) >= 2 else []
    if finding.status != "supported":
        return []
    if joint:
        return valid if len(valid) == len(finding.proofs) <= 2 else []
    return valid


def choose_context(ranked, findings, limit=TOP_K, *, protect=True, joint=False):
    """Cover verified facts first and retain both sides of reported conflicts."""
    if joint and protect:
        groups = [(status, {proof.key for proof in proofs}) for status, proofs in findings.values()]
        verified = [key for key in ranked if any(key in keys for _, keys in groups)]

        def coverage(group):
            selected = set(group)
            covered = [status for status, keys in groups if keys <= selected]
            return covered.count("conflict"), len(covered)

        best = max(combinations(verified, min(limit, len(verified))), key=coverage)
        return list(best) + [key for key in ranked if key not in best][:limit - len(best)]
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


def covered_facts(plan, selected, findings, *, joint=False):
    coverage = []
    quotes = defaultdict(list)
    for index, need in enumerate(plan.needs, 1):
        status, proofs = findings.get(index, ("missing", []))
        visible = [proof for proof in proofs if proof.key in selected]
        if not visible or (status == "conflict" and len(visible) < 2) or (joint and len(visible) < len(proofs)):
            coverage.append({"need": index, "fact": need.fact, "paper_id": need.paper_id, "status": "missing",
                             "reason": "context_limit" if proofs else "no_verified_quote"})
            continue
        if status == "supported" and not joint:
            visible = visible[:1]
        for proof in visible:
            if proof.quote not in quotes[proof.key]:
                quotes[proof.key].append(proof.quote)
        coverage.append({"need": index, "fact": need.fact, "paper_id": need.paper_id, "status": status,
                         "sources": [proof.model_dump() for proof in visible]})
    return coverage, quotes


def result_view(plan, selected, rows, findings, windows, *, joint=False):
    coverage, quotes = covered_facts(plan, selected, findings, joint=joint)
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


def query_identity(call):
    query, paper_id, bridge = call
    return " ".join(query.casefold().split()), paper_id, bridge


def optimized_followups(plan, findings, proposals, views, used):
    texts = [text.casefold() for passages in views.values() for text in passages]
    result = []
    for index, need in sorted(enumerate(plan.needs, 1), key=lambda item: not item[1].bridge):
        if index in findings or index not in proposals:
            continue
        proposal = proposals[index]
        options = []
        if proposal.direct_query:
            options.append((proposal.direct_query, need.paper_id, False))
        if need.bridge:
            terms = [term.strip() for term in proposal.bridge_terms if 2 <= len(term.strip()) <= 80
                     and any(term.strip().casefold() in text for text in texts)]
            if terms:
                bridge_query = f"{' '.join(dict.fromkeys(terms))} {need.query}"
                if len(bridge_query) <= 600:
                    options.append((bridge_query, None, True))
        for call in options:
            identity = query_identity(call)
            if identity not in used:
                used.add(identity)
                result.append(call)
                if len(result) == MAX_ROUND_QUERIES:
                    return result
    return result


def valid_numbered_view(row, source_windows):
    start, end = row["start"], row["end"]
    return (8 <= end - start <= 180 and row["sha256"] == sha256(row["text"].encode()).hexdigest()
            and any(window["source_hash"] == row["source_sha256"] and window["offset"] <= start
                    and end <= window["offset"] + len(window["snippet"])
                    and window["snippet"][start - window["offset"]:end - window["offset"]] == row["text"]
                    for window in source_windows[key_of(row)].values()))


def assessment_audit(plan, visible, recalled, assessment, validated, parse_decisions, *, outcome, query_indexes, local):
    decisions = {item["need"]: item for item in parse_decisions if type(item.get("need")) is int}
    findings = {finding.need: finding.status for finding in assessment.findings} if assessment else {}
    chunks = list(dict.fromkeys(key_of(row) for row in visible))
    facts = []
    for index, need in enumerate(plan.needs, 1):
        eligible = lambda key: need.paper_id is None or key[0] == need.paper_id
        sources = [key for key in chunks if eligible(key)]
        decision = decisions.get(index, {})
        status = findings.get(index, decision.get("status"))
        if decision.get("error") and decision["error"] != "parse_failed":
            step = "citation_validation_failed"
        elif outcome != "ok" or decision.get("error") == "parse_failed":
            step = "assessment_parse_failed" if outcome != "budget_exhausted" else "assessment_budget_exhausted"
        elif status in {"supported", "conflict"} and not validated.get(index):
            step = "citation_validation_failed"
        elif validated.get(index):
            step = "verified"
        elif not sources:
            step = "source_not_displayed" if any(eligible(key) for key in recalled) else "source_not_recalled"
        elif status == "missing":
            step = "model_not_supported"
        else:
            step = "model_did_not_evaluate"
        facts.append({"need": index, "recalled": [key for key in recalled if eligible(key)],
                      "displayed": sources, "model_status": status, "model_selection": decision,
                      "validation": validated.get(index, []), "step": step})
    return {"queries": query_indexes, "expanded_existing": local, "visible": visible,
            "facts": facts, "parse_decisions": parse_decisions}


async def retrieve_evidence(
    plan: EvidencePlan,
    search: Callable[..., Awaitable[dict]],
    assess: Callable[[EvidencePlan, list[dict], list[dict]], Awaitable[Assessment]],
    *,
    variant: Variant = "combined",
    limit: int = TOP_K,
    strategy=LEGACY_STRATEGY,
    prepare_search=None,
    diagnostics=False,
):
    """Run a fixed initial pass and at most two gap-driven follow-up passes."""
    started = monotonic()
    limit = min(TOP_K, max(1, limit))
    protect = variant in {"selection", "combined"}
    supplement = variant in {"followup", "combined"}
    parallel = strategy != LEGACY_STRATEGY
    numbered = strategy in NUMBERED_STRATEGIES
    incremental = strategy in INCREMENTAL_STRATEGIES
    recovered = strategy in RECOVERED_STRATEGIES
    queries = list(dict.fromkeys((need.query, need.paper_id, False) for need in plan.needs)) if protect else [
        (plan.question, None, False)
    ]
    rows, calls, used, priority, findings = {}, [], set(), {}, {}
    windows = {}
    source_windows, associations = defaultdict(dict), defaultdict(set)
    seen_spans, seen_windows = defaultdict(list), set()
    observed = defaultdict(list)
    assessment_times = []
    audits = []
    expanded = None
    initial_final = []
    followup_final = {}
    stop = "first_pass_only"
    model_calls = 0
    for round_index in range(MAX_ROUNDS + 1):
        query_stop = None
        if parallel:
            batch, query_stop = await parallel_searches(queries, search, prepare_search, len(calls))
        else:
            batch = []
            for index, (query, paper_id, bridge) in enumerate(queries, len(calls)):
                call_started = monotonic()
                try:
                    result = await search(query=query, paper_id=paper_id, bridge=bridge, index=index)
                except RetrievalBudgetReached:
                    query_stop = "budget_exhausted"
                    break
                batch.append((index, (query, paper_id, bridge), result, None,
                              round((monotonic() - call_started) * 1000)))
        for index, call, result, error, elapsed in batch:
            query, paper_id, bridge = call
            used.add(query_identity(call) if incremental else call)
            trace = result.get("retrieval_trace") or {}
            calls.append({**trace, "query": query, "paper_id": paper_id, "bridge": bridge, "round": round_index,
                          "index": index, "elapsed_ms": elapsed, "error": error})
            ordered = trace.get("fused", [])
            local_order = list(dict.fromkeys([*ordered, *trace.get("ranked", [])]))
            local_ranks = {chunk_id: rank for rank, chunk_id in enumerate(local_order)}
            for evidence in result.get("evidence", []):
                key = key_of(evidence)
                if (paper_id and key[0] != paper_id) or not evidence["snippet"].strip():
                    continue
                rows.setdefault(key, evidence)
                windows[key] = {"snippet": evidence["snippet"], "query": query}
                if numbered:
                    metadata = evidence.get("metadata", {})
                    fingerprint = metadata.get("source_sha256") or sha256(evidence["snippet"].encode()).hexdigest()
                    offset = metadata.get("source_start", 0)
                    identity = (key, fingerprint, offset, offset + len(evidence["snippet"]))
                    source_windows[key][identity] = {**windows[key], "offset": offset, "source_hash": fingerprint}
                    associations[key].add(index + 1)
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
        keys = list(dict.fromkeys([*prior, *(ranked if protect or round_index else initial_final)]))[:MAX_CANDIDATES]
        # Source views may get shorter when more candidates arrive. Preserve
        # preceding, actually observed text for already checked quotes.
        previous, _ = covered_facts(plan, keys, findings, joint=numbered)
        local = expanded is not None
        if local:
            visible, expanded = expanded, None
        elif numbered:
            new_windows = {key: [window for identity, window in source_windows[key].items()
                                if not incremental or recovered or identity not in seen_windows] for key in ranked}
            visible = numbered_candidates(plan, ranked, new_windows, associations, seen_spans, previous, balanced=recovered)
        else:
            passages = [{**rows[key], **windows[key]} for key in keys]
            visible = visible_candidates(passages)
        if incremental:
            record_visible_ranges(seen_spans, visible, include_context=not recovered)
            if not recovered:
                seen_windows.update(identity for spans in source_windows.values() for identity in spans)
        views = defaultdict(list)
        for row in visible:
            if not recovered or valid_numbered_view(row, source_windows):
                views[key_of(row)].append(row["text"])
            if incremental:
                observed[key_of(row)].extend([row["text"], row["before"] + row["text"] + row["after"]])
        for item in previous:
            for source in item.get("sources", []):
                views[key_of(source)].append(source["quote"])
        if not visible:
            if diagnostics:
                audits.append(assessment_audit(plan, visible, ranked, None, {}, [], outcome="ok",
                                              query_indexes=[item[0] for item in batch], local=local))
            stop = query_stop or ("no_new_visible_text" if incremental and round_index else "no_candidates")
            break
        before = {index: status for index, (status, _) in findings.items()}
        assessment_started = monotonic()
        outcome = "ok"
        assessment = None
        decisions = []
        try:
            model_calls += 1
            assessment = await assess(plan, visible, [] if numbered and not round_index else previous)
        except RetrievalBudgetReached:
            model_calls -= 1
            stop = "budget_exhausted"
            outcome = stop
        except ValueError as exc:
            stop = "assessment_invalid"
            outcome = stop
            decisions = getattr(exc, "decisions", [])
        finally:
            assessment_times.append({"round": round_index, "outcome": outcome, "visible_candidates": len(visible),
                                     "visible_chars": sum(len(row["text"]) + len(row.get("before", ""))
                                                          + len(row.get("after", "")) for row in visible),
                                     "elapsed_ms": round((monotonic() - assessment_started) * 1000)})
        proposals, validated = {}, {}
        for finding in assessment.findings if assessment else ():
            index = finding.need
            if index > len(plan.needs) or index in proposals:
                continue
            proposals[index] = finding
            proofs = verified_proofs(plan.needs[index - 1], finding, views, joint=numbered)
            if not proofs:
                continue
            if diagnostics:
                validated[index] = [proof.model_dump() for proof in proofs]
            current = findings.get(index)
            if incremental and current and (current[0] == "conflict" or finding.status != "conflict"):
                continue
            if finding.status == "conflict" or current is None:
                findings[index] = finding.status, proofs
            elif current[0] == "supported" and not numbered:
                existing = {proof.key for proof in current[1]}
                current[1].extend(proof for proof in proofs if proof.key not in existing)
        if diagnostics:
            audits.append(assessment_audit(plan, visible, ranked, assessment, validated,
                                           assessment._decisions if assessment else decisions, outcome=outcome,
                                           query_indexes=[item[0] for item in batch], local=local))
        if outcome == "budget_exhausted" or (outcome != "ok" and not recovered):
            break
        if all(index in findings for index in range(1, len(plan.needs) + 1)):
            stop = "conflict" if any(status == "conflict" for status, _ in findings.values()) else "complete"
            break
        if query_stop:
            stop = query_stop
            break
        if not supplement:
            break
        if incremental and recovered and round_index < MAX_ROUNDS:
            current, _ = covered_facts(plan, keys, findings, joint=True)
            remaining_windows = {key: source_windows[key].values() for key in ranked}
            unshown = numbered_candidates(plan, ranked, remaining_windows, associations, seen_spans, current,
                                          balanced=True, only_missing=True)
            if unshown:
                expanded = unshown
                queries = []
                continue
        if not recovered and round_index and before == {index: status for index, (status, _) in findings.items()}:
            stop = "no_new_evidence"
            break
        if round_index == MAX_ROUNDS:
            stop = "round_limit"
            break
        queries = (optimized_followups(plan, findings, proposals, observed, used) if incremental
                   else followup_queries(plan, findings, proposals, views, used))
        if not queries:
            if outcome == "ok":
                stop = "no_grounded_query"
            break

    # In the follow-up-only variant, append new results ahead of lower-ranked
    # first-pass context. No proof-driven selection is used in this ablation.
    if variant == "followup" and followup_final:
        leading = [keys[0] for keys in followup_final.values() if keys]
        ranked = list(dict.fromkeys([*initial_final[:1], *leading, *ranked]))
    selected = choose_context(ranked, findings, limit, protect=protect, joint=numbered)
    coverage, evidence = result_view(plan, selected, rows, findings, windows, joint=numbered)
    gaps = [item for item in coverage if item["status"] == "missing"]
    if gaps and (stop == "complete" or incremental and all(item["reason"] == "context_limit" for item in gaps)):
        stop = "context_limit"
    if parallel:
        failed = {query_identity((call["query"], call["paper_id"], call["bridge"]))
                  for call in calls if call["error"]}
        for item in gaps:
            need = plan.needs[item["need"] - 1]
            if item["reason"] == "no_verified_quote" and (
                    query_identity((need.query, need.paper_id, False)) in failed or stop == "query_forbidden"):
                item["reason"] = "query_failed"
    if diagnostics:
        final = [{"need": item["need"], "status": item["status"], "reason": item.get("reason"),
                  "selected": [key_of(source) for source in item.get("sources", [])]} for item in coverage]
        for item in final:
            if item["reason"] == "context_limit":
                item["step"] = "final_context_capacity"
    return {
        "coverage": coverage, "evidence": evidence, "stop_reason": stop,
        "trace": {"variant": variant, "strategy": strategy, "timing_version": 2,
                  "queries": calls, "assessments": assessment_times, "model_calls": model_calls,
                  "call_sum_ms": sum(item["elapsed_ms"] or 0 for item in [*calls, *assessment_times]),
                  "additional_rounds": max((item["round"] for item in calls), default=0),
                  "visible_chunk_ids": [item["chunk_id"] for item in evidence],
                  "elapsed_ms": round((monotonic() - started) * 1000),
                  **({"diagnostics": {"assessments": audits, "final": final}} if diagnostics else {})},
    }

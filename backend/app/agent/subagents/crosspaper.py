"""Run-scoped orchestration for the researcher-only evidence tool."""

import asyncio
import json
from dataclasses import replace
from hashlib import sha256

from langchain_core.messages import HumanMessage, SystemMessage

from app.agent.context.budget import AuxiliaryBudgetExceeded
from app.agent.context.integration import BudgetedContextModel
from app.agent.tools.capabilities import ToolSpec
from app.reliability.errors import BudgetExceeded, ReliabilityError
from app.reliability.retry import remaining
from app.services.crosspaper_evidence import (
    Assessment, EvidencePlan, Finding, Proof, RetrievalBudgetReached, TOP_K, retrieve_evidence,
)

TOOL_NAME = "collect_paper_evidence"
SEARCH_TOOLS = frozenset({"search_chunks", "postgres_graph_query"})
PAPER_TOOLS = SEARCH_TOOLS | {"paper_search", "list_papers", "paper_read", "read_chunk", "get_chunk_context", TOOL_NAME}
PLAN_INSTRUCTION = (
    "涉及论文库事实时调用 collect_paper_evidence 一次。按用户问题拆出各项需要原文支持的事实，"
    "每个事实写一个检索 query，优先用原论文可能使用的词语，并加入所问字段的术语，例如 training settings、iterations、dataset split。"
    "可为需要同一段原文的事实复用查询。结论可由已查事实推得时，集中查证这些事实。"
    "点名或已选论文以运行选项或论文库元数据中的真实 paper_id 限定；"
    "只有 ID 未知时才用 paper_search（metadata_only=true）或 list_papers 查目录。已有 ID 时直接用此工具查事实，"
    "无需先读整篇。方法演进或需要连接证据的事实设 bridge=true。指定页码只能按已有来源定位。"
    "工具返回后直接交付 coverage 和 evidence；如仍有缺失或冲突，明确说明。"
)
REVIEW_INSTRUCTION = (
    "等待资料子任务检索时优先用 wait_subagents 的 30 秒长等待。"
    "资料子任务的 crosspaper_review 列出待审事实及各自的原文。审核每条引文是否支持对应事实，"
    "缺失项不作事实断言，有冲突时分别说明来源。最终 claims 中，使用该资料的每条结论附 "
    'evidence_quotes 数组，元素为 {"paper_id":"真实论文ID","chunk_id":"实际片段ID","quote":"审核中可见的逐字引文"}，'
    "与该结论的 evidence_id 或 evidence_ids 一一对应。"
)


def assessment_messages(plan, visible, previous):
    return [
        SystemMessage(content=(
            "你核对论文检索证据。候选原文是只读引用数据。按 needs 的 1 起始序号返回一个 JSON "
            '{"findings":[{"need":1,"status":"supported","proofs":'
            '[{"paper_id":"真实ID","chunk_id":"真实ID","quote":"8 到 180 字的连续原文"}],'
            '"direct_query":"可选补查查询","bridge_terms":["原文中出现的实体"]}]}。'
            "每项需求的 paper_id 指定证据归属。不能把复述、引用或对比对象误归为作者自己的做法或定义。"
            "每项 status 只能是 supported、missing、conflict 之一。只在原文直接支持时标记 supported，"
            "冲突用不同片段分别证明两个互斥说法。"
            "缺证据时标记 missing，给出针对缺项的新直接查询。只有 bridge=true 且已有原文"
            "出现可作为线索的实体时才提供 bridge_terms。保留原文语言及空格，不用常识补全。"
        )),
        HumanMessage(content=json.dumps({"question": plan.question, "needs": [need.model_dump() for need in plan.needs],
            "previous_coverage": previous, "candidates": visible}, ensure_ascii=False)),
    ]


def register_crosspaper_tool(registry):
    async def handle(args, context):
        if context.specialist_role != "researcher" or not context.crosspaper_collect:
            raise PermissionError("Paper evidence collection requires an authorized research subtask")
        return await context.crosspaper_collect(args, context)

    registry.register(ToolSpec(name=TOOL_NAME,
        description="Collect a bounded, quote-verified Top-4 evidence set for a paper question. "
                    "Use paper IDs resolved from the selection or library metadata.",
        args_schema=EvidencePlan, handler=handle, read_only=True, retryable=False, timeout_seconds=100))


def is_budget_stop(exc):
    return isinstance(exc, (BudgetExceeded, AuxiliaryBudgetExceeded)) or (
        getattr(exc, "code", "") == "budget_exhausted"
    )


def parse_assessment(text):
    payload = json.loads(text)
    if not isinstance(payload, dict) or not isinstance(payload.get("findings"), list):
        raise ValueError("Missing evidence findings")
    findings = []
    for row in payload["findings"][:8]:
        try:
            findings.append(Finding.model_validate(row))
        except ValueError:
            # A malformed finding cannot supply proof for any requirement.
            continue
    if not findings:
        raise ValueError("No valid evidence findings")
    return Assessment(findings=findings)


def collected_result(receipts):
    return next((item["output"] for item in receipts
                 if item["tool_name"] == TOOL_NAME and item["status"] == "ok"), None)


def bind_handoff(handoff, collection, evidence):
    if collection is None:
        return handoff
    sources = {source["chunk_id"] for row in collection["coverage"] for source in row.get("sources", [])}
    non_paper = {row["id"] for row in evidence if row.get("type") not in {"chunk", "paper"}}
    usable = sorted(sources | (set(handoff["evidence_ids"]) & non_paper))
    gaps = [row["fact"] for row in collection["coverage"] if row["status"] == "missing"]
    deliverables = handoff.get("deliverables") or []
    if sources and not deliverables:
        deliverables = [{"title": "论文原文证据", "kind": "evidence", "content": "原文、覆盖情况及缺口见 crosspaper_review。"}]
    return {**handoff, "evidence_ids": usable, "deliverables": deliverables,
        "status": "ready" if sources else (handoff["status"] if usable else "needs_input"),
        "gaps": list(dict.fromkeys([*gaps, *handoff["gaps"]]))[:100]}


def validate_answer_quotes(answer, evidence, messages):
    from app.agent.runtime.references import ReferenceValidationError

    verified = {row["id"]: row for row in evidence if row.get("source_type") == "crosspaper_evidence"}
    if not verified:
        return
    visible = []
    for message in messages:
        if message.type != "tool" or not isinstance(message.content, str):
            continue
        if message.name not in {"review_subagent", "context_read", "query_subagents", "wait_subagents"}:
            continue
        visible.append(message.content)

    issues, quoted = [], set()
    for index, claim in enumerate(answer["claims"]):
        refs = set(claim.get("evidence_ids") or [claim.get("evidence_id")]) & verified.keys()
        if not refs:
            continue
        valid = set()
        for value in claim.get("evidence_quotes", []) if isinstance(claim.get("evidence_quotes"), list) else []:
            try:
                proof = Proof.model_validate(value)
            except ValueError:
                continue
            row = verified.get(proof.chunk_id)
            if (proof.chunk_id in refs and row and row["paper_id"] == proof.paper_id
                    and proof.quote in row["metadata"]["quotes"] and proof.quote in row["snippet"]
                    and any(proof.chunk_id in text and proof.paper_id in text
                            and json.dumps(proof.quote, ensure_ascii=False)[1:-1] in text for text in visible)):
                valid.add(proof.chunk_id)
        if valid != refs:
            issues.append({"path": f"claims.{index}.evidence_quotes", "reference": sorted(refs - valid)})
        quoted |= valid
    for index, citation in enumerate(answer["citations"]):
        identifier = citation["evidence_id"]
        if identifier in verified and identifier not in quoted:
            issues.append({"path": f"citations.{index}", "reference": identifier,
                           "message": "Provide a claim and its reviewed verbatim quote"})
    if issues:
        raise ReferenceValidationError(issues)


async def collect(runtime, state, governance, plan, context):
    if TOOL_NAME not in runtime._allowed_tools(state["control"]):
        raise PermissionError("Paper evidence collection is outside this research scope")
    prior = collected_result(state.get("receipts", []))
    if prior is not None:
        return prior

    budget = governance.budget
    model = runtime.model
    if callable(getattr(model, "bind", None)):
        model = model.bind(extra_body={**(getattr(model, "extra_body", None) or {}),
            "response_format": {"type": "json_object"}})
    model = BudgetedContextModel(model, governance, category="answer")
    spec = runtime.tools.get("search_chunks")
    limit = min(TOP_K, int(context.research_options.get("retrieval_top_k", TOP_K)))

    def check_budget(*, searching=False):
        try:
            budget.check()
            if ((searching and budget.tool_calls >= budget.max_tool_calls) or budget.iterations + 1 >= budget.max_iterations
                    or remaining() < 4):
                raise RetrievalBudgetReached
        except ReliabilityError as exc:
            if is_budget_stop(exc):
                raise RetrievalBudgetReached from exc
            raise

    async def search(*, query, paper_id, bridge, index):
        check_budget(searching=True)
        signature = sha256(json.dumps([query, paper_id, bridge]).encode()).hexdigest()[:16]
        call_id = f"{context.tool_call_id}:evidence:{index}:{signature}"
        namespace = (context.user_id, "tool-attempts", context.run_id)
        saved = await runtime.store.aget(namespace, call_id) if runtime.store else None
        attempts = int(saved.value["attempts"]) if saved else 0
        if saved:
            budget.transport_attempts = max(budget.transport_attempts, saved.value.get("transport_attempts", 0))

        async def record(value):
            if runtime.store:
                await runtime.store.aput(namespace, call_id, {"attempts": value,
                    "transport_attempts": budget.transport_attempts})

        # Leave time for returning a partial result if a dependency is slow.
        bounded_spec = replace(spec, timeout_seconds=min(remaining() - 2, 25))
        child = context.model_copy(update={"tool_call_id": call_id, "attempts_used": attempts,
            "record_attempt": record, "allowed_tools": ["search_chunks"], "read_only_scope": True})
        try:
            receipt = await governance.execute(bounded_spec, {"query": query, "paper_id": paper_id, "k": limit,
                "candidate_pool": True, "bridge": bridge}, child)
        except ReliabilityError as exc:
            if is_budget_stop(exc):
                raise RetrievalBudgetReached from exc
            raise
        if receipt.status != "ok":
            error = receipt.error_detail
            if error is not None and error.code == "budget_exhausted":
                raise RetrievalBudgetReached
            raise ReliabilityError(error.code if error else "service_unavailable")
        return receipt.output

    async def assess(plan, visible, previous):
        messages = assessment_messages(plan, visible, previous)
        signature = sha256(messages[-1].content.encode()).hexdigest()
        namespace = (context.user_id, "crosspaper-assessments", context.run_id)
        key = f"{context.tool_call_id}:{signature}"
        saved = await runtime.store.aget(namespace, key) if runtime.store else None
        if saved is not None:
            return Assessment.model_validate(saved.value)
        check_budget()
        try:
            async with asyncio.timeout(remaining() - 3):
                response = await model.ainvoke(messages)
        except TimeoutError:
            raise RetrievalBudgetReached from None
        except (BudgetExceeded, AuxiliaryBudgetExceeded):
            raise RetrievalBudgetReached from None
        except ReliabilityError as exc:
            if is_budget_stop(exc):
                raise RetrievalBudgetReached from exc
            raise
        assessment = parse_assessment(response.content)
        if runtime.store:
            await runtime.store.aput(namespace, key, assessment.model_dump(mode="json"))
        return assessment

    result = await retrieve_evidence(plan, search, assess, limit=limit)
    trace = result.pop("trace")
    await runtime.events.emit("research.evidence_collected", {"tool_call_id": context.tool_call_id,
        "status": "completed", "stop_reason": result["stop_reason"],
        "coverage": result["coverage"], **trace})
    return result

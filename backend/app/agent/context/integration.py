"""Runtime adapter: checkpoint prepared inputs before any answer invocation."""
from __future__ import annotations

import hashlib
import json
import time
import asyncio

from langchain_core.messages import SystemMessage
from langchain_core.utils.function_calling import convert_to_openai_tool

from app.config import settings


def context_policy(control=None):
    from .budget import ContextPolicy
    model = ((control or {}).get("execution_policy") or {}).get("models", {}).get("answer")
    if model:
        return ContextPolicy(work_budget=model["input_budget"], output_reserve=model["output_reserve"],
            trigger_ratio=settings.context_trigger_ratio, target_ratio=settings.context_target_ratio)
    return ContextPolicy(work_budget=settings.context_work_budget,
        model_window=settings.context_model_window, output_reserve=settings.context_output_reserve,
        trigger_ratio=settings.context_trigger_ratio, target_ratio=settings.context_target_ratio,
        min_turn_interval=settings.context_min_turn_interval, min_reduction=settings.context_min_reduction,
        max_batches=settings.context_max_batches, branch_similarity=settings.context_branch_similarity,
        branch_confidence=settings.context_branch_confidence)


def explicit_token_counter(control=None, category="answer"):
    """Use only an operator-declared tokenizer; never infer a model window/name."""
    capability = ((control or {}).get("execution_policy") or {}).get("models", {}).get(category)
    configured = capability.get("tokenizer") if capability else settings.context_tokenizer_encoding
    if not configured:
        return None
    import tiktoken
    encoding = tiktoken.get_encoding(configured)
    return lambda text: len(encoding.encode(text, disallowed_special=()))


async def prepare_runtime_context(runtime, state, *, config=None, reserved_input_tokens=0):
    governance = runtime._governance(state)
    projected = state
    if state.get("memory", {}).get("memory26"):
        from app.agent.memory.runtime import refresh_model_memory
        projected = await refresh_model_memory(state)
        refreshed = await runtime._context_node(projected)
        projected = {**projected, "messages": [*refreshed["messages"],
            *[m for m in projected.get("messages", []) if m.id not in {"runtime-context", "runtime-instructions"}]]}
    messages = list(projected.get("messages", []))
    current_run = str(projected.get("control", {}).get("run_id", ""))
    messages = [message for message in messages if not (
        isinstance(message, SystemMessage) and str(message.id or "").endswith(":answer-format")
        and message.id != f"{current_run}:answer-format")]
    if projected.get("control", {}).get("crosspaper_answer_only"):
        from app.agent.subagents.crosspaper import final_paper_messages
        messages = final_paper_messages(projected, messages)
    if not settings.context_management_enabled:
        from app.agent.memory.context import build_model_context
        view, delta = await build_model_context(messages, projected.get("memory", {}), runtime.model,
            budget=settings.agent_context_char_budget)
        return {"context_input": view, "context_memory_update": delta,
            "memory": {**projected.get("memory", {}), **delta}}

    # Old review prompts are transient control messages, never permanent facts.
    # In particular their embedded child output must not bypass source fences
    # simply because an older checkpoint represented it as a SystemMessage.
    current_run = str(projected.get("control", {}).get("run_id", ""))
    filtered = []
    for message in messages:
        identifier = str(message.id or "")
        review_prompt = isinstance(message, SystemMessage) and (
            ":review-required:" in identifier or identifier.endswith(":subtask-review"))
        if review_prompt:
            if not identifier.startswith(current_run + ":"):
                continue
            message = message.model_copy(update={"content": "子任务已收束。最终交付前查询当前子任务并完成审核；"
                "使用受治理的 read_subagent_output 核实结果，只有审核通过结果可以合入。"})
        filtered.append(message)
    messages = filtered

    from .engine import ContextEngine, ContextRecoveryRequired
    from .history import history_service
    control = projected.get("control", {})
    thread = projected.get("thread_data", {})
    originals = list(state.get("messages", []))
    user_id, thread_id = str(thread.get("user_id", "")), str(thread.get("thread_id", ""))
    context = dict(state.get("context_state", {}))
    tools = [convert_to_openai_tool(tool) for tool in runtime.tools.openai_tools(
        allowed=runtime._allowed_tools(control))]
    scope = await history_service.governance_scope(user_id, thread_id, originals,
        **({"own_subtask_id": control["subtask_id"]} if control.get("subtask_id") else {}))
    # Indexing is authoritative for externalization. A failed transaction never
    # grants readiness, and no provider call is made before this has settled.
    saved = await runtime.checkpointer.aget_tuple(config or runtime._config(thread_id)) if runtime.checkpointer else None
    projection = await history_service.project_messages(user_id=user_id, thread_id=thread_id,
        run_id=str(control.get("root_run_id") or control.get("run_id")), messages=history_messages(originals, control),
        checkpoint_id=saved.config.get("configurable", {}).get("checkpoint_id") if saved else None)
    scope.update(source_refs=projection.get("refs", {}),
                 ready_message_ids=list(projection.get("refs", {})) if saved else [])
    scope["reincluded_turn_ids"] = context.get("reincluded_turn_ids", [])
    started = time.monotonic()
    engine = ContextEngine(model=BudgetedContextModel(runtime.model, governance), token_counter=explicit_token_counter(control))
    from dataclasses import replace
    policy = context_policy(control)
    if reserved_input_tokens:
        policy = replace(policy, work_budget=max(1, policy.effective_budget - reserved_input_tokens))
    try:
        view, context = await engine.prepare(messages, tools, context,
            policy=policy, manual=bool(control.get("context_manual") or control.get("context_recovery")),
            history=history_service, scope=scope)
    except ContextRecoveryRequired as exc:
        context = exc.state
        context["recoverable_error"] = context.get("recoverable_error") or str(exc)
        view = []
    context["index_coverage"] = projection.get("coverage", {})
    context["source_refs"] = projection.get("refs", {})
    context["preparation_ms"] = round((time.monotonic() - started) * 1000)
    # A run cumulative allowance remains independent from the per-call input cap.
    result = context.get("last_result", {})
    payload = {
        "event_key": f"context:{control.get('run_id')}:{hashlib.sha256(json.dumps(context.get('last_result', {}), sort_keys=True, default=str).encode()).hexdigest()[:20]}",
        "reason": result.get("reason"), "status": result.get("status"),
        "budget": context.get("budget"), "last_result": context.get("last_result"),
        "recoverable_error": context.get("recoverable_error"), "preparation_ms": context["preparation_ms"]}
    previous = state.get("context_state", {})
    if context.get("recoverable_error"):
        await runtime.events.emit("context.paused", {**payload, "message": "上下文整理已暂停，请重试以继续当前任务。"})
    elif context.get("summary_version", 0) > previous.get("summary_version", 0):
        await runtime.events.emit("context.compressed", {**payload, "message": "上下文摘要与来源已保存。"})
    elif (control.get("context_manual") or result.get("reason") != previous.get("last_result", {}).get("reason")):
        await runtime.events.emit("context.skipped", payload)
    old_branches = {item.get("id", item.get("turn_id")): item.get("status") for item in previous.get("branches", [])}
    for branch in context.get("branches", []):
        if branch.get("status") != old_branches.get(branch.get("id", branch.get("turn_id"))):
            await runtime.events.emit("context.branch.excluded" if branch["status"] == "excluded" else "context.branch.restored",
                {"branch_id": branch.get("id", branch.get("turn_id")), "status": branch["status"],
                 "message": "完整临时支线已移出后续主任务输入。" if branch["status"] == "excluded" else "相关支线已重新纳入上下文。"})
    return {"context_input": view, "context_state": context, "context_memory_update": {},
        "memory": projected.get("memory", {}), "budget_state": runtime._budget_snapshot(governance)}


class BudgetedContextModel:
    """Every auxiliary request consumes the same bounded Run allowance."""
    def __init__(self, model, governance, category="summary", *, keep_model_calls=0):
        self.model, self.governance, self.category = model, governance, category
        self.keep_model_calls = keep_model_calls

    async def ainvoke(self, messages, *, call_identity=None, on_call=None):
        from .budget import TokenMeter, AuxiliaryBudgetExceeded
        budget = self.governance.budget
        meter = TokenMeter(explicit_token_counter({"execution_policy": self.governance.ledger.policy}, self.category)) if self.governance.ledger else TokenMeter()
        try:
            budget.check()
            if budget.iterations + self.keep_model_calls >= budget.max_iterations:
                from app.reliability.errors import BudgetExceeded
                raise BudgetExceeded("iterations", limit=budget.max_iterations, used=budget.iterations + 1)
        except RuntimeError as exc:
            stopped = AuxiliaryBudgetExceeded(str(exc))
            if getattr(exc, "detail", None) is not None:
                stopped.detail = exc.detail
            raise stopped from exc
        budget.iterations += 1
        remaining = budget.max_time_ms / 1000 - (time.monotonic() - budget.started_at)
        deadline = asyncio.timeout(max(0, remaining))
        try:
            async with deadline:
                reservation = None
                model = self.model
                if self.governance.ledger:
                    capability = self.governance.ledger.policy["models"][self.category]
                    if meter.count(messages)["input_tokens"] >= capability["input_budget"]:
                        raise ValueError("Auxiliary request exceeds its model input budget")
                    if callable(getattr(model, "bind", None)):
                        model = model.bind(max_tokens=capability["output_reserve"])
                    try:
                        kwargs = {"keep_model_calls": self.keep_model_calls} if self.keep_model_calls else {}
                        reservation = await self.governance.ledger.reserve(
                            f"aux:{self.governance.invocation_id}:{call_identity or budget.iterations}",
                            estimated_tokens=meter.count(messages)["input_tokens"] + capability["output_reserve"],
                            category=self.category, **kwargs)
                    except RuntimeError:
                        if self.keep_model_calls:
                            budget.iterations -= 1
                        raise
                if reservation:
                    async with self.governance.ledger.execution_timeout(reservation, remaining):
                        if on_call:
                            on_call()
                        response = await model.ainvoke(messages)
                    await self.governance.ledger.settle(reservation, getattr(response, "usage_metadata", None))
                else:
                    if on_call:
                        on_call()
                    response = await model.ainvoke(messages)
        except TimeoutError as exc:
            if deadline.expired():
                from app.reliability.errors import BudgetExceeded
                raise BudgetExceeded("time_ms", limit=budget.max_time_ms,
                    used=(time.monotonic() - budget.started_at) * 1000) from exc
            raise
        actual = (getattr(response, "usage_metadata", None) or {}).get("total_tokens")
        # Unknown provider usage remains unknown in the audit. A conservative
        # reservation still bounds execution instead of granting unlimited calls.
        reserved = TokenMeter().count(messages)["input_tokens"] + TokenMeter().text(str(response.content))
        budget.tokens += int(actual) if actual is not None else reserved
        # Do not throw after a completed call: the engine must first checkpoint
        # that result/coverage. The next call's guard will stop execution.
        return response


def _usage_total(context):
    usage = context.get("usage", {})
    if isinstance(usage, dict):
        usage = usage.values()
    return sum(int(item.get("known_total_tokens", item.get("total_tokens")) or 0) for item in usage if isinstance(item, dict))


def record_answer_usage(context, response, *, elapsed_ms=0):
    from .usage import record_usage, usage_record
    from .budget import TokenMeter
    # Kept in context state so refresh and response failures cannot hide cost.
    result = record_usage(dict(context), usage_record(response, category="answer", elapsed_ms=elapsed_ms))
    result["calibration"] = TokenMeter.calibrated(context.get("calibration", 1),
        context.get("budget", {}).get("input_tokens", 0), (response.usage_metadata or {}).get("input_tokens"))
    return result


def restore_branch_state(context, branch_id, idempotency_key):
    from copy import deepcopy
    result = deepcopy(context)
    mutations = result.setdefault("restore_mutations", {})
    if idempotency_key in mutations:
        if mutations[idempotency_key] != branch_id:
            raise ValueError("Idempotency key belongs to a different branch")
        return result
    branch = next((item for item in result.get("branches", []) if item.get("id", item.get("turn_id")) == branch_id), None)
    if branch is None:
        raise ValueError("Context branch not found")
    branch.update(status="restored", reason="user_reincluded")
    result["reincluded_turn_ids"] = list(dict.fromkeys([*result.get("reincluded_turn_ids", []), branch["turn_id"]]))
    mutations[idempotency_key] = branch_id
    # Old task records must never continue hiding a source the user restored.
    if set(branch.get("message_ids", [])) & set(result.get("covered_message_ids", [])):
        result.update(covered_message_ids=[], source_hashes={})
        result.pop("summary", None)
    return result


def history_messages(messages, control):
    if not control.get("subtask_id"):
        return messages
    return [message.model_copy(update={"additional_kwargs": {**message.additional_kwargs,
        "subtask_id": control["subtask_id"], "review_status": "pending"}})
        for message in messages]

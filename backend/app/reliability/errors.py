"""Safe, versioned errors shared by local tools and MCP peers."""
from typing import Literal

import httpx
from openai import APIConnectionError, APIStatusError
from pydantic import BaseModel, Field, ValidationError


class ErrorDetail(BaseModel):
    version: int = 1
    code: str
    message: str
    category: Literal["validation", "business", "permission", "transient", "contract", "unknown_outcome", "internal"]
    next_action: Literal["correct_arguments", "wait", "stop", "reconcile"] = "stop"
    retryable: bool = False
    field_issues: list[dict] = Field(default_factory=list)
    retry_after_ms: int | None = None
    operation_id: str | None = None
    attempt: int = 0
    outcome: Literal["not_started", "succeeded", "failed", "unknown"] = "failed"
    budget: dict[str, str | int | float] | None = None


def detail_for(code: str, *, operation_id=None, retry_after_ms=None) -> ErrorDetail:
    category, action, retryable, outcome, message = {
        "invalid_arguments": ("validation", "correct_arguments", False, "not_started", "Tool arguments failed validation"),
        "invalid_json": ("validation", "correct_arguments", False, "not_started", "Tool arguments must be a JSON object"),
        "not_found": ("business", "stop", False, "failed", "Requested business object is unavailable"),
        "business_conflict": ("business", "stop", False, "failed", "The operation conflicts with current business state"),
        "unknown_result": ("unknown_outcome", "reconcile", False, "unknown", "Execution outcome needs reconciliation before retry"),
        "contract_incompatible": ("contract", "stop", False, "failed", "Tool contract is incompatible"),
        "timeout": ("transient", "wait", True, "unknown", "Tool execution timed out"),
        "service_unavailable": ("transient", "wait", True, "unknown", "Tool service is unavailable"),
        "rate_limited": ("transient", "wait", True, "not_started", "Service request limit reached"),
        "circuit_open": ("transient", "wait", True, "not_started", "Dependency circuit is open"),
        "service_guard_unavailable": ("internal", "stop", False, "not_started", "Distributed service protection is unavailable"),
        "retry_exhausted": ("transient", "stop", False, "unknown", "Transport attempt budget exhausted"),
        "budget_exhausted": ("internal", "stop", False, "not_started", "Execution time budget exhausted"),
        "argument_corrections_exhausted": ("validation", "stop", False, "not_started", "Tool argument correction limit reached"),
        "invalid_tool_call": ("validation", "stop", False, "not_started", "Tool call identifiers cannot be paired safely"),
    }.get(code, ("internal", "stop", False, "failed", "Tool execution failed"))
    if code in {"forbidden", "unauthorized", "approval_required", "approval_expired", "inactive_run", "operation_conflict"}:
        category, action, retryable, outcome, message = "permission", "stop", False, "not_started", "Operation is not authorized in the current scope"
    return ErrorDetail(code=code, message=message, category=category, next_action=action,
        retryable=retryable, outcome=outcome, operation_id=operation_id, retry_after_ms=retry_after_ms)


class ReliabilityError(RuntimeError):
    def __init__(self, code: str, *, retry_after_ms=None):
        self.detail = detail_for(code, retry_after_ms=retry_after_ms)
        self.code = code
        super().__init__(self.detail.message)


class BudgetExceeded(ReliabilityError):
    """A known local budget stop; not a provider failure or unknown write result."""

    def __init__(self, dimension: str, *, limit: int | float, used: int | float):
        self.code = dimension + "_budget_exhausted"
        label = {"steps": "执行步骤", "iterations": "模型迭代", "tool_calls": "工具调用",
                 "time_ms": "执行时间", "tokens": "Token", "cost": "费用"}[dimension]
        self.detail = ErrorDetail(code=self.code, category="business", next_action="stop",
            message=f"任务已达到{label}预算上限（max_{dimension}），本次任务已停止。",
            budget={"dimension": dimension, "limit": limit, "used": used})
        RuntimeError.__init__(self, self.detail.message)


def validation_detail(exc: ValidationError | None = None, *, invalid_json=False) -> ErrorDetail:
    detail = detail_for("invalid_json" if invalid_json else "invalid_arguments")
    if exc:
        detail.field_issues = [{"path": [str(p) for p in item["loc"]], "type": item["type"],
            "constraints": {k: v for k, v in (item.get("ctx") or {}).items()
                if k in {"ge", "gt", "le", "lt", "min_length", "max_length", "pattern", "expected"}
                and isinstance(v, (str, int, float))}}
            for item in exc.errors(include_input=False, include_url=False)[:20]]
    return detail


def classify(exc: BaseException) -> ErrorDetail:
    if isinstance(exc, ReliabilityError):
        return exc.detail.model_copy(deep=True)
    supplied = getattr(exc, "detail", None)
    if isinstance(supplied, ErrorDetail):
        return supplied.model_copy(deep=True)
    if isinstance(exc, ValidationError):
        return validation_detail(exc)
    if isinstance(exc, (httpx.HTTPStatusError, APIStatusError)):
        status = exc.response.status_code
        if status in {401, 403}:
            return detail_for("unauthorized" if status == 401 else "forbidden")
        if status == 429:
            return detail_for("rate_limited")
        if status in {502, 503, 504}:
            return detail_for("service_unavailable")
        return detail_for("http_error")
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return detail_for("timeout")
    if isinstance(exc, (ConnectionError, httpx.NetworkError, httpx.RemoteProtocolError, APIConnectionError)):
        return detail_for("service_unavailable")
    if isinstance(exc, PermissionError):
        return detail_for("forbidden")
    code = getattr(exc, "code", None)
    if code:
        return detail_for(code)
    if isinstance(exc, BaseExceptionGroup):
        children = [classify(child) for child in exc.exceptions]
        if children and all(child.retryable for child in children):
            return children[0]
    return detail_for("internal_error")

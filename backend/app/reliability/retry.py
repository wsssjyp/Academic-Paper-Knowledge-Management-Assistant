"""Bounded retry policy with a shared deadline and explicit attempt ownership."""
import asyncio
import random
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

from .errors import ReliabilityError, classify


@dataclass
class CallScope:
    deadline: float
    attempts: int = 0
    on_attempt: Any = None
    on_retry: Any = None


_scope: ContextVar[CallScope | None] = ContextVar("tool_call_scope", default=None)


@contextmanager
def call_scope(seconds: float, *, attempts=0, on_attempt=None, on_retry=None, new_call=False):
    parent = _scope.get()
    deadline = time.monotonic() + max(0, seconds)
    if parent:
        deadline = min(parent.deadline, deadline)
    scope = parent if parent and not new_call else CallScope(deadline, attempts, on_attempt, on_retry)
    token = _scope.set(scope)
    try:
        yield scope
    finally:
        _scope.reset(token)


def remaining(default=30.0) -> float:
    scope = _scope.get()
    value = scope.deadline - time.monotonic() if scope else default
    if value <= 0:
        raise ReliabilityError("budget_exhausted")
    return value


async def record_attempt():
    scope = _scope.get()
    if scope:
        scope.attempts += 1
        if scope.on_attempt:
            await scope.on_attempt(scope.attempts)


def attempts_used() -> int:
    scope = _scope.get()
    return scope.attempts if scope else 0


def retry_after(value: str | None, *, now: datetime | None = None) -> float:
    if not value:
        return 0.0
    try:
        seconds = float(value)
        return max(0.0, seconds) if seconds < float("inf") else 0.0
    except (ValueError, OverflowError):
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            return max(0.0, (date - (now or datetime.now(timezone.utc))).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return 0.0


async def wait_retry(exc: BaseException, index: int, *, sleep=None, uniform=None):
    detail = classify(exc)
    headers = getattr(getattr(exc, "response", None), "headers", {})
    delay = max((uniform or random.uniform)(0, min(2.0, .25 * 2 ** index)),
        retry_after(headers.get("Retry-After")), (detail.retry_after_ms or 0) / 1000)
    if delay >= remaining():
        raise ReliabilityError("budget_exhausted")
    scope = _scope.get()
    if scope and scope.on_retry:
        await scope.on_retry({"attempt": index + 2, "delay_seconds": delay,
            "error_detail": detail.model_dump(mode="json")})
    await (sleep or asyncio.sleep)(delay)
    return delay

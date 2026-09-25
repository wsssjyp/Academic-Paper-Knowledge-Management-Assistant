"""Execution environment boundary for future sandbox runtimes."""

from __future__ import annotations

from typing import Protocol


class ExecutionEnvironment(Protocol):
    """Interface reserved for sandboxed code execution."""

    name: str

    async def execute(self, command: str, *, timeout_seconds: float) -> dict: ...


class DisabledExecutionEnvironment:
    """Default environment that rejects all execution requests."""

    name = "disabled"

    async def execute(self, command: str, *, timeout_seconds: float) -> dict:
        raise RuntimeError("code execution is disabled in this deployment")


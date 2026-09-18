"""Base contracts for Agent tools."""

from __future__ import annotations

from abc import ABC, abstractmethod
from enum import StrEnum
from typing import Any, ClassVar, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field


class ToolRiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class RecoveryStrategy(StrEnum):
    RETRY = "RETRY"
    RECONCILE = "RECONCILE"
    MANUAL = "MANUAL"


class IdempotencyStrategy(StrEnum):
    NONE = "NONE"
    ACTION_ID = "ACTION_ID"
    CALLER_KEY = "CALLER_KEY"


class RateLimit(BaseModel):
    """Structured rate limit metadata used by a future gateway limiter."""

    window_seconds: int = Field(gt=0)
    max_calls: int = Field(gt=0)
    scope: str = "tool"


class ToolMetadata(BaseModel):
    """Code-defined metadata for one tool."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str
    description: str
    args_model: type[BaseModel] = Field(exclude=True)
    read_only: bool
    side_effect: bool
    risk_level: ToolRiskLevel = ToolRiskLevel.LOW
    requires_approval: bool = False
    idempotency_strategy: IdempotencyStrategy = IdempotencyStrategy.NONE
    recovery_strategy: RecoveryStrategy = RecoveryStrategy.RETRY
    timeout_ms: int = Field(default=30_000, gt=0)
    max_retries: int = Field(default=0, ge=0)
    rate_limit: RateLimit | None = None
    allowed_scopes: list[str] = Field(default_factory=lambda: ["local"])
    evidence_supported: bool = False
    cost_estimate: float = Field(default=0.0, ge=0.0)
    version: str = "1"

    @property
    def parameters_schema(self) -> dict[str, Any]:
        """Generate the JSON Schema exposed to an LLM."""
        return self.args_model.model_json_schema()


class ToolResult(BaseModel):
    """Successful output returned by a tool before persistence."""

    data: Any = Field(default_factory=dict)
    summary: str = ""
    usage: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ToolError(Exception):
    """Base class for controlled tool failures."""

    code = "TOOL_EXECUTION_ERROR"

    def __init__(
        self,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}
        self.retryable = retryable


class ToolNotFoundError(ToolError):
    code = "TOOL_NOT_FOUND"


class ToolValidationError(ToolError):
    code = "INPUT_INVALID"


class ToolPermissionError(ToolError):
    code = "PERMISSION_DENIED"


class ToolRateLimitError(ToolError):
    code = "RATE_LIMIT_EXCEEDED"

    def __init__(
        self,
        message: str = "tool rate limit exceeded",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, details=details, retryable=True)


class ToolTimeoutError(ToolError):
    code = "TOOL_TIMEOUT"

    def __init__(
        self,
        message: str = "tool execution timed out",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, details=details, retryable=True)


class ToolExecutionError(ToolError):
    code = "TOOL_EXECUTION_ERROR"


ArgsT = TypeVar("ArgsT", bound=BaseModel)


class BaseTool(ABC, Generic[ArgsT]):
    """Base class for all tools."""

    metadata: ClassVar[ToolMetadata]

    @abstractmethod
    async def execute(self, args: ArgsT) -> ToolResult:
        """Execute validated arguments and return structured output."""

    def validate_args(self, payload: dict[str, Any] | BaseModel) -> ArgsT:
        """Validate a payload against the tool's Pydantic args model."""
        try:
            if isinstance(payload, self.metadata.args_model):
                return payload  # type: ignore[return-value]
            return self.metadata.args_model.model_validate(payload)  # type: ignore[return-value]
        except Exception as exc:
            from pydantic import ValidationError

            if isinstance(exc, ValidationError):
                raise ToolValidationError(
                    "tool arguments are invalid",
                    details={"errors": exc.errors()},
                ) from exc
            raise

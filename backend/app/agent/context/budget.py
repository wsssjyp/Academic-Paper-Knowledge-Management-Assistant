"""One-call input budgeting, independent of cumulative Run token limits."""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
from typing import Any, Callable


class AuxiliaryBudgetExceeded(RuntimeError):
    """A request rejected before reaching the model, preserving prepared state."""
    provider_called = False


@dataclass(frozen=True)
class ContextPolicy:
    work_budget: int = 64_000
    model_window: int | None = None
    output_reserve: int = 8_192
    trigger_ratio: float = .75
    target_ratio: float = .5
    min_turn_interval: int = 4
    min_reduction: float = .2
    max_batches: int = 3
    branch_similarity: float = .35
    branch_confidence: float = .9
    tool_externalize_min_tokens: int = 2_000

    def __post_init__(self):
        if self.work_budget < 1 or self.output_reserve < 0:
            raise ValueError("Input budget must be positive and output reserve non-negative")
        if self.model_window is not None and self.model_window <= self.output_reserve:
            raise ValueError("Model window must exceed output reserve")
        if not 0 < self.target_ratio < self.trigger_ratio <= 1:
            raise ValueError("Invalid context watermarks")
        if not 0 <= self.min_reduction < 1 or self.min_turn_interval < 0 or not 1 <= self.max_batches <= 3:
            raise ValueError("Invalid compression limits")
        if not 0 <= self.branch_similarity <= 1 or not 0 <= self.branch_confidence <= 1:
            raise ValueError("Invalid branch thresholds")

    @property
    def effective_budget(self) -> int:
        return min(self.work_budget, self.model_window - self.output_reserve) if self.model_window else self.work_budget


def stable_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def tool_schema(tool: Any) -> dict:
    """Use the exact normalized schemas sent to the provider, in stable order."""
    if isinstance(tool, dict):
        return tool
    from langchain_core.utils.function_calling import convert_to_openai_tool
    return convert_to_openai_tool(tool)


class TokenMeter:
    """Explicit matching tokenizer or a conservative UTF-8 byte upper estimate.

    No tokenizer/window is inferred from a provider's model name. A supplied
    counter takes the serialized input string. Provider usage can only increase
    the safety factor; it never turns an estimate into an exact measurement.
    """
    def __init__(self, counter: Callable[[str], int] | None = None, calibration: float = 1):
        self.counter = counter
        self.calibration = max(1., float(calibration or 1))

    def text(self, text: str) -> int:
        raw = self.counter(text) if self.counter else len(text.encode("utf-8"))
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
            raise ValueError("Tokenizer returned an invalid count")
        return math.ceil(raw * self.calibration)

    def count(self, messages: list, tools: list | None = None) -> dict:
        # Include protocol framing, tool call arguments/IDs, and schemas.
        total = 3
        for message in messages:
            value = {"role": getattr(message, "type", "unknown"), "content": message.content}
            for key in ("tool_calls", "tool_call_id", "name"):
                item = getattr(message, key, None)
                if item:
                    value[key] = item
            total += 12 + self.text(stable_json(value))
        schemas = sorted((tool_schema(item) for item in tools or []), key=stable_json)
        if schemas:
            total += 12 + self.text(stable_json(schemas))
        return {"input_tokens": total, "estimated": self.counter is None,
                "method": "utf8_upper_estimate" if self.counter is None else "configured_tokenizer",
                "calibration": self.calibration}

    @staticmethod
    def calibrated(previous: float, estimated_input: int, actual_input: int | None) -> float:
        if actual_input is None or estimated_input <= 0:
            return max(1., previous)
        return max(1., previous, actual_input / estimated_input * 1.1)

"""Resolve step argument references to prior tool result values."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any


STEP_REFERENCE_PREFIX = "$steps."
_REFERENCE_PATTERN = re.compile(
    r"^\$steps\.(?P<step_id>[A-Za-z0-9_-]+)\.(?P<path>.+)$"
)
_PATH_TOKEN_PATTERN = re.compile(r"([^.\[\]]+)|\[(\d+)\]")


class StepReferenceError(ValueError):
    """Raised when a step reference cannot be resolved."""


def is_step_reference(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(STEP_REFERENCE_PREFIX)


def parse_step_reference(value: str) -> tuple[str, list[str | int]]:
    match = _REFERENCE_PATTERN.fullmatch(value)
    if match is None:
        raise StepReferenceError(f"invalid step reference: {value}")
    path: list[str | int] = []
    for name, index in _PATH_TOKEN_PATTERN.findall(match.group("path")):
        path.append(int(index) if index else name)
    if not path:
        raise StepReferenceError(f"step reference has no value path: {value}")
    return match.group("step_id"), path


def resolve_step_reference(
    value: str,
    step_results: Mapping[str, Any],
) -> Any:
    step_id, path = parse_step_reference(value)
    if step_id not in step_results:
        raise StepReferenceError(
            f"step reference source is unavailable: {step_id}"
        )
    current = step_results[step_id]
    for token in path:
        if isinstance(token, int):
            if not isinstance(current, (list, tuple)) or token >= len(current):
                raise StepReferenceError(
                    f"step reference index does not exist: {value}"
                )
            current = current[token]
            continue
        if not isinstance(current, Mapping) or token not in current:
            raise StepReferenceError(
                f"step reference field does not exist: {value}"
            )
        current = current[token]
    return current


def resolve_arguments(
    value: Any,
    step_results: Mapping[str, Any],
) -> Any:
    if isinstance(value, str):
        if is_step_reference(value):
            return resolve_step_reference(value, step_results)
        return value
    if isinstance(value, Mapping):
        return {
            key: resolve_arguments(item, step_results)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [resolve_arguments(item, step_results) for item in value]
    return value

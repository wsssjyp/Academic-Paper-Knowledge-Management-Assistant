"""Project-maintained skills pinned as self-contained, immutable JSON snapshots.

Skills supply methods, never capabilities. Runtime authorization remains authoritative.
Reading a pinned release deliberately performs no source, database or sandbox access.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path, PurePosixPath
from typing import Any


BUILTIN_ROOT = Path(__file__).parent / "managed_builtin"
VERSION = "1.0.0"
_DESCRIPTIONS = {
    "paper-evidence": "查找内部论文和项目材料，阅读并整理可追溯证据及资料缺口。",
    "academic-writing": "根据已审核主张、结构和证据撰写独立候选稿或补丁。",
    "experiment-design": "设计研究假设、对照、消融和评价方案，提供用户执行步骤。",
    "result-interpretation": "解释已有实验数据与统计局限，提供待验证项和用户运行代码。",
}
ROLE_SKILLS = {
    "researcher": ("paper-evidence",),
    "writer": ("academic-writing",),
    "experimenter": ("experiment-design", "result-interpretation"),
}
_PIN_KEYS = {"namespace", "name", "version", "sha256", "files"}
_FILES = frozenset({"SKILL.md", "references/handoff.md"})


def skill_catalog() -> list[dict[str, Any]]:
    """Return discovery metadata without loading skill bodies."""
    return [
        {"name": name, "version": VERSION, "description": description,
         "roles": [role for role, allowed in ROLE_SKILLS.items() if name in allowed]}
        for name, description in _DESCRIPTIONS.items()
    ]


def _valid_path(path: str) -> None:
    if (not isinstance(path, str) or not path or "\\" in path or ":" in path
            or "\x00" in path or PurePosixPath(path).is_absolute()
            or any(part in {"", ".", ".."} for part in path.split("/"))):
        raise ValueError("Invalid managed skill path")
    if path not in _FILES:
        raise ValueError("File is outside the managed skill release")


def _hash(pin: dict[str, Any]) -> str:
    payload = {key: pin[key] for key in ("namespace", "name", "version", "files")}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def _validate_pin(pin: dict[str, Any]) -> None:
    if not isinstance(pin, dict) or set(pin) != _PIN_KEYS:
        raise ValueError("Invalid managed skill snapshot")
    if (pin["namespace"] != "managed" or not isinstance(pin["name"], str)
            or pin["name"] not in _DESCRIPTIONS
            or not isinstance(pin["version"], str) or not pin["version"]
            or not isinstance(pin["sha256"], str)):
        raise ValueError("Invalid managed skill identity")
    files = pin["files"]
    if not isinstance(files, dict) or set(files) != _FILES:
        raise ValueError("Incomplete managed skill snapshot")
    for path, content in files.items():
        _valid_path(path)
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Invalid managed skill content")
    if not hmac.compare_digest(pin["sha256"], _hash(pin)):
        raise ValueError("Managed skill snapshot hash mismatch")


def validate_skill_pins(role: str, pins: list[dict[str, Any]]) -> None:
    """Validate recovered snapshots without consulting the current release files."""
    if role not in ROLE_SKILLS:
        raise ValueError("Unknown specialist role")
    if not isinstance(pins, list) or not pins:
        raise ValueError("At least one managed skill must be pinned")
    seen: set[str] = set()
    for pin in pins:
        _validate_pin(pin)
        name = pin["name"]
        if name not in ROLE_SKILLS[role] or name in seen:
            raise ValueError("Skill is not allowed for role or is duplicated")
        seen.add(name)


def _read_release(path: Path) -> str:
    if path.is_symlink() or not path.resolve().is_relative_to(BUILTIN_ROOT.resolve()):
        raise ValueError("Invalid managed release path")
    return path.read_text(encoding="utf-8")


def pin_skills(role: str, names: list[str]) -> list[dict[str, Any]]:
    """Copy selected releases, including shared references, into durable task data."""
    if role not in ROLE_SKILLS or not isinstance(names, list) or not names:
        raise ValueError("A known role and nonempty skill selection are required")
    if any(not isinstance(name, str) or name not in ROLE_SKILLS[role] for name in names):
        raise ValueError("Skill is not allowed for role")
    if len(set(names)) != len(names):
        raise ValueError("Duplicate skill selection")
    pins = []
    for name in names:
        pin = {
            "namespace": "managed", "name": name, "version": VERSION,
            "files": {
                "SKILL.md": _read_release(BUILTIN_ROOT / name / "SKILL.md"),
                "references/handoff.md": _read_release(BUILTIN_ROOT / "shared" / "handoff.md"),
            },
        }
        pin["sha256"] = _hash(pin)
        pins.append(pin)
    validate_skill_pins(role, pins)
    return pins


def read_pinned_skill(pins: list[dict[str, Any]], name: str,
                      path: str = "SKILL.md") -> dict[str, Any]:
    """Read exactly one file from the task's pinned snapshot; never reload source."""
    _valid_path(path)
    if not isinstance(pins, list) or not pins:
        raise ValueError("No managed skills pinned")
    selected = []
    seen: set[str] = set()
    for pin in pins:
        _validate_pin(pin)
        if pin["name"] in seen:
            raise ValueError("Duplicate pinned skill")
        seen.add(pin["name"])
        if pin["name"] == name:
            selected.append(pin)
    if len(selected) != 1:
        raise ValueError("Skill is not pinned for this task")
    pin = selected[0]
    return {"name": name, "path": path, "content": pin["files"][path],
            "version": pin["version"], "sha256": pin["sha256"]}

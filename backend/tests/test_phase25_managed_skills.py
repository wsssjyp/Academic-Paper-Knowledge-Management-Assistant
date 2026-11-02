"""Offline boundaries for versioned specialist methods, independent of sandbox."""
from copy import deepcopy
import json
import shutil

import pytest

from app.agent.skills import managed


def test_catalog_has_role_specific_four_skills():
    catalog = managed.skill_catalog()
    assert {row["name"] for row in catalog} == {
        "paper-evidence", "academic-writing", "experiment-design", "result-interpretation"
    }
    assert all(row["version"] == "1.1.0" and row["description"] for row in catalog)
    assert next(row for row in catalog if row["name"] == "academic-writing")["roles"] == ["writer"]


@pytest.mark.parametrize("role,names", [
    ("researcher", ["academic-writing"]), ("writer", ["paper-evidence"]),
    ("experimenter", ["academic-writing"]), ("unknown", ["paper-evidence"]),
    ("researcher", []), ("researcher", ["paper-evidence", "paper-evidence"]),
    ("researcher", ["../paper-evidence"]),
])
def test_pinning_rejects_wrong_role_and_invalid_selection(role, names):
    with pytest.raises(ValueError):
        managed.pin_skills(role, names)


def test_snapshots_can_be_used_without_sandbox_or_source(monkeypatch, tmp_path):
    pins = managed.pin_skills("researcher", ["paper-evidence"])
    restored = json.loads(json.dumps(pins, ensure_ascii=False))
    monkeypatch.setattr(managed, "BUILTIN_ROOT", tmp_path / "missing")
    managed.validate_skill_pins("researcher", restored)
    result = managed.read_pinned_skill(restored, "paper-evidence")
    assert result["version"] == "1.1.0"
    assert "仅面向" in result["content"]
    assert "handoff" not in result  # No eager second file in read response.
    shared = managed.read_pinned_skill(restored, "paper-evidence", "references/handoff.md")
    assert "needs_input" in shared["content"]
    with pytest.raises(ValueError):
        managed.validate_skill_pins("writer", restored)


def test_pin_source_change_does_not_change_existing_snapshot(monkeypatch, tmp_path):
    root = tmp_path / "managed"
    shutil.copytree(managed.BUILTIN_ROOT, root)
    monkeypatch.setattr(managed, "BUILTIN_ROOT", root)
    pins = managed.pin_skills("writer", ["academic-writing"])
    original = managed.read_pinned_skill(pins, "academic-writing")
    (root / "academic-writing" / "SKILL.md").write_text("new release content", encoding="utf-8")
    assert managed.read_pinned_skill(pins, "academic-writing") == original
    assert managed.pin_skills("writer", ["academic-writing"])[0]["sha256"] != pins[0]["sha256"]


@pytest.mark.parametrize("change", ["body", "version", "missing", "hash", "namespace", "name"])
def test_tampered_snapshots_are_rejected(change):
    pins = deepcopy(managed.pin_skills("researcher", ["paper-evidence"]))
    if change == "body":
        pins[0]["files"]["SKILL.md"] += "modified"
    elif change == "missing":
        del pins[0]["files"]["references/handoff.md"]
    else:
        key = "sha256" if change == "hash" else change
        pins[0][key] = "tampered"
    with pytest.raises(ValueError):
        managed.validate_skill_pins("researcher", pins)
    with pytest.raises(ValueError):
        managed.read_pinned_skill(pins, "paper-evidence")


@pytest.mark.parametrize("path", ["../SKILL.md", "/SKILL.md", "C:/SKILL.md", "references/../SKILL.md",
    "references\\handoff.md", "./SKILL.md", "references//handoff.md", "other.md", "SKILL.md\x00"])
def test_read_rejects_path_escape_and_unpinned_files(path):
    pins = managed.pin_skills("researcher", ["paper-evidence"])
    with pytest.raises(ValueError):
        managed.read_pinned_skill(pins, "paper-evidence", path)


def test_reader_rejects_unselected_skill_and_duplicate_pins():
    pins = managed.pin_skills("experimenter", ["experiment-design", "result-interpretation"])
    with pytest.raises(ValueError):
        managed.read_pinned_skill(pins, "academic-writing")
    with pytest.raises(ValueError):
        managed.read_pinned_skill([pins[0], pins[0]], "experiment-design")


def test_skills_state_actual_permission_boundaries():
    reader = managed.pin_skills("researcher", ["paper-evidence"])[0]["files"]["SKILL.md"]
    writer = managed.pin_skills("writer", ["academic-writing"])[0]["files"]["SKILL.md"]
    experiments = managed.pin_skills("experimenter", ["experiment-design", "result-interpretation"])
    assert "无外部检索权限" in reader
    assert "不修改公共文件" in writer and "不运行编译命令" in writer
    assert all("不执行代码" in pin["files"]["SKILL.md"] or "不能执行代码" in pin["files"]["SKILL.md"] for pin in experiments)

"""Conservative, complete-turn side-topic projections with versioned decisions."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import inspect
import json
import re
import time
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from .budget import stable_json
from .usage import record_usage, usage_record


@dataclass
class Turn:
    id: str
    messages: list
    complete: bool

    @property
    def ids(self):
        return [str(message.id) for message in self.messages]

    @property
    def text(self):
        return "\n".join(str(message.content) for message in self.messages)


def split_turns(messages: list) -> tuple[list, list[Turn]]:
    systems, groups, current = [], [], []
    for message in messages:
        if isinstance(message, SystemMessage):
            systems.append(message)
            continue
        if isinstance(message, HumanMessage) and current:
            groups.append(current)
            current = []
        current.append(message)
    if current:
        groups.append(current)
    turns = []
    for group in groups:
        pending, malformed = set(), False
        for message in group:
            if isinstance(message, AIMessage):
                for call in message.tool_calls:
                    identifier = call.get("id")
                    if not identifier or identifier in pending:
                        malformed = True
                    else:
                        pending.add(identifier)
            if isinstance(message, ToolMessage):
                if message.tool_call_id not in pending:
                    malformed = True
                pending.discard(message.tool_call_id)
        final = group[-1]
        complete = (isinstance(group[0], HumanMessage) and isinstance(final, AIMessage)
                    and not final.tool_calls and not pending and not malformed)
        turns.append(Turn(str(group[0].id or ""), group, complete))
    return systems, turns


_PROTECTED = re.compile(
    r"必须|不得|不许|不要|不能|禁止|仅限|只允许|约束|更正|纠正|记错|改为|不是|并非|"
    r"主任务|论文|实验|数据集|引用|待办|授权|继续执行|忘记|遗忘|"
    r"\b(?:must|never|constraint|correct(?:ion)?|instead|do not|don't|forget|not|pending|authorize)\b", re.I)


def protected_turn(turn: Turn) -> bool:
    # Protect the entire mixed turn, not just a suspicious sentence.
    return any(_PROTECTED.search(str(message.content)) for message in turn.messages if isinstance(message, HumanMessage))


def lexical_similarity(anchor: str, text: str) -> float:
    def units(value):
        value = value.lower()
        terms = set(re.findall(r"[a-z0-9_]+", value))
        chinese = "".join(re.findall(r"[\u3400-\u9fff]", value))
        terms.update(chinese[i:i + 2] for i in range(max(0, len(chinese) - 1)))
        return terms
    left, right = units(anchor), units(text)
    if not left or not right:
        return 1. if anchor == text else 0.
    return len(left & right) / max(1, min(len(left), len(right)))


async def _call(callback, *args):
    value = callback(*args)
    return await value if inspect.isawaitable(value) else value


async def project_branches(turns: list[Turn], state: dict, *, policy, classifier=None,
                           similarity=None, scope: dict | None = None) -> dict:
    result, scope = deepcopy(state), scope or {}
    if not turns:
        return result
    anchor = result.setdefault("main_task", {"goal": str(turns[0].messages[0].content),
        "source_turn_id": turns[0].id, "version": 1, "progress": []})
    cache = result.setdefault("classifications", {})
    branches = result.setdefault("branches", [])
    forced = set(scope.get("reincluded_turn_ids", []))
    score = similarity or lexical_similarity
    current = turns[-1]
    current_text = str(current.messages[0].content)
    if (re.match(r"\s*(?:换个任务|新任务[：:]|接下来改做|switch tasks?\b|new task[：:])", current_text, re.I)
            and f"switch:{current.id}" not in cache):
        anchor.update(goal=current_text, source_turn_id=current.id, version=anchor["version"] + 1, progress=[])
        cache[f"switch:{current.id}"] = {"version": anchor["version"]}
    by_id = {turn.id: turn for turn in turns}
    for entry in branches:
        if entry.get("status") != "excluded":
            continue
        turn = by_id.get(entry["turn_id"])
        if entry["turn_id"] in forced or (turn and await _call(score, turn.text, current_text) >= policy.branch_similarity):
            entry["status"] = "restored"
            entry["reason"] = "user_reincluded" if entry["turn_id"] in forced else "follow_up_match"
    # A classifier is required to remove a turn. Similarity alone is never enough.
    if classifier is None:
        return result
    recent = list(anchor.get("progress", []))[-2:]
    for turn in turns[:-1]:
        if (not turn.complete or turn.id == turns[0].id or not turn.id or protected_turn(turn)
                or f"switch:{turn.id}" in cache):
            continue
        if any(entry["turn_id"] == turn.id for entry in branches):
            continue
        text = str(turn.messages[0].content)
        similarities = [await _call(score, anchor["goal"], text)]
        for item in recent:
            similarities.append(await _call(score, item, text))
        relevance = max(similarities)
        if relevance >= policy.branch_similarity:
            continue
        # Progress changes every new turn; classification identity depends only
        # on immutable source content and the versioned main-task anchor.
        digest = hashlib.sha256(stable_json({"text": turn.text,
            "anchor": {"goal": anchor["goal"], "version": anchor["version"]}}).encode()).hexdigest()
        key = f"{turn.id}:{anchor['version']}:{digest}"
        classification = cache.get(key)
        if classification is None:
            started = time.monotonic()
            budget_exhausted = False
            payload = {"main_task": anchor, "recent_main_turns": recent, "turn_id": turn.id,
                       "turn": [{"role": message.type, "content": message.content} for message in turn.messages],
                       "allowed_labels": ["main_task", "constraint_correction", "task_switch", "temporary_branch", "uncertain"]}
            try:
                response = await _call(classifier, payload)
                classification = response if isinstance(response, dict) else json.loads(response.content)
                if (classification.get("label") not in payload["allowed_labels"]
                        or isinstance(classification.get("confidence"), bool)
                        or not isinstance(classification.get("confidence"), (float, int))
                        or not 0 <= classification["confidence"] <= 1):
                    raise ValueError("Invalid branch classification")
            except Exception as exc:
                if getattr(getattr(exc, "detail", None), "budget", None) is not None:
                    exc.context_state = record_usage(result, usage_record(None, category="branch_classification",
                        calls=0 if getattr(exc, "provider_called", True) is False else 1,
                        elapsed_ms=(time.monotonic() - started) * 1000))
                    raise
                classification = {"label": "uncertain", "confidence": 0, "reason": "classification_failed"}
                response = None
                budget_exhausted = getattr(exc, "provider_called", True) is False
            result = record_usage(result, usage_record(response, category="branch_classification",
                calls=0 if budget_exhausted else 1,
                elapsed_ms=(time.monotonic() - started) * 1000))
            # record_usage returns a copy; refresh references after it.
            anchor, cache, branches = result["main_task"], result["classifications"], result["branches"]
            cache[key] = classification
            if budget_exhausted:
                break
        if classification["confidence"] < policy.branch_confidence:
            continue
        if classification["label"] == "task_switch":
            anchor.update(goal=text, source_turn_id=turn.id, version=anchor["version"] + 1, progress=[])
            cache[f"switch:{turn.id}"] = {"version": anchor["version"]}
        elif classification["label"] == "temporary_branch" and all(
            classification.get(flag) is False for flag in ("contains_constraints", "pending_operations", "mixed")
        ):
            refs = scope.get("source_refs", {})
            branches.append({"id": turn.id, "title": text[:80], "turn_id": turn.id,
                "message_ids": turn.ids, "references": [refs[identifier] for identifier in turn.ids if refs.get(identifier)],
                "status": "excluded",
                "main_task_version": anchor["version"], "classification": classification,
                "similarity": relevance, "reason": "completed_temporary_branch"})
    excluded = {entry["turn_id"] for entry in branches if entry.get("status") == "excluded"}
    main_progress = []
    for turn in turns:
        if not turn.complete or turn.id in excluded:
            continue
        text = str(turn.messages[0].content)
        known_main = any(key.startswith(f"{turn.id}:{anchor['version']}:")
                         and value.get("label") in {"main_task", "constraint_correction"}
                         for key, value in cache.items())
        if known_main or await _call(score, anchor["goal"], text) >= policy.branch_similarity:
            main_progress.append(text)
    anchor["progress"] = main_progress[-2:]
    return result

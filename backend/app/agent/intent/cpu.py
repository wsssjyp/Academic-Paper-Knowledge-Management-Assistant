"""Domain and intent classification for short, self-contained requests."""
from __future__ import annotations

from collections import Counter
from functools import lru_cache
import logging
import math
from pathlib import Path
import re
from typing import Literal
import unicodedata

from pydantic import FiniteFloat, model_validator

from app.agent.intent.contracts import (
    CONTRACTS, IntentDecision, IntentTask, StrictModel, explicit_restrictions,
)


INTENT_DOMAINS = {
    intent: {"researcher": "research", "writer": "writing", "experimenter": "experiment"}.get(role)
    or ("execution" if intent in {"workspace_analyze", "compile_document"} else "conversation")
    for intent, (_, role, _) in CONTRACTS.items()
}
MAX_CLASSIFIER_CHARS = 200
DOMAIN_THRESHOLD = 0.55
INTENT_THRESHOLD = 0.50
MARGIN_THRESHOLD = 0.12

_SMALL_TALK = frozenset({
    "你好", "您好", "嗨", "哈喽", "早上好", "下午好", "晚上好", "晚安",
    "谢谢", "谢谢你", "多谢", "再见", "拜拜",
    "hi", "hello", "hey", "good morning", "good afternoon", "good evening", "good night",
    "thanks", "thank you", "goodbye", "bye",
})
_FIXED_READ = re.compile(r"(?:总结|概括)(?:已选|选中|所选)的?(?:论文|文献|材料)")
_RETRIEVE = re.compile(
    r"(?:请\s*)?(?:帮我\s*)?(?:查找|搜索|检索|找)(?:一下)?(?:一些|几篇)?\s*关于\s*"
    r"(?P<topic>.+?)\s*(?:相关的|的)?\s*(?:论文|文献)"
    r"|(?:find|search for|look for)\s+(?:some\s+)?(?:papers|literature)\s+(?:on|about)\s+(?P<english>.+)",
    re.IGNORECASE,
)
_CONCEPT = re.compile(
    r"(?:请\s*)?(?:(?:解释|介绍)(?:一下)?\s*)?什么是\s*(?P<topic>.+)"
    r"|what is\s+(?P<english>.+)|what does\s+(?P<term>.+)\s+mean",
    re.IGNORECASE,
)
_READ = re.compile(r"(?:请\s*)?(?:帮我\s*)?(?:阅读|总结|概括)(?:一下)?\s*(?:已选|选中|所选)的?\s*(论文|文献|材料)")
_AMBIGUOUS_TOPIC = re.compile(
    r"[，,。.!！?？；;：:\n]|然后|同时|并且|以及|上次|刚才|上述|这篇|那篇|选中的|不要|禁止|不用|无需"
    r"|并(?:帮|写|分析|总结|比较|设计|解释|给)|再(?:帮|写|分析|总结|比较|设计|解释|找)"
    r"|(?:请|顺便|顺带)(?:你|再|帮)?(?:把|给|找|写|读|列|比较|分析|设计)|请用|仅用|只用|实验结果"
    r"|\b(?:and then|(?:and|then) (?:write|compare|summarize|design|find)|do not|without|(?:this|that) paper)\b",
    re.IGNORECASE,
)
_LOCAL_INTENTS = frozenset({"retrieve_sources", "read_sources", "answer_question"})
_LOGGER = logging.getLogger(__name__)


def normalize_text(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


class LinearClassifier(StrictModel):
    labels: list[str]
    weights: list[list[FiniteFloat]]
    bias: list[FiniteFloat]

    @model_validator(mode="after")
    def check_shape(self):
        count = len(self.labels)
        rows = 0 if count == 1 else 1 if count == 2 else count
        if not count or len(set(self.labels)) != count or len(self.weights) != rows or len(self.bias) != rows:
            raise ValueError("Invalid linear classifier shape")
        return self

    def predict(self, features: dict[int, float]) -> list[tuple[str, float]]:
        if len(self.labels) == 1:
            return [(self.labels[0], 1.0)]
        logits = [bias + sum(row[i] * value for i, value in features.items())
                  for row, bias in zip(self.weights, self.bias, strict=True)]
        if not all(math.isfinite(value) for value in logits):
            return []
        # A binary scikit-learn LogisticRegression exports one logit for classes_[1].
        if len(self.labels) == 2:
            logits.insert(0, 0.0)
        peak = max(logits)
        exponents = [math.exp(value - peak) for value in logits]
        total = sum(exponents)
        return sorted(zip(self.labels, (value / total for value in exponents), strict=True),
                      key=lambda item: item[1], reverse=True)


class CpuIntentModel(StrictModel):
    version: Literal[1]
    vocabulary: dict[str, int]
    idf: list[FiniteFloat]
    domains: LinearClassifier
    intents: dict[str, LinearClassifier]

    @model_validator(mode="after")
    def check_classes_and_features(self):
        size = len(self.vocabulary)
        if (not size or set(self.vocabulary.values()) != set(range(size))
                or len(self.idf) != size or any(value <= 0 for value in self.idf)):
            raise ValueError("Invalid vocabulary or IDF shape")
        if set(self.domains.labels) != set(self.intents) or len(self.intents) < 2:
            raise ValueError("Each domain label must have a classifier")
        for domain, classifier in self.intents.items():
            if any(INTENT_DOMAINS.get(intent) != domain for intent in classifier.labels):
                raise ValueError("Invalid intent or domain label")
        if any(len(row) != size for classifier in (self.domains, *self.intents.values()) for row in classifier.weights):
            raise ValueError("Invalid feature weights")
        return self

    def _features(self, text: str) -> dict[int, float]:
        counts = Counter(self.vocabulary[gram] for n in (2, 3)
                         for i in range(len(text) - n + 1)
                         if (gram := text[i:i + n]) in self.vocabulary)
        weighted = {i: (1 + math.log(count)) * self.idf[i] for i, count in counts.items()}
        norm = math.sqrt(sum(value * value for value in weighted.values()))
        return {i: value / norm for i, value in weighted.items()} if norm and math.isfinite(norm) else {}

    def classify(self, text: str) -> tuple[str, float] | None:
        features = self._features(normalize_text(text))
        if not features:
            return None
        domains = self.domains.predict(features)[:2]
        if not domains or domains[0][1] < DOMAIN_THRESHOLD:
            return None
        candidates = sorted(
            [(domain_score * intent_score, intent) for domain, domain_score in domains
             for intent, intent_score in self.intents[domain].predict(features)[:2]], reverse=True,
        )
        if len(candidates) < 2:
            return None
        (score, intent), (alternative, _) = candidates[:2]
        if score < INTENT_THRESHOLD or score - alternative < MARGIN_THRESHOLD:
            return None
        return intent, score


@lru_cache(maxsize=1)
def load_cpu_model(path: str) -> CpuIntentModel | None:
    """Load data-only weights once per process. An unavailable artifact falls back to the LLM."""
    try:
        return CpuIntentModel.model_validate_json(Path(path).read_bytes())
    except (OSError, ValueError) as exc:
        _LOGGER.warning("Intent CPU model unavailable (%s)", type(exc).__name__)
        return None


def _extract_slots(text: str, intent: str, options: dict) -> dict | None:
    papers = options.get("selected_paper_ids") or []
    materials = options.get("selected_material_ids") or []
    if intent == "read_sources":
        match = _READ.fullmatch(text)
        if not match:
            return None
        kind, identifiers = ("material", materials) if match[1] == "材料" else ("paper", papers)
        unique_ids = list(dict.fromkeys(identifiers))
        if not 1 <= len(unique_ids) <= 30:
            return None
        return {"source_refs": [f"{kind}:{identifier}" for identifier in unique_ids]}
    if papers or materials:
        return None
    pattern = _RETRIEVE if intent == "retrieve_sources" else _CONCEPT
    match = pattern.fullmatch(text)
    if not match:
        return None
    topic = next(value.strip() for value in match.groupdict().values() if value is not None)
    if not topic or _AMBIGUOUS_TOPIC.search(topic):
        return None
    return {"query": topic}


def recognize_by_rule(text: str, options: dict) -> IntentDecision | None:
    text = normalize_text(text).rstrip(".!。?~").rstrip()
    if _FIXED_READ.fullmatch(text):
        slots = _extract_slots(text, "read_sources", options)
        if slots is None:
            return None
        task = IntentTask(id="t1", intent="read_sources", slots=slots)
    elif text in _SMALL_TALK and not any(options.get(key) for key in ("selected_paper_ids", "selected_material_ids")):
        task = IntentTask(id="t1", intent="answer_question")
    else:
        return None
    return IntentDecision(primary_intent=task.intent, confidence=1.0, tasks=[task])


def recognize_by_cpu(text: str, options: dict, model_path: str) -> IntentDecision | None:
    if len(text) > MAX_CLASSIFIER_CHARS or explicit_restrictions(text):
        return None
    model = load_cpu_model(model_path)
    candidate = model.classify(text) if model is not None else None
    if candidate is None or candidate[0] not in _LOCAL_INTENTS:
        return None
    intent, confidence = candidate
    # Use the original text to retain the user's exact topic, spelling and numbers.
    slots = _extract_slots(text.strip().rstrip(".!！。?？~～").strip(), intent, options)
    if slots is None:
        return None
    return IntentDecision(primary_intent=intent, confidence=confidence,
                          tasks=[IntentTask(id="t1", intent=intent, slots=slots)])

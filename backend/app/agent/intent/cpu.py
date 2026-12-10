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
# Training-only class for requests that need the contextual Router. It is not a task intent.
INTENT_DOMAINS["fallback"] = "fallback"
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
_SELECTION = r"(?:当前\s*)?(?:已选|选中|所选)的?\s*"
_ZH_SEARCH = r"(?:请\s*)?(?:帮我\s*)?(?:查找|搜索|检索|找|搜)(?:一下)?\s*"
_EN_SEARCH = r"(?:please\s+)?(?:find|search for|look for)\s+"
_ZH_COUNT = r"(?P<count>\d+|[一二两三四五六七八九十百千万]+)\s*篇"
_ZH_DIGITS = {value: index for index, value in enumerate("一二三四五六七八九", 1)} | {"两": 2}
_EN_SMALL = {value: index for index, value in enumerate(
    "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split(), 1,
)}
_EN_TENS = {value: index * 10 for index, value in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_EN_UNITS_PATTERN = "|".join(word for word, value in _EN_SMALL.items() if value < 10)
_EN_COUNT = (rf"(?P<count>\d+|one hundred|(?:{'|'.join(_EN_TENS)})(?:[- ](?:{_EN_UNITS_PATTERN}))?"
             rf"|{'|'.join(_EN_SMALL)})")
_FIXED_READ = re.compile(rf"(?:请\s*)?(?:帮我\s*)?(?:总结|概括)(?:一下)?\s*{_SELECTION}(?:论文|文献|(?:项目)?材料)")
_RETRIEVE = re.compile(
    rf"{_ZH_SEARCH}(?:一些|几篇)?\s*关于\s*"
    r"(?P<topic>.+?)\s*(?:相关的|的)?\s*(?:论文|文献)"
    rf"|{_EN_SEARCH}(?:some\s+)?(?:papers|literature)\s+(?:on|about)\s+(?P<english>.+)",
    re.IGNORECASE,
)
_COUNTED_RETRIEVE = (
    re.compile(rf"{_ZH_SEARCH}{_ZH_COUNT}\s*关于\s*(?P<topic>.+?)\s*(?:相关的|的)?\s*(?:论文|文献)"),
    re.compile(rf"{_ZH_SEARCH}关于\s*(?P<topic>.+?)\s*(?:相关的|的)\s*{_ZH_COUNT}\s*(?:论文|文献)"),
    re.compile(rf"{_EN_SEARCH}{_EN_COUNT}\s+(?:research\s+)?papers?\s+(?:on|about)\s+(?P<topic>.+)", re.IGNORECASE),
)
_CONCEPT = re.compile(
    r"(?:请\s*)?(?:(?:解释|介绍)(?:一下)?\s*)?什么是\s*(?P<topic>.+)"
    r"|what is\s+(?P<english>.+)|what does\s+(?P<term>.+)\s+mean",
    re.IGNORECASE,
)
_READ = re.compile(
    rf"(?:请\s*)?(?:帮我\s*)?(?:阅读|总结|概括)(?:一下)?\s*{_SELECTION}(?:论文|文献|(?P<material>(?:项目)?材料))"
    r"|(?:please\s+)?(?:read|summari[sz]e)\s+(?:the\s+)?selected\s+(?:papers?|(?P<english>(?:project\s+)?materials?))",
    re.IGNORECASE,
)
_COMPARE = re.compile(
    rf"(?:请\s*)?(?:帮我\s*)?(?:比较|对比)(?:一下)?\s*{_SELECTION}(?P<two>(?:两|二|2|２)\s*篇)?\s*(?:论文|文献)"
    r"(?:的?\s*(?P<focus>方法|实验设置|研究设置))?"
    r"|(?:please\s+)?(?:compare|contrast)\s+(?:the\s+)?(?:(?P<english_focus>methods|methodology|experimental settings)\s+of\s+(?:the\s+)?)?"
    r"(?P<english_two>(?:two|2)\s+)?selected\s+papers",
    re.IGNORECASE,
)
_AMBIGUOUS_TOPIC = re.compile(
    r"[，,。.!！?？；;：:\n]|然后|同时|并且|以及|上次|刚才|上述|这篇|那篇|选中的|不要|禁止|不用|无需"
    r"|(?:并|再|接着)(?:帮|写|分析|总结|比较|设计|解释|给|找|列|附|提取|翻译)"
    r"|(?:请|顺便|顺带)(?:你|再|帮)?(?:把|给|找|写|读|列|比较|分析|设计)|请用|仅用|只用|实验结果"
    r"|至少|最多|不少于|不超过|优先|最新|近(?:\d+|几|两|三|五)年|[0-9]{4}\s*年|只要"
    r"|\b(?:and then|(?:and|then)\s+(?:write|compare|summari[sz]e|design|find|explain|review)|do not|without|(?:this|that) paper"
    r"|at least|at most|latest|most recent|published|since [0-9]{4}|[0-9]{4} only)\b",
    re.IGNORECASE,
)
_LOCAL_INTENTS = frozenset({"retrieve_sources", "read_sources", "analyze_sources", "answer_question"})
_LOGGER = logging.getLogger(__name__)
_COMPARE_PREFIXES = ("比较", "对比", "compare ", "contrast ")


def normalize_text(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


CONTEXT_FEATURE_VALUE = 0.35


def context_features(text: str, options: dict) -> tuple[str, ...]:
    """Fixed categorical signals from the selection and the same predicates used by L0."""
    normalized = normalize_text(text).rstrip(".!。?~").rstrip()
    signals = []
    for kind in ("paper", "material"):
        key = f"selected_{kind}_ids"
        if key in options:
            count = len(set(options[key] or []))
            signals.append(f"{kind}_count={min(count, 3)}")
    if _FIXED_READ.fullmatch(normalized):
        signals.append("l0=fixed_read")
    elif normalized.startswith(_COMPARE_PREFIXES):
        signals.append("l0=compare_prefix")
    elif _counted_match(normalized):
        signals.append("l0=counted_retrieval")
    elif normalized in _SMALL_TALK:
        signals.append("l0=small_talk")
    return tuple(signals)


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
    version: Literal[1, 2]
    vocabulary: dict[str, int]
    idf: list[FiniteFloat]
    context_columns: list[str] = []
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
        if (bool(self.context_columns) != (self.version == 2)
                or len(set(self.context_columns)) != len(self.context_columns)):
            raise ValueError("Invalid context features for artifact version")
        width = size + len(self.context_columns)
        if any(len(row) != width for classifier in (self.domains, *self.intents.values()) for row in classifier.weights):
            raise ValueError("Invalid feature weights")
        return self

    def _features(self, text: str) -> dict[int, float]:
        counts = Counter(self.vocabulary[gram] for n in (2, 3)
                         for i in range(len(text) - n + 1)
                         if (gram := text[i:i + n]) in self.vocabulary)
        weighted = {i: (1 + math.log(count)) * self.idf[i] for i, count in counts.items()}
        norm = math.sqrt(sum(value * value for value in weighted.values()))
        return {i: value / norm for i, value in weighted.items()} if norm and math.isfinite(norm) else {}

    def classify(self, text: str, options: dict | None = None) -> tuple[str, float] | None:
        features = self._features(normalize_text(text))
        if not features:
            return None
        if self.context_columns:
            active = set(context_features(text, options or {}))
            offset = len(self.vocabulary)
            features.update({offset + i: CONTEXT_FEATURE_VALUE for i, column in enumerate(self.context_columns)
                             if column in active})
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


def _paper_count(raw: str) -> int | None:
    value = normalize_text(raw).replace("-", " ")
    if value.isdecimal():
        count = int(value)
        return count if 1 <= count <= 100 else None
    if value in {"百", "一百", "one hundred"}:
        return 100
    if value in _ZH_DIGITS:
        return _ZH_DIGITS[value]
    if "十" in value:
        tens, _, units = value.partition("十")
        if (not tens or tens in _ZH_DIGITS) and (not units or units in _ZH_DIGITS):
            return 10 * _ZH_DIGITS.get(tens, 1) + _ZH_DIGITS.get(units, 0)
    if value in _EN_SMALL:
        return _EN_SMALL[value]
    tens, _, units = value.partition(" ")
    if tens in _EN_TENS and (not units or units in _EN_SMALL and _EN_SMALL[units] < 10):
        return _EN_TENS[tens] + _EN_SMALL.get(units, 0)
    return None


def _counted_match(text: str) -> re.Match[str] | None:
    return next((match for pattern in _COUNTED_RETRIEVE if (match := pattern.fullmatch(text))), None)


def _counted_slots(match: re.Match[str]) -> dict | None:
    query = match["topic"].strip()
    count = _paper_count(match["count"])
    if count is None or not query or _AMBIGUOUS_TOPIC.search(query):
        return None
    return {"query": query, "output_requirements": {"count": count}}


def _selected_source_slots(text: str, intent: str, papers: list[str], materials: list[str]) -> dict | None:
    match = (_READ if intent == "read_sources" else _COMPARE).fullmatch(text)
    if not match:
        return None
    groups = match.groupdict()
    is_material = groups.get("material") or groups.get("english")
    kind, ids = ("material", materials) if is_material else ("paper", papers)
    unique_ids = list(dict.fromkeys(ids))
    minimum = 2 if intent == "analyze_sources" else 1
    maximum = 2 if groups.get("two") or groups.get("english_two") else 30
    if not minimum <= len(unique_ids) <= maximum:
        return None
    slots = {"source_refs": [f"{kind}:{identifier}" for identifier in unique_ids]}
    focus = groups.get("focus") or groups.get("english_focus")
    if focus:
        slots["query"] = focus
    return slots


def _extract_slots(text: str, intent: str, options: dict) -> dict | None:
    papers = options.get("selected_paper_ids") or []
    materials = options.get("selected_material_ids") or []
    if intent in {"read_sources", "analyze_sources"}:
        return _selected_source_slots(text, intent, papers, materials)
    if papers or materials:
        return None
    if intent == "retrieve_sources" and (counted := _counted_match(text)) is not None:
        return _counted_slots(counted)
    pattern = _RETRIEVE if intent == "retrieve_sources" else _CONCEPT
    match = pattern.fullmatch(text)
    if not match:
        return None
    topic = next(value.strip() for value in match.groupdict().values() if value is not None)
    if not topic or _AMBIGUOUS_TOPIC.search(topic):
        return None
    return {"query": topic}


def recognize_by_rule(text: str, options: dict) -> IntentDecision | None:
    normalized = normalize_text(text).rstrip(".!。?~").rstrip()
    selected_sources = options.get("selected_paper_ids") or options.get("selected_material_ids")
    if _FIXED_READ.fullmatch(normalized):
        intent, slots = "read_sources", _extract_slots(normalized, "read_sources", options)
    elif normalized.startswith(_COMPARE_PREFIXES):
        intent, slots = "analyze_sources", _extract_slots(normalized, "analyze_sources", options)
    elif selected_sources:
        return None
    elif normalized in _SMALL_TALK:
        intent, slots = "answer_question", {}
    elif len(text) <= MAX_CLASSIFIER_CHARS and (counted := _counted_match(text.strip().rstrip(".!！。?？~～").strip())):
        intent, slots = "retrieve_sources", _counted_slots(counted)
    else:
        return None
    if slots is None:
        return None
    task = IntentTask(id="t1", intent=intent, slots=slots)
    return IntentDecision(primary_intent=task.intent, confidence=1.0, tasks=[task])


def recognize_by_cpu(text: str, options: dict, model_path: str, *, expand_slots: bool = True) -> IntentDecision | None:
    if len(text) > MAX_CLASSIFIER_CHARS or explicit_restrictions(text):
        return None
    model = load_cpu_model(model_path)
    candidate = model.classify(text, options) if model is not None else None
    if candidate is None or candidate[0] not in _LOCAL_INTENTS:
        return None
    intent, confidence = candidate
    # Use the original text to retain the user's exact topic, spelling and numbers.
    original = text.strip().rstrip(".!！。?？~～").strip()
    slots = _extract_slots(original, intent, options)
    if slots is None and expand_slots and intent in {"read_sources", "analyze_sources"}:
        from app.agent.intent.selected_sources import focused_source_slots

        slots = focused_source_slots(original, intent, options)
    if slots is None:
        return None
    return IntentDecision(primary_intent=intent, confidence=confidence,
                          tasks=[IntentTask(id="t1", intent=intent, slots=slots)])

"""Validate exact research reference IDs without guessing from page suffixes."""

import copy
import re


class ReferenceValidationError(ValueError):
    def __init__(self, issues):
        self.issues = issues[:30]
        super().__init__("Research answer contains unsupported evidence references")


_BRACKETS = re.compile(r"[\[【［]([^\]\n】］]{1,400})[\]】］]")
_CODE = re.compile(r"(```[\s\S]*?```|`[^`\n]*`)")
_REFERENCE = re.compile(
    r"(?:p\d{1,6}|[\w.\-]+:p\d{1,6}|(?:chunk|paper|external|material|workspace-compile)[:\-][^\s]+)\Z", re.I,
)
_PAGE_REFERENCE = re.compile(r"(?<![\w:])(?:[\w.\-]+:)?p\d{1,6}(?!\w)", re.I)
_PAIRED_BRACKETS = {"[": "]", "［": "］", "【": "】"}


def exact_reference_id(value, allowed):
    identifier = str(value) if value is not None else ""
    if identifier in allowed:
        return identifier
    if (len(identifier) > 2 and _PAIRED_BRACKETS.get(identifier[0]) == identifier[-1]
            and identifier[1:-1] in allowed):
        return identifier[1:-1]
    return identifier


def normalize_references(answer, evidence_ids, *, aliases=None, research_evidence_ids=None):
    """Only explicit trusted aliases may replace an ID; never infer a source."""
    result = copy.deepcopy(answer)
    allowed, aliases = set(evidence_ids), aliases or {}
    research_ids = allowed if research_evidence_ids is None else set(research_evidence_ids)
    issues, cited = [], []

    def resolve(value, path):
        identifier = aliases.get(str(value), exact_reference_id(value, allowed))
        if not identifier or identifier not in allowed:
            issues.append({"path": path, "reference": str(value)[:160]})
            return identifier
        if identifier not in cited:
            cited.append(identifier)
        return identifier

    for index, citation in enumerate(result.get("citations", [])):
        citation["evidence_id"] = resolve(citation.get("evidence_id") or citation.get("evidenceId") or citation.get("id"),
                                          f"citations.{index}")
    for index, claim in enumerate(result.get("claims", [])):
        if "evidence_ids" in claim:
            refs = claim["evidence_ids"]
            if not isinstance(refs, list) or not refs:
                issues.append({"path": f"claims.{index}", "reference": "missing evidence_ids"})
            else:
                claim["evidence_ids"] = [resolve(ref, f"claims.{index}") for ref in refs]
        else:
            claim["evidence_id"] = resolve(claim.get("evidence_id"), f"claims.{index}")
        if isinstance(claim.get("evidence_quotes"), list):
            for proof in claim["evidence_quotes"]:
                if isinstance(proof, dict) and isinstance(proof.get("chunk_id"), str):
                    proof["chunk_id"] = exact_reference_id(proof["chunk_id"], allowed)
    for index, experiment in enumerate(result.get("experiments", [])):
        refs = experiment.get("evidence_ids", [])
        if not isinstance(refs, list) or not refs:
            issues.append({"path": f"experiments.{index}", "reference": "missing evidence_ids"})
            refs = []
        experiment["evidence_ids"] = [resolve(ref, f"experiments.{index}") for ref in refs]
        if any(ref not in research_ids for ref in experiment["evidence_ids"]):
            issues.append({"path": f"experiments.{index}", "reference": "experiment requires research evidence"})

    def text(value, path):
        if not isinstance(value, str):
            return value
        def replace(match):
            label = match.group(1).strip()
            pieces = re.split(r"[,，;；、]\s*", label)
            if label in allowed or label in aliases:
                return "[" + resolve(label, path) + "]"
            if any(_REFERENCE.fullmatch(piece) for piece in pieces):
                for piece in pieces:
                    resolve(piece, path)
            return match.group(0)
        # Code samples are literal data rather than bibliographic references.
        parts = _CODE.split(value)
        for index in range(0, len(parts), 2):
            parts[index] = _BRACKETS.sub(replace, parts[index])
            # Parenthesized and bare page references must obey the same identity
            # rule; changing punctuation must not bypass the citation gate.
            for match in _PAGE_REFERENCE.finditer(parts[index]):
                resolve(match.group(0), path)
        return "".join(parts)

    result["summary"] = text(result.get("summary", ""), "summary")
    for index, claim in enumerate(result.get("claims", [])):
        claim["text"] = text(claim.get("text", ""), f"claims.{index}.text")
    for index, experiment in enumerate(result.get("experiments", [])):
        for field in ("title", "objective", "rationale", "evaluation"):
            experiment[field] = text(experiment.get(field, ""), f"experiments.{index}.{field}")
        for field in ("methods", "datasets"):
            experiment[field] = [text(item, f"experiments.{index}.{field}") for item in experiment.get(field, [])]
    for field in ("risks", "next_steps", "missing_facts"):
        result[field] = [text(item, field) for item in result.get(field, [])]
    if issues:
        raise ReferenceValidationError(issues)
    existing = {item["evidence_id"] for item in result.get("citations", [])}
    result.setdefault("citations", []).extend({"evidence_id": identifier} for identifier in cited if identifier not in existing)
    return result


def reference_instruction(ids):
    ids = set(ids)
    selected, size = [], 0
    for identifier in sorted(set(ids)):
        if size + len(identifier) > 6000 or len(selected) >= 200:
            break
        selected.append(identifier)
        size += len(identifier)
    return {"available_evidence_ids": selected, "total_evidence_ids": len(set(ids)),
            "rule": "Copy complete evidence IDs exactly. Never abbreviate a source as p06 or guess from its page suffix."}

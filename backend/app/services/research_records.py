"""Validate source spans, conservative aliases and typed research assertions."""

import hashlib
import re
from uuid import NAMESPACE_URL, uuid5

from app.models.research import ResearchEntity, SourceSpan
from app.services.entity_canonicalization import canonicalize_method


def normalize(value):
    return " ".join(value.casefold().split())


def mentions(content, term):
    term = normalize(term)
    if not term:
        return False
    pattern = re.escape(term)
    if term.isascii():
        if re.match(r"\w", term[0]):
            pattern = rf"(?<!\w){pattern}"
        if re.match(r"\w", term[-1]):
            pattern += r"(?!\w)"
    return re.search(pattern, normalize(content)) is not None


def source_hash(content):
    return hashlib.sha256(content.encode()).hexdigest()


def _quote_form(text, *, remove_wrapped_hyphens):
    """Map whitespace/PDF alphabetic hyphenation to exact source offsets."""
    chars, offsets = [], []
    index = 0
    while index < len(text):
        char = text[index]
        if (char in "-‐‑" and chars and chars[-1].isalpha()
                and index + 1 < len(text) and text[index + 1].isspace()):
            following = index + 1
            while following < len(text) and text[following].isspace():
                following += 1
            if following < len(text) and text[following].isalpha():
                if not remove_wrapped_hyphens:
                    chars.append(char)
                    offsets.append((index, following))
                index = following
                continue
        if char.isspace():
            end = index + 1
            while end < len(text) and text[end].isspace():
                end += 1
            if chars and chars[-1] != " ":
                chars.append(" ")
                offsets.append((index, end))
            index = end
            continue
        chars.append(char)
        offsets.append((index, index + 1))
        index += 1
    if chars and chars[-1] == " ":
        chars.pop()
        offsets.pop()
    return "".join(chars), offsets


def align_source_quote(quote, content):
    if quote in content:
        return quote
    candidates = set()
    for remove in (False, True):
        wanted, _ = _quote_form(quote, remove_wrapped_hyphens=remove)
        actual, offsets = _quote_form(content, remove_wrapped_hyphens=remove)
        if not wanted:
            return None
        start = actual.find(wanted)
        if start < 0:
            continue
        if actual.find(wanted, start + 1) >= 0:
            return None
        candidates.add((offsets[start][0], offsets[start + len(wanted) - 1][1]))
    if len(candidates) != 1:
        return None
    start, end = candidates.pop()
    aligned = content[start:end]
    return aligned if len(aligned) <= 2000 else None


def locate_span(span: SourceSpan, chunks, paper_id):
    for chunk in chunks:
        if chunk.paper_id != paper_id or chunk.chunk_index != span.chunk_index:
            continue
        metadata = getattr(chunk, "metadata_json", None) or {}
        if span.quote not in chunk.content:
            continue
        if span.content_hash and source_hash(chunk.content) != span.content_hash:
            continue
        if span.source_revision is not None and span.source_revision != metadata.get("parsing_revision"):
            continue
        return chunk
    return None


def bind_span(span, chunks, paper_id):
    """Discard model-supplied revision/hash and bind to the actual source."""
    span = span.model_copy(update={"source_revision": None, "content_hash": ""})
    for source in chunks:
        if source.paper_id == paper_id and source.chunk_index == span.chunk_index:
            quote = align_source_quote(span.quote, source.content)
            if quote is None:
                return None
            span = span.model_copy(update={"quote": quote})
            break
    chunk = locate_span(span, chunks, paper_id)
    if chunk is None:
        return None
    return span.model_copy(update={
        "source_revision": (getattr(chunk, "metadata_json", None) or {}).get("parsing_revision"),
        "content_hash": source_hash(chunk.content),
    })


def _declares_alias(quote, name, alias):
    # Only explicit parenthesized definitions authorize automatic alias merging.
    # Similar spelling or co-occurrence is deliberately insufficient.
    for first, second in ((name, alias), (alias, name)):
        if re.search(rf"(?<!\w){re.escape(normalize(first))}\s*[（(]\s*"
                     rf"{re.escape(normalize(second))}\s*[)）]", normalize(quote)):
            return True
    return False


def resolve_entity(entity: ResearchEntity, chunks, paper_id):
    name = canonicalize_method(entity.name)
    if not name:
        return None
    aliases = {normalize(name), normalize(entity.mention)}
    aliases.update(normalize(value) for value in entity.aliases if value.strip())
    definition = None
    if entity.alias_evidence is not None:
        definition = locate_span(entity.alias_evidence, chunks, paper_id)
    accepted_aliases = {normalize(name)}
    for alias in aliases - {normalize(name)}:
        if canonicalize_method(alias).casefold() == name.casefold():
            accepted_aliases.add(alias)
            continue
        if definition is not None and _declares_alias(entity.alias_evidence.quote, name, alias):
            accepted_aliases.add(alias)
        elif alias == normalize(entity.mention):
            return None  # An unresolved primary mention cannot choose an identity.
        # Unproven additional suggestions do not invalidate a verified mention.
    if entity.version and not any(mentions(value, entity.version) for value in (name, entity.mention)):
        return None
    key = normalize(name)
    if entity.version and not mentions(key, entity.version):
        key += "|" + normalize(entity.version)
    known_acronyms = {"bert", "clip", "llama"}
    # An unexplained acronym is not a globally unique method identifier (SAM is
    # used by unrelated methods). Definitions or curated aliases resolve it.
    scope = "global"
    acronym = bool(re.fullmatch(r"[A-Z][A-Z0-9-]{1,7}", name) or (
        normalize(name) == normalize(entity.mention)
        and re.fullmatch(r"[A-Z][A-Z0-9-]{1,7}", entity.mention)
    ))
    if acronym and normalize(name) not in known_acronyms:
        scope = paper_id
        key += "|paper:" + paper_id
    return {
        "entity_id": str(uuid5(NAMESPACE_URL, "paper-research:method:" + key)),
        "canonical_name": name, "name": key, "version": entity.version, "scope": scope,
        "mention": entity.mention, "aliases": sorted(accepted_aliases),
    }


_CUES = {
    "BASED_ON": r"\b(?:based\s+(?:on|upon)|build(?:s|ing)?\s+on|built\s+(?:on|upon)|derived\s+from)\b|基于|建立在",
    "USES_COMPONENT": r"\b(?:use[sd]?|using|utili[sz](?:e[sd]?|ing)|incorporat(?:e[sd]?|ing)|employ(?:s|ed|ing)?)\b|使用|采用|利用",
    "ADAPTS": r"\b(?:adapt(?:s|ed|ing)?|extend(?:s|ed|ing)?|modif(?:y|ies|ied|ying))\b|改编|扩展|改造",
    "IMPROVES_ON": r"\b(?:improv(?:e[sd]?|ing)(?:\s+on)?|outperform(?:s|ed|ing)?|surpass(?:es|ed|ing)?)\b|改进|优于|超过",
    "COMPARES_WITH": r"\bcompar(?:e[sd]?|ing)\s+(?:with|against|to)\b|对比|比较",
}


def supports_relation(predicate, subject, target, quote):
    """Conservative source-language guard, not a general entailment model."""
    # Joining a source's broken word must not hide a negative or modal cue.
    text = normalize(re.sub(r"(?<=[^\W\d_])[-‐‑]\s+(?=[^\W\d_])", "", quote))
    if re.search(r"\b(?:not|never|fails?\s+to|cannot|may|might|could|would|hypothetically)\b|并非|没有|未能|不优于|不基于|可能|有望|预计", text):
        return False
    if predicate not in _CUES:
        return False
    # A directed assertion must put a supported relation between these mentions.
    for left in re.finditer(re.escape(normalize(subject)), text):
        for right in re.finditer(re.escape(normalize(target)), text):
            if left.end() <= right.start():
                between = text[left.end():right.start()]
                if not re.search(r"[.!?。！？;；]\s", between) and re.search(_CUES[predicate], between):
                    return True
    return False

"""Conservative slot extraction for scoped reading and comparison requests."""
from __future__ import annotations

import re
import unicodedata


_PAPERS = re.compile(r"论文|文献|文章|\b(?:papers?|articles?|studies|study)\b", re.I)
_MATERIALS = re.compile(r"(?:项目)?材料|\b(?:project\s+)?materials?\b", re.I)
_GENERIC_SOURCES = re.compile(r"来源|资料|这\s*(?:两|二|2|三|3)?\s*篇|\bsources?\b", re.I)
_SELECTED = re.compile(r"已选|所选|选中|选定|这\s*(?:两|二|2|三|3)?\s*篇|\b(?:selected|chosen|these)\b", re.I)
_PLURAL = re.compile(r"各自|逐篇|分别|每篇|\b(?:papers|articles|studies|materials|sources|each|per source|these)\b", re.I)
_COUNT = re.compile(
    r"(?P<zh>[一二两三四五六七八九十0-9]+)\s*(?:篇|份)|"
    r"\b(?P<en>one|two|three|four|five|six|seven|eight|nine|ten|[0-9]+)\s+"
    r"(?:\w+\s+){0,3}(?:papers?|studies|articles?|sources?|materials?)\b",
    re.I,
)
_COUNTS = dict(zip("一二三四五六七八九十", range(1, 11)))
_COUNTS.update(zip("one two three four five six seven eight nine ten".split(), range(1, 11)))
_COUNTS["两"] = 2

_COMPARE = re.compile(r"比较|对比|对照|相比较|异同|差异|区别|差别|不一样|不一致|\b(?:compare|contrast|disagree|differ|differences?|similarities|side by side)\b", re.I)
_READ = re.compile(r"阅读|读完|读所选|读已选|总结|概括|梳理|整理|描述|列出|解说|各自|逐篇|分别|\b(?:read|summari[sz]e|summaries|recap|outline|recount|describe|list|account|notes?)\b", re.I)
_OTHER_ACTION = re.compile(
    r"[;；\n]|不要|禁止|无需|不必|只用|仅用|只比较|只看|仅比较|只关注|只分析|根据上|之前|上次|上回|上一轮|刚才|"
    r"第一篇|第二篇|第三篇|最后一篇|其中一篇|未选|新增|外部|检索|找一|搜索|撰写|起草|改写|写入|编译|跑实验|设计实验|"
    r"(?:和|与|加上|以及)(?:另一篇|一篇|基线论文|额外|未选|新找)|"
    r"(?:再|并|然后|同时|顺便)(?:帮我)?(?:写|拟|找|搜|推荐|提出|做|设计|生成|翻译|评价|解读)|"
    r"\b(?:then|afterward|previous(?:ly)?|earlier|prior|unselected|external|only|except|excluding|"
    r"first paper|second paper|third paper|another paper|extra paper|baseline paper|one of|among them|top [0-9]+|"
    r"search|find more|retrieve|draft|rewrite|translate|design an experiment|compile|save|write|without|do not|don't)\b|"
    r"\b(?:and|also)\s+(?:evaluate|review|explain|summari[sz]e|recommend|discuss|interpret|rank|read)\b",
    re.I,
)


def focused_source_slots(text: str, intent: str, options: dict) -> dict | None:
    """Ground explicit selection references and keep the original focus for the specialist."""
    normalized = unicodedata.normalize("NFKC", text)
    if not _SELECTED.search(normalized) or _OTHER_ACTION.search(normalized):
        return None
    comparison = bool(_COMPARE.search(normalized))
    if intent == "analyze_sources":
        if not comparison:
            return None
    elif comparison or not _READ.search(normalized):
        return None

    paper_requested = bool(_PAPERS.search(normalized))
    material_requested = bool(_MATERIALS.search(normalized))
    if paper_requested and material_requested:
        return None
    if not (paper_requested or material_requested or _GENERIC_SOURCES.search(normalized)):
        return None
    papers = list(dict.fromkeys(options.get("selected_paper_ids") or []))
    materials = list(dict.fromkeys(options.get("selected_material_ids") or []))
    if paper_requested or (not material_requested and papers and not materials):
        kind, identifiers = "paper", papers
    elif material_requested or (materials and not papers):
        kind, identifiers = "material", materials
    else:
        return None

    minimum = 2 if comparison or _PLURAL.search(normalized) else 1
    if not minimum <= len(identifiers) <= 30:
        return None
    for match in _COUNT.finditer(normalized):
        token = (match["zh"] or match["en"]).casefold()
        count = int(token) if token.isdecimal() else _COUNTS.get(token)
        if count != len(identifiers):
            return None
    return {"source_refs": [f"{kind}:{identifier}" for identifier in identifiers], "query": text}

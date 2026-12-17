"""Fresh bilingual holdout for the slot and context-feature comparison."""


def case(name, intents, texts, *, group="control", papers=(), materials=(), local=False, refs=(), clarify=False,
         slots=None):
    return {"batch": f"slotctx-{name}", "topic": group, "intents": list(intents), "texts": texts,
            "context": {"selected_paper_ids": list(papers), "selected_material_ids": list(materials)},
            "slots": slots or ({0: {"source_refs": list(refs)}} if refs else {}), "local": local,
            "clarify": clarify, "forbidden": [], "relation": None,
            "dependencies": ((0, 1),) if len(intents) == 2 else (), "focus_fallback": not local}


PAIRS = (
    ("negative-mining", ("逐篇梳理已选检索文献如何挑选困难负样本。",
                         "Outline the hard-negative mining rule in each chosen retrieval study."),
                        ("已选的检索文献在困难负样本筛法上有什么区别？",
                         "Compare the chosen retrieval studies' rules for mining hard negatives.")),
    ("sensor-drift", ("把这两篇传感器论文修正漂移的做法分别列出来。",
                      "Give an individual account of drift correction in each selected sensor paper."),
                     ("比较已选传感器论文是怎么消除零点漂移的。",
                      "Across these selected sensor papers, where do the drift-correction procedures differ?")),
    ("confidence-band", ("各自概括所选文章设定置信带的条件。",
                         "Read the chosen articles and recap how each sets its confidence band."),
                        ("对比这两篇已选文章设定置信带的方法，指出重合之处。",
                         "Contrast the way the chosen articles construct confidence bands.")),
    ("feedback-window", ("依照所选文献逐篇整理在线反馈窗口如何定义。",
                         "Summarise the feedback window described in each of the chosen papers separately."),
                        ("所选文献里的反馈窗口定义有哪些差别？",
                         "Lay the feedback-window definitions from the selected papers side by side.")),
    ("token-budget", ("按篇概述当前所选论文怎样分配推理令牌预算。",
                      "Describe how each selected paper allocates its inference-token budget."),
                     ("对照目前已选论文的令牌预算分配方式。",
                      "Compare the selected papers' inference-token allocations.")),
    ("temperature", ("把这两篇已选研究的温度预热做法各整理一次。",
                      "For each chosen study, outline the temperature warm-up schedule it describes."),
                     ("比较这两篇已选论文，温度预热的安排哪里不同？",
                      "Where do the selected studies disagree about temperature warm-up schedules?")),
    ("duplicate", ("分别概括已选两篇文章清除重复标注的操作步骤。",
                    "Give separate summaries of label deduplication in the selected articles."),
                   ("已选两篇文章去除重复标注的步骤有哪些异同？",
                    "Contrast how the two chosen articles remove duplicate labels.")),
    ("patches", ("逐篇列出选中图像论文的图块重叠设定。",
                  "List the patch overlap setting for each selected vision paper separately."),
                 ("比较选中图像论文的图块重叠设置，注明相同的地方。",
                  "Compare the patch overlap settings in the chosen vision papers.")),
    ("resampling", ("请各自描述选定文献用到的重采样间隔。",
                     "Outline each selected source's resampling interval in a separate note."),
                    ("选定文献在重采样间隔上的处理有什么差异？",
                     "Compare the selected sources' approaches to setting resampling intervals.")),
    ("patient-split", ("把所选医学文献如何按患者划分样本分别总结一下。",
                        "Recap patient-level partitioning as described by each of these papers individually."),
                       ("对比所选医学文献的患者划分原则，并列出例外。",
                        "Compare the selected sources' patient partition rules and highlight their differences.")),
)

PAIR = ("p1", "p2")
PAPER_REFS = ("paper:p1", "paper:p2")
MATERIALS = ("m1", "m2")
MATERIAL_REFS = ("material:m1", "material:m2")

HOLDOUT = [
    case(f"{topic}-{group}", (intent,), texts, group=group, local=True, papers=PAIR, refs=PAPER_REFS)
    for topic, reading, comparing in PAIRS
    for group, intent, texts in (("read", "read_sources", reading), ("compare", "analyze_sources", comparing))
] + [
    case("material-reading", ("read_sources",), ("把已选项目材料中对审核流程的说明分别梳理出来。",
         "Outline the review workflow in each chosen project material."), local=True, materials=MATERIALS, refs=MATERIAL_REFS),
    case("material-comparison", ("analyze_sources",), ("比较已选项目材料对数据归档的建议。",
         "Compare the archiving recommendations in the selected project materials."),
         local=True, papers=("p1",), materials=MATERIALS, refs=MATERIAL_REFS),
    case("single-read", ("read_sources",), ("概述选中的那篇文章如何标注尾部样本。",
         "Describe the tail-labeling policy in the chosen paper."), local=True, papers=("p1",), refs=("paper:p1",)),
    case("search", ("retrieve_sources",), (("找八篇关于梯度裁剪边界的论文", "梯度裁剪边界"),
         ("Find eight papers on evaluation-set contamination", "evaluation-set contamination")),
         local=True, slots={0: {"query": "{q}", "output_requirements": {"count": 8}}}),
    case("concept", ("answer_question",), ("什么是镜像下降？", "What does selective prediction mean?"), local=True),
    case("one-source-compare", ("analyze_sources",), ("对照已选文献的梯度积累策略，指出它们哪里不一样。",
         "Compare the gradient accumulation rules in the selected papers."), papers=("p1",), clarify=True),
    case("three-ambiguous", ("analyze_sources",), ("挑已选的两篇论文比较初始化尺度。",
         "Compare the initialization scales in the two selected studies."), papers=(*PAIR, "p3"), clarify=True),
    case("missing-material", ("read_sources",), ("分别归纳选中项目材料的共享策略。",
         "Outline the sharing policy in the selected project materials."), papers=PAIR, clarify=True),
    case("mixed-scope", ("analyze_sources",), ("比较已选来源的日志采样方式。",
         "Compare the logging policy in the chosen sources."), papers=PAIR, materials=("m1",),
         refs=(*PAPER_REFS, "material:m1")),
    case("read-and-draft", ("read_sources", "draft_text"), ("读所选文章的遮挡处理，再写摘要的结尾。",
         "Read the selected articles on occlusion, then draft a closing sentence for the abstract."), papers=PAIR, refs=PAPER_REFS),
    case("compare-and-design", ("analyze_sources", "design_experiment"), ("比较两篇已选论文的测试协议，并设计一组消融。",
         "Compare the chosen articles' test protocols and design an experiment based on the differences."), papers=PAIR, refs=PAPER_REFS),
    case("read-and-interpret", ("read_sources", "interpret_results"), ("梳理这两篇已选论文的方法，再解读我的召回下降。",
         "Outline the selected papers' procedures and then interpret my measured recall drop."), papers=PAIR, refs=PAPER_REFS),
    case("selection-subset", ("read_sources",), ("只看已选论文里的第一篇，总结置信校正过程。",
         "Describe the confidence correction in the first paper of the selected set only."), papers=PAIR, refs=("paper:p1",)),
    case("prior-dependence", ("analyze_sources",), ("对比上回那两篇的采样器，沿用之前范围。",
         "Compare the samplers for the same pair from our earlier discussion."), papers=PAIR, clarify=True),
    case("search-period", ("retrieve_sources",), ("检索五篇关于队列公平性的近两年论文。",
         "Find seven papers on cascade abstention published since 2025.")),
    case("choose-experiment", ("design_experiment",), ("已选两篇论文供参考，设计验证微批次大小的实验。",
         "With these selected papers as reference, design an experiment on chip-level buffering."), papers=PAIR),
    case("result-with-selection", ("interpret_results",), ("尽管已选了论文，先解读我测得的两档通过率 85% 和 92%。",
         "Interpret my measured errors of 2.1% and 3.7%; the selected papers are background."), papers=PAIR),
    case("writing-with-selection", ("draft_text",), ("基于已选论文，给训练稳定性写一段研究动机。",
         "Draft an introduction about representation drift using the selected papers."), papers=PAIR),
    case("compile", ("compile_document",), ("把 sampling-note.tex 编译成 PDF。",
         "Compile regression-memo.tex to PDF.")),
    case("no-query", ("retrieve_sources",), ("帮忙查十四篇论文。", "Look for seventeen research papers."), clarify=True),
]

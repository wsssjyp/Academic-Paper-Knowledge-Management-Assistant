"""Matched wording for selected-source reading versus comparison, with a new holdout."""

TOPICS = (
    ("词表裁剪", "vocabulary pruning"), ("语段清洗", "segment cleaning"),
    ("文档分块", "document chunking"), ("路径筛选", "path filtering"),
)

# Each pair uses the same topic and source description. The verbs and deliverable determine the intent.
TRAIN_PAIRS = (
    ("概括当前已选论文的{zh}方法。", "比较当前已选论文的{zh}方法。"),
    ("分别说明当前所选论文在{zh}上的研究设置。", "对比当前所选论文在{zh}上的研究设置。"),
    ("逐篇概括所选两篇论文的{zh}实验设置。", "对比所选两篇论文的{zh}实验设置。"),
    ("阅读当前已选文献的{zh}流程，各列其筛选准则。", "比较当前已选文献的{zh}流程，列出筛选准则的差别。"),
    ("把两篇已选资料的{zh}步骤分别概括一下。", "把两篇已选资料的{zh}步骤并排列出差别。"),
    ("请把当前所选两篇文章中的{zh}方法各概述一次。", "请对照当前所选两篇文章中的{zh}方法，指出两文的不同。"),
    ("依据所选论文说明每篇的{zh}研究设计。", "依据所选论文比较两篇的{zh}研究设计。"),
    ("汇总两篇已选文献的{zh}方法，为每篇单独列要点。", "对比两篇已选文献的{zh}方法，把共同点和各自区别列出来。"),
    ("Summarize the {en} methods in the currently selected papers one by one.",
     "Compare the {en} methods in the currently selected papers and identify their differences."),
    ("Give each of the two chosen studies its own description of the {en} settings.",
     "Put the two chosen studies' {en} settings side by side and contrast them."),
    ("Describe each selected source's criteria for {en} separately.",
     "Give the differences between the selected sources' criteria for {en}."),
    ("Read each selected paper and summarize the {en} workflow it describes.",
     "Compare the workflows for {en} described by the selected papers."),
)


PAIR = {"selected_paper_ids": ["p1", "p2"]}
SINGLE_PAPER = {"selected_paper_ids": ["p1"]}
THREE_PAPERS = {"selected_paper_ids": ["p1", "p2", "p3"]}
MATERIAL = {"selected_material_ids": ["m1"]}
PAPER_REFS = {0: {"source_refs": ["paper:p1", "paper:p2"]}}


def case(name, group, intents, texts, *, context=None, local=False, slots=None, clarify=False, defer=False):
    return {"batch": f"readcmp7-{name}", "topic": group, "intents": list(intents), "texts": texts,
            "context": context or {}, "slots": slots or {}, "local": local, "clarify": clarify,
            "forbidden": [], "relation": None, "dependencies": ((0, 1),) if len(intents) == 2 else (),
            "focus_fallback": defer}


# Same selected sources and topics, but new sentence families and topics are held out.
HOLDOUT_PAIRS = (
    ("boundary", ("目前选着的两篇边界检测论文各怎么标出目标轮廓？逐篇说。",
                  "Give a separate account of the contour-labeling approach used in each of the two selected boundary papers."),
     ("目前选中的两篇边界检测论文是怎么区分轮廓的？把方法的出入列一下。",
      "Where do the selected boundary papers disagree on how contours should be labeled?")),
    ("quality-filter", ("把已选的两篇质检论文所述去重条件各捋一遍。",
                        "Outline each chosen quality-control paper's duplicate filtering criteria separately."),
     ("两篇已选质检论文的去重条件哪些一致、哪些相反？",
      "Identify agreement and disagreement in the duplicate filtering criteria of the two chosen studies.")),
    ("trajectory", ("请概括一下当前选中的文献。", "Please read the selected trajectory papers and recap their procedures individually."),
     ("对比一下当前选中的两篇文献的研究设置。", "Compare the methodology of the two selected trajectory papers.")),
    ("convergence", ("按两篇收敛分析论文各自的叙述，分开整理判停条件。",
                     "Make separate notes on the stopping rules in the selected convergence papers."),
     ("对照这两篇已选论文的判停条件，哪一处收敛判定不一样？",
      "Put the stopping conditions from the two selected papers side by side and highlight discrepancies.")),
    ("budget", ("读所选文献时，请把两个正文里给出的标注预算各自概括出来。",
                 "For the two selected annotation papers, give one brief budget summary per source."),
     ("对比当前所选两篇论文的实验设置。", "Please compare the experimental settings of the two selected annotation studies.")),
    ("noise", ("分别概述已选去噪论文所采用的增强顺序。",
                "Recount the order of noise augmentation described by each selected source."),
     ("对比两篇已选资料的去噪预处理，列一下步骤顺序的差别。",
      "Compare which augmentation steps are reordered across the selected denoising papers.")),
    ("selection", ("把所选两篇检索论文的查询筛选方法逐篇总结。",
                    "Give separate summaries of the query-screening steps in the selected retrieval papers."),
     ("两篇已选资料对查询的筛选准则有什么异同？",
      "Contrast the rules used by the selected studies to screen candidate queries.")),
    ("normalization", ("请帮我总结一下当前已选的文献。",
                        "Read the selected normalization papers and report what each author does."),
     ("比较当前已选两篇论文的方法。", "Contrast the methods of the two selected normalization papers.")),
    ("vision", ("这两篇所选图像论文各自用了哪些下采样设置？请分别概述。",
                 "List the downsampling settings for each selected vision paper in its own summary."),
     ("已选图像论文的降采样办法，哪些步骤一致哪些不一致？",
      "Compare the downsampling protocols in the selected vision papers, emphasizing the differences.")),
    ("alignment", ("阅读所选文章的匹配阶段，分两段讲清各自流程。",
                    "Describe the matching step in the selected alignment papers separately."),
     ("把选中的两篇对齐论文匹配流程相比较，具体说说差在哪里。",
      "How do the two chosen alignment papers differ in their matching stage?")),
    ("memory", ("概括当前已选的论文。", "Summarise each chosen memory-scaling paper's runtime assumptions separately."),
     ("比较一下当前所选论文的方法。", "Compare the current papers' memory assumptions and pinpoint a contrast.")),
    ("split", ("逐篇概括当前两篇已选文献划分训练与验证数据的方式。",
                "Summarize each selected data-splitting paper's protocol in a separate note."),
     ("对比两篇已选来源切分训练数据的思路，列出不相同的处理步骤。",
      "Compare the chosen sources' data split rules and distinguish their preprocessing steps.")),
)

CONTROLS = (
    case("control-count", "control", ("retrieve_sources",), (("帮我找九篇关于置信度温度的论文", "置信度温度"),
         ("Find nine papers about router calibration", "router calibration")), local=True,
         slots={0: {"query": "{q}", "output_requirements": {"count": 9}}}),
    case("control-retrieve", "control", ("retrieve_sources",), (("查找关于结构化负采样的文献", "结构化负采样"),
         ("Search for papers about spectral pooling", "spectral pooling")), local=True, slots={0: {"query": "{q}"}}),
    case("control-conversation", "control", ("answer_question",), ("上午好！", "Good afternoon."),
         local=True),
    case("control-concept", "control", ("answer_question",), ("什么是交叉验证？", "What does constrained decoding mean?"), local=True),
    case("control-read-material", "control", ("read_sources",), ("概括一下当前选中的项目材料。", "Summarize the selected project materials."),
         local=True, context=MATERIAL, slots={0: {"source_refs": ["material:m1"]}}),
    case("control-direct-comparison", "control", ("analyze_sources",), ("比较当前选中文献的研究设置。", "Contrast the selected papers' methods."),
         local=True, context=PAIR, slots=PAPER_REFS),
    case("control-material-missing", "control", ("read_sources",), ("请概括一下当前选中的项目材料。", "Summarise the project materials currently selected."),
         context=SINGLE_PAPER, clarify=True),
    case("control-one-paper", "control", ("analyze_sources",), ("比较所选文献的方法及其差别。", "Compare the two selected sources' protocols."),
         context=SINGLE_PAPER, clarify=True),
    case("control-ambiguous-pair", "control", ("analyze_sources",), ("比较一下当前已选两篇论文的研究设置。", "Contrast the experimental setups of two selected papers."),
         context=THREE_PAPERS, clarify=True),
    case("control-read-write", "control", ("read_sources", "draft_text"), ("读完已选论文再写摘要的开头。", "Summarize the selected articles, then draft the abstract opening."),
         context=PAIR, defer=True),
    case("control-compare-design", "control", ("analyze_sources", "design_experiment"), ("对比当前选中论文的数据增广，再据此设计对照组。",
         "Compare the selected papers' augmentation strategies and use those differences to propose a control study."), context=PAIR, defer=True),
    case("control-interpret-results", "control", ("interpret_results",), ("两组实际测得的 F1 是 0.81 和 0.79，帮我解读。", "Make sense of measured recall values 57% and 62%.")),
    case("control-only-design", "control", ("design_experiment",), ("还没跑实验，给验证融合策略的对照方案。", "Set up a prospective trial for the new shuffle policy.")),
    case("control-context", "control", ("analyze_sources",), ("继续用上回那两篇，这次改看筛选规则。", "Use the sources from our prior comparison and review their stopping rules."), defer=True),
    case("control-search-period", "control", ("retrieve_sources",), ("找五篇关于近三年试验对照建模的论文", "Find six papers on interpolation published since 2024.")),
    case("control-compile", "control", ("compile_document",), ("编译 comparative-appendix.tex 预览", "Compile routing-experiments.tex into a PDF.")),
)

HOLDOUT = [
    case(f"{name}-{group}", group, intents, texts, local=True, context=PAIR, slots=PAPER_REFS)
    for name, reading, comparing in HOLDOUT_PAIRS
    for group, intents, texts in (("read", ("read_sources",), reading), ("compare", ("analyze_sources",), comparing))
] + list(CONTROLS)

"""Matched-topic training contrasts and a fresh four-way comparison holdout."""

READ_TOPICS = (
    ("稀疏索引", "sparse indexing"), ("语音对齐", "speech alignment"),
    ("跨域校准", "cross-domain calibration"), ("主动标注", "active labeling"),
)
DESIGN_TOPICS = (
    ("蒸馏温度", "distillation temperature"), ("样本选择", "sample selection"),
    ("梯度裁剪", "gradient clipping"), ("跨窗口融合", "cross-window fusion"),
)

# Each pair uses the same topics, source context in the language, and similar nouns.
# Only the requested outcome changes between the two sets of templates.
TRAINING = (
    ("read", ("read_sources",), False, READ_TOPICS, (
        "所选论文都讨论{zh}，请逐篇概述各自用的方法。",
        "阅读已选文献里对{zh}的描述，分别总结每篇的主要设置。",
        "请梳理两篇选中文献的{zh}章节，为每一篇写一条摘要。",
        "根据已选来源，逐篇说明{zh}论文所采用的研究流程。",
        "Summarize the method of each selected paper on {en} separately.",
        "Read the selected sources about {en} and give each paper its own short summary.",
        "Outline the setup described by each chosen study of {en}, one paper at a time.",
        "For every selected paper on {en}, report the method that the authors describe.",
    )),
    ("compare", ("analyze_sources",), False, READ_TOPICS, (
        "所选论文都讨论{zh}，请对照各自方法的共同点和不同点。",
        "比较已选文献里对{zh}的描述，指出两篇的主要设置在哪里不一样。",
        "请并排比较两篇选中文献的{zh}章节，说明彼此的差异。",
        "根据同样的已选来源，比较{zh}论文所采用的研究流程。",
        "Contrast the methods of the selected papers on {en} and explain their differences.",
        "Compare the selected sources about {en}, focusing on what differs across papers.",
        "Put the chosen studies' setups for {en} side by side and identify the shared and distinct choices.",
        "Across the selected papers on {en}, compare which method choices agree and which diverge.",
    )),
    ("design", ("design_experiment",), False, DESIGN_TOPICS, (
        "为{zh}设计一个对照实验，列出处理组、对照组和观测指标。",
        "拟定检验{zh}的方案，明确变量的取值、基线和重复次数。",
        "帮我规划比较{zh}方案的实验设置，包括控制因素与测量步骤。",
        "安排评估{zh}的试验，输出分组及指标清单。",
        "Design a study on {en} and list the treatment groups and outcome measures.",
        "Propose an experimental protocol for {en}, including the controls and replication count.",
        "Plan the experiment for {en}, with the variables and measurement steps spelled out.",
        "Lay out the benchmark arms and metrics needed to measure the effect of {en}.",
    )),
    ("design_write", ("design_experiment", "draft_text"), True, DESIGN_TOPICS, (
        "为{zh}设计一个对照实验，列出组别和指标，然后据此写论文的实验小节。",
        "拟定检验{zh}的实验方案，把方案确定好后起草论文的方法段落。",
        "帮我规划比较{zh}方案的实验设置，并把这些设置组织成论文初稿的一节。",
        "先安排评估{zh}的试验，再用分组与指标撰写论文附录的说明。",
        "Design a study on {en} with treatment groups and outcome measures, then draft the experiment section for the paper.",
        "Propose an experimental protocol for {en} and use the finished plan to write a manuscript methods paragraph.",
        "Plan the experiment for {en} and turn the design into prose for my paper.",
        "Lay out the benchmark arms and metrics for {en}, then write the corresponding manuscript subsection.",
    )),
)


def case(name, group, intents, texts, *, context=None, local=False, slots=None, clarify=False):
    return {"batch": f"contrast6-{name}", "topic": group, "intents": list(intents), "texts": texts,
            "context": context or {}, "slots": slots or {}, "local": local, "clarify": clarify,
            "forbidden": [], "relation": None, "dependencies": ((0, 1),) if len(intents) == 2 else (),
            "focus_fallback": group == "design_write"}


PAIR = {"selected_paper_ids": ["p1", "p2"]}
ONE = {"selected_paper_ids": ["p1"]}
THREE = {"selected_paper_ids": ["p1", "p2", "p3"]}
MATERIAL = {"selected_material_ids": ["m1"]}
PAPER_REFS = {0: {"source_refs": ["paper:p1", "paper:p2"]}}

# Each item supplies a Chinese and an English request for both interpretations of one topic.
READ_COMPARE_PAIRS = (
    ("taxonomy", ("读一下已选的实体分类论文，分别概述每篇的标签设计。", "Outline each selected entity-typing paper's tag scheme individually."),
     ("把两篇已选实体分类论文的标签体系并排，指出哪些标注维度不同。", "Contrast the tag schemes of the two selected entity-typing papers.")),
    ("gating", ("请概括每篇已选门控论文如何控制专家激活。", "Give me one recap per selected gating paper on how it activates experts."),
     ("比较所选门控论文的专家激活策略，说明它们在哪些条件下分歧。", "Across these selected papers, compare when each gating method activates an expert.")),
    ("evaluation", ("逐篇总结所选事件抽取文章的评价标准。", "Describe the evaluation protocol in each selected event-extraction study separately."),
     ("对照两篇事件抽取文章的评价标准，指出它们使用的指标有什么不同。", "Show where the chosen event-extraction studies disagree on evaluation metrics.")),
    ("prompt-pooling", ("阅读已选文献里的提示池化部分，逐篇概括实现。", "Summarize the prompt-pooling implementation of each chosen source."),
     ("比较所选文献中的提示池化实现，重点找共同步骤与差异。", "Compare the prompt-pooling choices across the selected documents.")),
    ("partition", ("请分别讲一下这两篇已选论文怎样构造区域划分。", "Report how each selected paper defines its regions, in separate notes."),
     ("把两篇已选论文的区域划分方法放在一起比较。", "Compare how the selected studies partition regions, focusing on differences.")),
    ("graph-edges", ("请帮我概括所选论文。", "Please summarise the selected papers one by one."),
     ("对比当前所选论文的研究设置。", "Compare the methodology of the chosen graph-edge studies.")),
    ("layout", ("阅读一下已选的文献。", "Summarise the selected layout papers separately, without synthesizing them."),
     ("对比所选两篇论文的实验设置。", "Compare the two selected papers' layout evaluation settings.")),
    ("loss-weighting", ("每篇选中的论文各讲了哪些损失加权手段？分开概述。", "For each selected study, tell me which loss-weighting technique it reports."),
     ("两篇论文对损失加权的假设有什么区别？只对照所选来源。", "Contrast the assumptions behind loss weighting in the selected studies.")),
    ("dataset-curation", ("从已选资料逐篇提炼数据清理流程。", "Give separate summaries of the curation procedure in the selected papers."),
     ("对比两篇已选资料的数据清理流程，列出不同的筛选准则。", "Compare the selected papers' curation procedures and point out differing filters.")),
    ("calibration", ("概括所选的文献。", "Please read the selected calibration papers and recap each one separately."),
     ("比较当前已选论文的方法。", "Contrast the experimental settings of the two selected papers.")),
)

DESIGN_WRITE_PAIRS = (
    ("adaptive-retrieval", ("打算检验自适应召回门槛，怎样布置对照并固定查询条件？", "Plan a fair test of adaptive retrieval cutoffs with a shared query workload."),
     ("拟好自适应召回门槛的对照实验，确定后把方案写成论文方法节的一段。", "Plan a fair test of adaptive retrieval cutoffs and use the plan to write the methods paragraph.")),
    ("token-pruning", ("要验证 token 裁剪比例的影响，请给出不同档位与基准组。", "Choose benchmark arms for comparing token-pruning rates on accuracy."),
     ("先确定 token 裁剪的实验档位和基准，之后撰写可放进论文的实验方案。", "Choose the token-pruning comparison arms and then compose the experiment subsection from them.")),
    ("sparse-routing", ("如何设计消融来衡量路由稀疏度带来的影响？", "Build an ablation plan to measure the effect of routing sparsity."),
     ("请说明路由稀疏度该怎样做消融，并把最终安排起草成论文小节。", "Build an ablation for routing sparsity so you can draft an experimental section from it.")),
    ("speech-segments", ("想评估语音分段长度，帮我规划参数组合和需要记录的测量值。", "Specify the conditions and measurements for a future speech-segment length study."),
     ("规划语音分段长度的实验条件，然后依据这些条件给一版论文初稿的实验描述。", "Specify a speech-segment length study, then turn it into an experiment description for my draft.")),
    ("noise-robustness", ("要评估模型抗标签噪声，怎样安排不同污染比例和不加噪声的基线？", "Define a prospective experiment using a clean reference and several label-noise levels."),
     ("先设计抗标签噪声的实验分组，随后用这套设计写一段论文方法说明。", "Define the label-noise experiment first, and use its groups to write a methods paragraph afterward.")),
    ("window-size", ("准备测试窗口大小对推理时延的影响，请列出控制变量和重复安排。", "Set up a repeatable test of inference latency at different window lengths."),
     ("设计窗口大小的延迟对比，把步骤整理为可用于稿件的方法文字。", "Set up the window-length latency comparison and write the resulting protocol up for the manuscript.")),
    ("pretrain-source", ("我还没试替换预训练来源，请安排各试验分组和对比指标。", "Plan the groups and success criteria for swapping the pretraining source."),
     ("安排替换预训练来源的比较实验，以该计划为基础起草实验附录。", "Plan a comparison of pretraining sources as the basis for an experimental appendix you will draft.")),
    ("label-cost", ("想对比不同标注预算下的效果，给我一个重复采样的实验办法。", "Propose a repeated-sampling design to compare outcomes at different labeling budgets."),
     ("给一个标注预算的重复采样对照方案，再撰写论文中说明该方案的文字。", "Propose a repeated-sampling experiment for labeling budgets and draft the corresponding manuscript prose.")),
    ("train-test-gap", ("如何安排不同训练测试间隔的实验，才能检验时间漂移？", "Design the conditions needed to test temporal drift at different train-test gaps."),
     ("设计检验时间漂移的对照组，然后把试验写进论文的实验章节。", "Design conditions for temporal drift and then write the experimental part of the paper around that plan.")),
    ("data-mask", ("要验证数据遮挡强度是否影响稳定性，帮我设定处理条件。", "Lay out the treatment levels for a study of masking strength and stability."),
     ("帮我定下数据遮挡的处理条件，之后以这些条件起草论文里的实验设置。", "Lay out a masking-strength study and turn those conditions into a draft of the experiment setup section.")),
)

CONTROLS = (
    case("greeting", "control", ("answer_question",), ("晚安！", "Hey!"), local=True),
    case("concept", "control", ("answer_question",), ("什么是逆概率加权？", "What does rank pooling mean?"), local=True),
    case("search", "control", ("retrieve_sources",), (("检索关于视频指代分割的文献", "视频指代分割"),
         ("Find papers on quantile retrieval", "quantile retrieval")), local=True, slots={0: {"query": "{q}"}}),
    case("number-search", "control", ("retrieve_sources",), (("找七篇关于在线蒸馏的论文", "在线蒸馏"),
         ("Find seven papers about density-aware sampling", "density-aware sampling")), local=True,
         slots={0: {"query": "{q}", "output_requirements": {"count": 7}}}),
    case("read-one", "control", ("read_sources",), ("请帮我总结所选的论文！", "Read the selected paper, please."),
         local=True, context=ONE, slots={0: {"source_refs": ["paper:p1"]}}),
    case("project-read", "control", ("read_sources",), ("总结一下选中的项目材料。", "Read the selected project material."),
         local=True, context=MATERIAL, slots={0: {"source_refs": ["material:m1"]}}),
    case("compare-two", "control", ("analyze_sources",), ("比较所选文献的研究设置", "Contrast the methods of selected papers."),
         local=True, context=PAIR, slots=PAPER_REFS),
    case("concept-two", "control", ("answer_question",), ("什么是有限差分？", "What is posterior predictive checking?"), local=True),
    case("read-no-project-material", "control", ("read_sources",), ("帮我总结当前所选项目材料。", "Please read the selected project material."),
         context=ONE, clarify=True),
    case("compare-unspecified-pair", "control", ("analyze_sources",), ("对比当前已选两篇论文的研究设置。", "Compare the methodology of two of the selected papers."),
         context=THREE, clarify=True),
    case("search-extra-period", "control", ("retrieve_sources",), ("找两篇关于近五年图采样的论文", "Search for three papers on model calibration published since 2023.")),
    case("compile", "control", ("compile_document",), ("把 appendix-proof.tex 编译成预览。", "Generate a PDF from the ablation-notes.tex draft.")),
)


HOLDOUT = [
    case(f"{name}-{group}", group, intents, texts, local=True, context=PAIR, slots=PAPER_REFS)
    for name, reading, comparing in READ_COMPARE_PAIRS
    for group, intents, texts in (("read", ("read_sources",), reading), ("compare", ("analyze_sources",), comparing))
] + [
    case(f"{name}-{group}", group, intents, texts)
    for name, design, mixed in DESIGN_WRITE_PAIRS
    for group, intents, texts in (("design", ("design_experiment",), design), ("design_write", ("design_experiment", "draft_text"), mixed))
] + list(CONTROLS)

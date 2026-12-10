"""Grouped paraphrases and a separate CPU holdout for experiment and fallback."""

# The same topics teach both sides of the design versus interpretation distinction.
TOPIC_PAIRS = (
    {"zh": "梯度累积", "en": "gradient accumulation", "a": 68, "b": 72},
    {"zh": "低比特量化", "en": "low-bit quantization", "a": 39, "b": 44},
    {"zh": "多尺度融合", "en": "multi-scale fusion", "a": 81, "b": 84},
    {"zh": "标签校正", "en": "label correction", "a": 52, "b": 51},
)

# Training templates use four slot substitutions. Holdout requests below use different expression families.
TRAINING = {
    "design": (("design_experiment",), False, (
        "还没跑实验。怎么设置{zh}的对照组、评价指标和重复次数？",
        "为验证{zh}是否有效，请先给自变量和消融实验设置。",
        "打算研究{zh}的作用，拟定实验条件并规定每个条件要测什么。",
        "我还未收集{zh}数据。请帮助我确定可重复的实验流程。",
        "I have no measurements yet. Plan a controlled test of {en} and specify the baseline.",
        "Propose an ablation plan for {en}, including what to change and what to keep fixed.",
        "How should we set up the comparison groups before testing {en}?",
        "Before running anything, design a repeatable trial to assess the effect of {en}.",
    )),
    "interpret": (("interpret_results",), False, (
        "{zh}实验已经跑完，基线分数 {a}，改动后是 {b}，这组数据支持什么结论？",
        "我测得{zh}开关两种条件的召回率分别是 {a}% 和 {b}%，帮我解释差异。",
        "对照和实验组已经记录到 {a} 与 {b}。针对{zh}，怎么谨慎解释这些观测？",
        "读一下{zh}的实验结果。原模型是 {a}，新模型是 {b}，我应该怎样描述表现？",
        "I ran the experiment on {en}; the baseline scored {a} and the variant {b}. Interpret the outcome.",
        "The {en} trial is complete. Recall was {a}% and {b}% in the two setups. Explain the observed difference.",
        "What can I conclude from the measured {en} scores of {a} and {b}?",
        "Use these observed numbers, {a} and {b}, to explain the measured effect of {en}.",
    )),
    "retrieve-write": (("retrieve_sources", "draft_text"), True, (
        "先查{zh}的近期研究，用检索结果起草一段论文背景。",
        "检索{zh}的文章并基于结果撰写论文的相关工作。",
        "Look up studies on {en} and then draft the literature background using those sources.",
        "Start by finding papers about {en}; use them afterward to write a related-work paragraph.",
    )),
    "analyze-design": (("analyze_sources", "design_experiment"), True, (
        "比较已选论文中{zh}的实验手法，再用差异设计一套对照实验。",
        "先对比选中文献的{zh}设置，然后给我一套新的验证方案。",
        "Compare the selected studies' treatments of {en}, then design a control study informed by the comparison.",
        "First contrast the experimental setups for {en} in the chosen papers. Next prepare a new ablation plan.",
    )),
    "contextual-design": (("design_experiment",), True, (
        "沿用上一轮那个方案，只把前面定的自变量换成{zh}。",
        "照刚才说的分组继续，把{zh}加进其中一组。",
        "Keep the setup from before but substitute {en} for the earlier variable.",
        "Continue that plan using {en} in place of the factor we picked earlier.",
    )),
    "contextual-interpret": (("interpret_results",), True, (
        "接着上面的结果做解读，{zh}那组的 {b} 是更新值。",
        "沿用刚才的比较口径，重新解释{zh}那一列。",
        "Use the same interpretation as before with {b} as the new measurement for {en}.",
        "Revisit our earlier interpretation and focus on the {en} row this time.",
    )),
}


def cases(batch, topic, intents, texts, *, fallback=False, local=False, context=None, relation=None, clarify=False):
    return {"batch": batch, "topic": topic, "intents": list(intents), "texts": texts, "context": context or {},
            "slots": {}, "local": local, "clarify": clarify, "forbidden": [], "relation": relation,
            "dependencies": ((0, 1),) if len(intents) == 2 else (), "focus_fallback": fallback}


PAIR = {"selected_paper_ids": ["p1", "p2"]}
MATERIAL = {"selected_material_ids": ["m1"]}

HOLDOUT = (
    # 12 design requests and 12 interpretation requests, with paired subject matter.
    cases("focus4-design-stratify", "design", ("design_experiment",), (
        "想验证分层采样能否改善尾部类别，有哪些对照条件值得安排？",
        "Which groups would isolate the effect of stratified sampling on rare classes?")),
    cases("focus4-design-latency", "design", ("design_experiment",), (
        "计划评估动态缓存，要控制哪些因素才能把延迟变化归因给缓存？",
        "We need to measure a caching change. Lay out a benchmark protocol to isolate its latency impact.")),
    cases("focus4-design-robustness", "design", ("design_experiment",), (
        "要测试模型耐受噪声的程度，帮我确定扰动等级及每级试验条件。",
        "Help choose the perturbation strengths and replicates for a noise-robustness study.")),
    cases("focus4-design-recall", "design", ("design_experiment",), (
        "准备检查剪枝比例对召回的影响，怎样安排比例梯度和不剪枝组？",
        "How would you vary pruning rates to estimate their effect on recall in a future study?")),
    cases("focus4-design-splits", "design", ("design_experiment",), (
        "我还没试按时间切分数据。如何比较随机切分和时间切分对泛化估计的影响？",
        "Suggest a study comparing random versus chronological splits for generalization estimates.")),
    cases("focus4-design-temperature", "design", ("design_experiment",), (
        "想研究温度缩放是否随类别数改变，拟一个包含重复试验的验证办法。",
        "How should I test whether the calibration benefit of temperature scaling depends on the number of classes?")),
    cases("focus4-observed-stratify", "interpret", ("interpret_results",), (
        "已经测过分层采样，尾部召回 42% 变为 54%，总体准确率维持 77%，能下什么结论？",
        "Rare-class recall rose from 42% to 54% while overall accuracy stayed at 77%. Explain what this sampling result supports.")),
    cases("focus4-observed-latency", "interpret", ("interpret_results",), (
        "动态缓存跑完三轮，中位延迟低了，但最慢 1% 从 63ms 到 80ms。怎样解释？",
        "Our cache improved median response time, yet p99 increased from 63 to 80 ms. Help interpret the result.")),
    cases("focus4-observed-robustness", "interpret", ("interpret_results",), (
        "在轻度、中度、重度噪声下测得准确率 91、82、61，怎样说明耐受性的变化？",
        "Measured accuracy was 91, 82, and 61 at the three noise levels. What does that pattern imply about robustness?")),
    cases("focus4-observed-recall", "interpret", ("interpret_results",), (
        "剪枝 10% 时召回 0.83，剪到 30% 时召回 0.71，帮我解读已有测量。",
        "We observed recall of 0.83 with 10% pruning and 0.71 with 30%. Interpret the evidence.")),
    cases("focus4-observed-splits", "interpret", ("interpret_results",), (
        "随机切分验证得分 0.88，改按时间切分后是 0.74，这两次结果该怎么解释？",
        "Validation scored .88 on a random split and .74 on a chronological one. What can we infer from those results?")),
    cases("focus4-observed-temperature", "interpret", ("interpret_results",), (
        "温度缩放把 5 类数据 ECE 从 0.09 降为 0.05，20 类只从 0.12 降到 0.11，解释这组对比。",
        "Scaling lowered observed ECE by .04 in the five-class run and .01 with twenty classes. What can we conclude?")),
    # Composite requests and single actions whose referents require the previous turn.
    cases("focus4-mixed-draft-after-retrieval", "compound", ("retrieve_sources", "draft_text"), (
        "检索开放词汇分割的研究作为材料，在此基础上为综述起草开头。",
        "Find benchmark papers for speech alignment so you can write the opening of my survey afterward."), fallback=True),
    cases("focus4-mixed-compare-then-test", "compound", ("analyze_sources", "design_experiment"), (
        "先找出选中文献在统一解码方式上的差别，依据差别拟定下一组对照实验。",
        "Identify how the chosen papers differ in their sampling strategy and build an experiment to test that difference."), fallback=True, context=PAIR),
    cases("focus4-mixed-interpret-revise", "compound", ("interpret_results", "revise_text"), (
        "先解释树模型 AUC 从 .79 到 .81 说明什么，再把原句‘优势显著’改成更审慎的表述。",
        "Explain the two measured scores, 62 and 66, before revising my draft claim that the improvement was decisive."), fallback=True),
    cases("focus4-mixed-read-draft", "compound", ("read_sources", "draft_text"), (
        "读完所选项目材料后，把它的主张写成论文引言的一小段。",
        "Read the selected project document, then use its central claim to draft an introduction paragraph."), fallback=True, context=MATERIAL),
    cases("focus4-mixed-experiment-report", "compound", ("design_experiment", "draft_text"), (
        "请给评估快速适配的实验安排，随后把计划写成论文的实验小节。",
        "Create an experiment for rapid adaptation, then turn the plan into a manuscript methods section."), fallback=True),
    cases("focus4-mixed-retrieve-analyze", "compound", ("retrieve_sources", "analyze_sources"), (
        "找软提示学习相关论文，拿到后比较它们的编码器设计。",
        "Locate work on temporal sampling and compare the architectures in the retrieved papers."), fallback=True),
    cases("focus4-context-continue", "context", ("answer_question",), (
        "刚才说到一半的继续往下做。",
        "Could you carry on from the point we paused at?"), fallback=True, relation="uncertain", clarify=True),
    cases("focus4-context-change-setting", "context", ("design_experiment",), (
        "把前一版那条保留，另一组只改成随机遮挡。",
        "For the earlier design, keep the controls and swap its intervention for random masking."), fallback=True, relation="refine"),
    cases("focus4-context-updated-number", "context", ("interpret_results",), (
        "按上面的结果解读继续，第二张表末列的数字换成 0.68。",
        "Continue your readout of our prior table with .68 substituted in its last column."), fallback=True, relation="refine"),
    cases("focus4-context-same-sources", "context", ("analyze_sources",), (
        "上一轮那两篇仍然用，这次换成对照它们的初始化。",
        "Stay with the earlier pair and compare their initialization this time."), fallback=True, relation="refine"),
    cases("focus4-context-repeat-format", "context", ("answer_question",), (
        "沿用你刚才的讲法，把后面那一个也讲一下。",
        "Explain the other one too, in the same style as before."), fallback=True, relation="continue"),
    cases("focus4-context-same-draft", "context", ("revise_text",), (
        "按前面给的风格，把那一段再压缩一点。",
        "Keep the earlier draft's tone and condense that paragraph once more."), fallback=True, relation="refine"),
    # Controls include accepted standalone requests and out-of-scope single actions.
    cases("focus4-control-concept", "control", ("answer_question",), (
        "什么是标签平滑？", "What is model distillation?"), local=True),
    cases("focus4-control-concept-2", "control", ("answer_question",), (
        "什么是随机种子？", "What does early stopping mean?"), local=True),
    cases("focus4-control-retrieve", "control", ("retrieve_sources",), (
        "找关于蒙特卡洛树搜索的论文", "Find papers about ranking regularization"), local=True),
    cases("focus4-control-count", "control", ("retrieve_sources",), (
        "找四篇关于弱监督检测的论文", "Find nine papers on contrastive clustering"), local=True),
    cases("focus4-control-material", "control", ("read_sources",), (
        "概括一下当前已选的项目材料", "总结当前所选项目材料"), local=True, context=MATERIAL),
    cases("focus4-control-compare", "control", ("analyze_sources",), (
        "比较所选两篇文献的实验设置", "Compare the experimental settings of the selected papers"), local=True, context=PAIR),
    cases("focus4-control-writing", "control", ("draft_text",), (
        "帮我起草一段论文的局限性说明，主题是视频分割。", "Write a short abstract for my paper on language modeling.")),
    cases("focus4-control-compile", "control", ("compile_document",), (
        "编译 method-proof.tex 并生成 PDF", "Compile supplementary-notes.tex.")),
)

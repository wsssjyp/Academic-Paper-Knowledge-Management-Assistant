"""Frozen V4/V5 comparison set, authored after both training sets were finalized."""


def case(name, group, intents, variants, *, local=False, context=None, slots=None, clarify=False, relation=None):
    return {
        "batch": f"focus5-holdout-{name}", "topic": group, "intents": list(intents), "texts": variants,
        "local": local, "context": context or {}, "slots": slots or {}, "clarify": clarify,
        "relation": relation, "forbidden": [], "dependencies": ((0, 1),) if len(intents) == 2 else (),
        "focus_fallback": group in {"compound", "context"},
    }


PAPER = {"selected_paper_ids": ["p1"]}
PAIR = {"selected_paper_ids": ["p1", "p2"]}
MATERIAL = {"selected_material_ids": ["m1"]}
PAST_EXPERIMENT = {"recent_messages": [
    {"id": "past-study", "role": "user", "text": "规划比较滑动窗口和分段窗口的测量。"},
    {"id": "past-answer", "role": "assistant", "text": "可统一负载，分别测两种窗口的召回率与耗时。"},
]}
PAST_TABLE = {"recent_messages": [
    {"id": "past-table", "role": "user", "text": "表里模型 A 在两个噪声水平上的准确率为 85% 和 62%。"},
    {"id": "past-readout", "role": "assistant", "text": "按扰动水平分层解读，重点看精度降幅。"},
]}
PAST_PAPERS = {**PAIR, "recent_messages": [
    {"id": "past-paper-pair", "role": "user", "text": "刚选了两篇论文，请比较它们的训练数据构造。"},
]}


HOLDOUT = (
    # Experiment pairs share subject matter, with prospective design and observed outcomes kept distinct.
    case("design-cache-placement", "design", ("design_experiment",), (
        "打算评估向量缓存放在哪一层更省内存，给出比较条件和需要固定的量。",
        "Set up a study of where to place the embedding cache so peak memory can be compared fairly.")),
    case("design-perturbation-order", "design", ("design_experiment",), (
        "为了验证增强顺序是否影响分类表现，怎样安排互换顺序和保持不变的实验组？",
        "Devise a way to measure the effect of augmentation order by varying the order across otherwise identical groups.")),
    case("design-loss-balance", "design", ("design_experiment",), (
        "要测对齐损失系数对小样本效果的作用，哪些系数档位和固定项更合适？",
        "Propose a small-study grid for the alignment-loss weight and identify the settings to hold constant.")),
    case("design-calibration-size", "design", ("design_experiment",), (
        "准备考察校准集大小与误差的关系，怎样设计抽样和评估过程？",
        "Plan how to vary the amount of calibration data and assess the effect on prediction error.")),
    case("design-index-recall", "design", ("design_experiment",), (
        "我想比较两种索引参数对召回的影响，怎么规定同一批查询、停止条件和评估指标？",
        "How would you structure a benchmark to compare two index configurations on recall using the same queries?")),
    case("design-solver-drift", "design", ("design_experiment",), (
        "怀疑求解器升级会改变稳定性，如何规划多组随机种子和对比条件？",
        "Define a repeatable comparison to test whether a solver upgrade changes stability across seeds.")),
    case("design-label-agreement", "design", ("design_experiment",), (
        "想测两个标注指南对一致性的作用，怎样分配标注员和题目才能比较公平？",
        "Design a study comparing annotation instructions while balancing raters and items.")),
    case("design-chunk-size", "design", ("design_experiment",), (
        "打算测分段长度是否影响检索质量，请规划尺度、基准以及重复实验。",
        "Propose an experiment varying chunk length and keeping the document collection fixed.")),
    case("interpret-cache-placement", "interpret", ("interpret_results",), (
        "向量缓存改放第一层后，显存由 3.1GB 到 2.7GB，耗时变长了 6ms，这批结果说明什么？",
        "Moving the embedding cache reduced peak memory from 3.1 GB to 2.7 GB but added six milliseconds. Interpret that result.")),
    case("interpret-augmentation-order", "interpret", ("interpret_results",), (
        "两种增强顺序都已跑过，宏平均 F1 是 .72 与 .75，方差分别 .01 与 .04，这组数据怎么读？",
        "The two augmentation orders yielded macro F1 of .72 and .75 with variances .01 and .04. Explain the evidence.")),
    case("interpret-loss-balance", "interpret", ("interpret_results",), (
        "对齐损失权重取 0.2 与 0.8，实测小样本准确率分别 68 和 64，怎样写结论？",
        "Few-shot accuracy measured 68 with loss weight .2 and 64 with .8. How should I interpret those measurements?")),
    case("interpret-calibration-size", "interpret", ("interpret_results",), (
        "校准集扩大三倍后 ECE 由 .12 到 .08，精度小跌 .01，帮我解读已有结果。",
        "Tripling the calibration set lowered observed ECE from .12 to .08 and accuracy by .01. Explain the findings.")),
    case("interpret-index-recall", "interpret", ("interpret_results",), (
        "在同样查询下两种索引的召回率是 .84 和 .86，延迟中位数却差了 12ms，如何解读？",
        "The index configurations reached recall of .84 and .86 but differed by 12 ms in median time. Interpret the trade-off.")),
    case("interpret-solver-drift", "interpret", ("interpret_results",), (
        "升级前五个种子的标准差 .02，升级后 .06，均值没动。从实测怎么看稳定性？",
        "Across five seeds, the new solver left the mean unchanged and raised standard deviation from .02 to .06. What do these results suggest?")),
    case("interpret-label-agreement", "interpret", ("interpret_results",), (
        "新版标注指南把一致性从 .59 提到 .72，但一组题上仍是 .40，怎样解释这个差异？",
        "Rater agreement rose from .59 to .72 with the new instructions, but one item group stayed at .40. Explain that pattern.")),
    case("interpret-chunk-size", "interpret", ("interpret_results",), (
        "三种分段长度实测命中率 .61、.70、.63，能得出什么结论？",
        "Three chunk sizes produced measured hit rates of .61, .70, and .63. Help me interpret the pattern.")),

    # The two actions are both required even when embedded in a purpose clause.
    case("compound-find-justify", "compound", ("retrieve_sources", "draft_text"), (
        "为讨论低秩检索的可解释性写一段背景，先找到可引用的论文再落笔。",
        "Find relevant evidence on selective routing so the related-work paragraph you draft can cite it.")),
    case("compound-compare-design", "compound", ("analyze_sources", "design_experiment"), (
        "对照选中论文构造词表的办法，从差异里挑一个变量来安排实验。",
        "Use a comparison of vocabulary construction in the selected papers to frame a testable study."), context=PAIR),
    case("compound-interpret-edit", "compound", ("interpret_results", "revise_text"), (
        "分层指标从 .65 到 .66。请说明差值的含义，并把稿中‘提升明显’修成证据支持的措辞。",
        "Make sense of the recall scores .65 and .66, and update my conclusion about a convincing gain to match the data.")),
    case("compound-read-draft", "compound", ("read_sources", "draft_text"), (
        "先从所选项目资料提炼研究动机，再把动机写进论文摘要。",
        "Extract the motivation from the selected project material and write an abstract sentence using it."), context=MATERIAL),
    case("compound-design-write", "compound", ("design_experiment", "draft_text"), (
        "为检查时序数据泄漏拟定对照实验，并整理成给论文附录用的方案说明。",
        "Devise a temporal-leakage study and produce a methods paragraph describing the proposed protocol.")),
    case("compound-find-analyze", "compound", ("retrieve_sources", "analyze_sources"), (
        "帮我找漏斗采样的研究，并比较找到的论文各用什么负例策略。",
        "Pull together papers on constrained sampling and contrast their choices of training negatives.")),
    case("compound-read-interpret", "compound", ("read_sources", "interpret_results"), (
        "先从所选材料提取评估口径，再按这个口径解释我测出的剪枝后 F1 下降 0.4。",
        "Read the evaluation definition in the selected material, then use it to explain the measured F1 drop of 0.4."), context=MATERIAL),
    case("compound-interpret-design", "compound", ("interpret_results", "design_experiment"), (
        "我观察到随机切分比时间切分高 0.1，先解释这次结果，再给一个能验证原因的后续实验。",
        "Explain the observed gap of .1 between the splits and design a follow-up study to test its cause.")),

    # A standalone copy of each current turn is insufficient to resolve the request.
    case("context-paused-task", "context", ("answer_question",), (
        "你刚才停在哪里就从哪里继续。",
        "Resume the part you left unfinished."), clarify=True, relation="uncertain"),
    case("context-substitute-group", "context", ("design_experiment",), (
        "上回定的第一组别动，后一组把它换成指数窗口。",
        "Retain that first group from our plan. For the other one, use an exponential window instead."),
        context=PAST_EXPERIMENT, relation="refine"),
    case("context-change-table", "context", ("interpret_results",), (
        "刚那行的末项其实是 73%，照刚才的口径再解读一遍。",
        "The last entry in that row should be 73 percent. Revisit your readout with the corrected value."),
        context=PAST_TABLE, relation="refine"),
    case("context-other-paper-feature", "context", ("analyze_sources",), (
        "来源还按上一轮那两个，这回只说它们的归一化做法。",
        "Stick with the earlier pair, but discuss how their normalization differs this round."),
        context=PAST_PAPERS, relation="refine"),
    case("context-style-reference", "context", ("answer_question",), (
        "后一个也按你刚刚的解释方式来。",
        "Use the explanation style from your last answer for the remaining one as well."), relation="continue"),
    case("context-rewrite-referent", "context", ("revise_text",), (
        "还保留前面那句的意思，只把第二个说法润色一下。",
        "Polish the second version above while keeping the point you made in the first."), relation="refine"),
    case("context-count-reference", "context", ("retrieve_sources",), (
        "照刚才定的主题补两篇就行，别换方向。",
        "Two more on the theme we already settled on, please."), relation="continue"),
    case("context-unanswered-item", "context", ("answer_question",), (
        "前面剩下的问题现在继续答一下。",
        "Please address the outstanding item from before."), clarify=True, relation="uncertain"),

    # Locally eligible standalone controls and four nearby families requiring fallback.
    case("control-greeting", "control", ("answer_question",), ("下午好！", "Good evening!"), local=True),
    case("control-concept", "control", ("answer_question",), ("什么是校准曲线？", "What is sparse attention?"), local=True),
    case("control-term", "control", ("answer_question",), ("请解释什么是因果掩码？", "What does heteroscedasticity mean?"), local=True),
    case("control-search-basic", "control", ("retrieve_sources",), (("帮我检索关于双塔蒸馏的文献", "双塔蒸馏"),
         ("Search for papers on cache admission", "cache admission")), local=True, slots={0: {"query": "{q}"}}),
    case("control-count-5", "control", ("retrieve_sources",), (("请找五篇关于潜变量搜索的论文", "潜变量搜索"),
         ("Look for five papers about late interaction", "late interaction")), local=True,
         slots={0: {"query": "{q}", "output_requirements": {"count": 5}}}),
    case("control-count-8", "control", ("retrieve_sources",), (("找关于多窗口对齐的八篇文献", "多窗口对齐"),
         ("Find eight papers on token mixing", "token mixing")), local=True,
         slots={0: {"query": "{q}", "output_requirements": {"count": 8}}}),
    case("control-read-paper", "control", ("read_sources",), ("总结一下已选文献。", "Please read the selected paper."),
         local=True, context=PAPER, slots={0: {"source_refs": ["paper:p1"]}}),
    case("control-read-material", "control", ("read_sources",), ("请概括当前所选的项目材料。", "Summarize the selected materials."),
         local=True, context=MATERIAL, slots={0: {"source_refs": ["material:m1"]}}),
    case("control-compare-methods", "control", ("analyze_sources",), ("比较当前已选文献的方法", "Contrast the methodology of selected papers."),
         local=True, context=PAIR, slots={0: {"source_refs": ["paper:p1", "paper:p2"]}}),
    case("control-compare-two", "control", ("analyze_sources",), ("对比当前选中的两篇论文的方法", "Contrast the two selected papers."),
         local=True, context=PAIR, slots={0: {"source_refs": ["paper:p1", "paper:p2"]}}),
    case("control-search-basic-2", "control", ("retrieve_sources",), (("搜索一下关于位宽分配的论文", "位宽分配"),
         ("Look for literature about adaptive batching", "adaptive batching")), local=True, slots={0: {"query": "{q}"}}),
    case("control-concept-2", "control", ("answer_question",), ("什么是极大似然估计？", "What is negative sampling?"), local=True),
    case("control-missing-material", "control", ("read_sources",), ("总结一下已选的项目材料。", "Read the selected project materials."),
         context=PAPER, clarify=True),
    case("control-single-for-compare", "control", ("analyze_sources",), ("对比当前所选的两篇论文的方法", "Contrast the methods of the two selected papers."),
         context=PAPER, clarify=True),
    case("control-recent-filter", "control", ("retrieve_sources",), ("找四篇关于近三年概念瓶颈模型的论文", "Look for two papers about offline pruning published since 2021.")),
    case("control-compile", "control", ("compile_document",), ("编译 appendix-table.tex 为 PDF", "Compile overview-notes.tex into a PDF.")),
)

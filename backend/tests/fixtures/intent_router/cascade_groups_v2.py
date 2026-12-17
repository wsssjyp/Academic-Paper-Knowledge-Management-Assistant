"""Versioned evaluation. The first benchmark's holdout stays outside this dataset."""
from pathlib import Path
import runpy


base = runpy.run_path(str(Path(__file__).with_name("cascade_groups.py")))
group = base["group"]
PAPER, PAIR, MATERIAL = (base[name] for name in ("PAPER", "PAIR", "MATERIAL"))
THREE_PAPERS = {"selected_paper_ids": ["p1", "p2", "p3"]}
PAPER_AND_MATERIAL = {**PAIR, **MATERIAL}

# English sentence frames with native English topics for every label, including confusable labels.
EN_TOPICS = ("Bayesian optimization", "weak supervision", "knowledge distillation", "graph attention",
             "image retrieval", "representation learning", "masked prediction", "calibration error",
             "distribution shift", "class imbalance")
EN_TRAIN = {
    "answer_question": ("What is the intuition behind {q}?", "What is meant by {q}?", "Explain the idea of {q} to a beginner",
                        "What does the term {q} refer to?", "How does {q} work in practice?", "Give a plain-language definition of {q}"),
    "retrieve_sources": ("Find research papers about using {q}", "Find academic papers on the topic of {q}",
                         "Search for papers on recent research into {q}", "Look for literature on using {q}",
                         "Find five papers on the application of {q}", "Search for research articles that study {q}"),
    "read_sources": ("Summarize the selected paper on {q}", "Read the chosen source about {q}",
                     "Summarise the selected project notes on {q}", "Give a summary of the supplied paper about {q}",
                     "Read and recap the selected source on {q}", "Outline the main points of the provided notes about {q}"),
    "analyze_sources": ("Compare methods used in the selected papers on {q}", "Contrast the selected papers about {q}",
                        "Compare assumptions across the chosen {q} sources", "Contrast the experimental settings of the papers about {q}",
                        "Explain the methodological differences between the selected {q} papers", "Compare how the supplied studies approach {q}"),
    "draft_text": ("Write a related-work paragraph on {q}", "Draft the introduction for my paper on {q}",
                   "Write a literature review section covering {q}", "Draft an abstract about our study of {q}",
                   "Compose a new discussion section for the {q} manuscript", "Draft a thesis background paragraph about {q}"),
    "revise_text": ("Edit our existing paragraph on {q}", "Revise the supplied text about {q} for clarity",
                    "Polish this draft section on {q}", "Rewrite the existing paragraph about {q} more formally",
                    "Shorten the current explanation of {q} in the manuscript", "Rephrase my draft statement about {q}"),
    "design_experiment": ("Design an experiment to evaluate {q}", "Propose a control group for testing {q}",
                          "Plan an ablation study for {q}", "Which conditions should I include in an experiment about {q}?",
                          "Outline the comparison protocol for a {q} experiment", "Design the test conditions and baselines for {q}"),
    "interpret_results": ("Interpret the reported accuracy for {q}", "What do our measured scores say about {q}?",
                          "Explain the variation across these {q} results", "Assess whether these measurements support our {q} claim",
                          "Interpret the relative ranking of the {q} methods", "Help me interpret the numbers from my {q} trial"),
    "workspace_analyze": ("Count records in the local {q} workspace file", "Inspect the {q} CSV in my workspace",
                          "Analyze the local log for the {q} run", "Count warnings in the workspace log for {q}",
                          "Extract aggregate counts from the local {q} output", "Check the workspace results file for {q} for missing values"),
    "compile_document": ("Compile the LaTeX draft for {q}", "Build the PDF preview for my {q} manuscript",
                         "Compile the current paper about {q} to PDF", "Run the LaTeX build on the {q} manuscript",
                         "Generate a compiled PDF for the draft on {q}", "Rebuild the typeset version of my {q} draft"),
    "unsupported": ("Email the manuscript on {q} to my advisor", "Start a remote training job for {q}",
                    "Submit my {q} article through the conference portal", "Pay the publication charge for the {q} paper",
                    "Call the editor about my {q} submission", "Send my collaborator a calendar invite about {q}"),
}
TRAIN_SETS = (("original", base["TOPICS"], base["TRAIN"]), ("english", EN_TOPICS, EN_TRAIN))


def reading(batch, texts, context, *, local=True):
    ids = ([f"material:{x}" for x in context["selected_material_ids"]] if context == MATERIAL else ["paper:p1"])
    return group(batch, "read_sources", texts, context=context, slots={0: {"source_refs": ids}}, local=local)


def counted(batch, examples, count):
    return group(batch, "retrieve_sources", examples,
                 slots={0: {"query": "{q}", "output_requirements": {"count": count}}}, local=True)


def comparing(batch, texts, context=PAIR, *, local=True):
    ids = [f"paper:{x}" for x in context["selected_paper_ids"]]
    return group(batch, "analyze_sources", texts, context=context, slots={0: {"source_refs": ids}}, local=local)


VALIDATION = [
    group("val2-social-evening", "answer_question", ("晚上好！", "再见～"), local=True),
    reading("val2-scope-outline", ("总结所选项目材料", "概括选中的项目材料"), MATERIAL),
    reading("val2-en-paper", ("Read the selected paper.", "Summarise selected papers"), PAPER),
    counted("val2-two-before", (("找两篇关于领域泛化的论文", "领域泛化"), ("检索 2 篇关于偏差校正的文献", "偏差校正")), 2),
    counted("val2-four-english", (("find four papers on ranking loss", "ranking loss"), ("look for 4 papers about transfer attacks", "transfer attacks")), 4),
    comparing("val2-method-explicit", ("比较已选的两篇论文的方法", "对比选中文献的实验设置")),
    comparing("val2-polite-compare", ("请帮我对比选中的文献", "Please compare the selected papers.")),
    group("val2-definition", "answer_question", ("What is concept bottleneck modeling?", "What is a random forest?"), local=True),
    group("val2-unquantified-en", "retrieve_sources", (("Find papers about inductive bias", "inductive bias"), ("Look for literature on rank collapse", "rank collapse")),
          slots={0: {"query": "{q}"}}, local=True),
    group("val2-compound-retrieval", "retrieve_sources+draft_text", ("找五篇模型选择论文，再写篇综述", "Find papers about metric learning, then draft a summary."), dependencies=((0, 1),)),
    group("val2-read-extra-constraints", "read_sources", ("禁止搜索，概括我选的项目材料", "不要检索，只总结已选材料"), context=MATERIAL, forbidden=("search",)),
    group("val2-missing-pair", "analyze_sources", ("比较选中的两篇论文的方法", "Compare two selected papers"), context=PAPER, clarify=True),
    group("val2-draft-methods", "draft_text", ("Write a methods section on subword training.", "起草一段稀疏注意力论文的贡献")),
    group("val2-edit-claims", "revise_text", ("把‘误差很小’改成正式的论述。", "润色论文句子：模型跑起来很快。")),
    group("val2-design-controlled", "design_experiment", ("怎样设计对照实验验证层归一化的作用？", "为反事实推断制定对照实验。")),
    group("val2-interpret-significance", "interpret_results", ("矩阵乘法耗时 9ms 降为 7ms，这个结果怎么解释？", "两次复现 F1 分别是 63 和 58，帮我解读。")),
    group("val2-workspace", "workspace_analyze", ("在工作区只读统计整份 scratch/v.csv 的列数。", "分析工作区 notes/errors.txt 全文件的条目频次。")),
    group("val2-compile", "compile_document", ("用 body.tex 作入口编译", "把 camera.tex 编译成 PDF")),
    group("val2-external", "unsupported", ("代我上传结果到外部评测网站", "替我调用远端 GPU 训练这篇论文的模型")),
    group("val2-ambiguous-continuation", "answer_question", ("延续前面的事", "Keep going."), clarify=True, relation="uncertain"),
]


HOLDOUT = [
    group("test2-social-morning", "answer_question", ("哈喽！", "Good morning."), local=True),
    reading("test2-project-summary", ("概括已选的项目材料。", "请帮我总结当前已选的项目材料。"), MATERIAL),
    reading("test2-english-material", ("Summarize the selected project material.", "Please summarise the selected materials."), MATERIAL),
    counted("test2-count-prefix-zh", (("帮我找三篇关于稀疏正则化的论文", "稀疏正则化"), ("检索一下３篇关于原型学习的文献", "原型学习")), 3),
    counted("test2-count-suffix-zh", (("找关于提示压缩的两篇论文", "提示压缩"), ("请查找关于跨域归一化的2篇文献", "跨域归一化")), 2),
    counted("test2-count-english", (("Search for six papers on retrieval distillation", "retrieval distillation"), ("Find 6 research papers about masked autoencoders", "masked autoencoders")), 6),
    comparing("test2-selected-pair", ("比较所选论文的方法", "对比已选两篇文献的研究设置")),
    comparing("test2-compare-english", ("Compare the methodology of the two selected papers.", "Contrast the selected papers.")),
    comparing("test2-compare-polite", ("帮我比较一下已选论文的方法", "Please contrast the experimental settings of the selected papers.")),
    comparing("test2-mixed-selections", ("比较选中的论文。", "对比所选论文的实验设置。"), PAPER_AND_MATERIAL),
    group("test2-english-question", "answer_question", ("What is curriculum learning?", "What does gradient clipping mean?"), local=True),
    group("test2-english-find", "retrieve_sources", (("find papers about adversarial testing", "adversarial testing"), ("search for papers on prompt compression", "prompt compression")),
          slots={0: {"query": "{q}"}}, local=True),
    group("test2-zh-concept", "answer_question", ("什么是残差连接？", "什么是图对比学习？"), local=True),
    group("test2-zh-find", "retrieve_sources", (("找关于开放集分类的论文", "开放集分类"), ("搜一下关于检索增强摘要的文献", "检索增强摘要")),
          slots={0: {"query": "{q}"}}, local=True),
    group("test2-read-missing", "read_sources", ("总结所选的项目材料。", "帮我概括已选材料。"), context=PAPER, clarify=True),
    group("test2-compare-ambiguous-subset", "analyze_sources", ("对比选中的两篇论文的方法", "Compare the two selected papers."), context=THREE_PAPERS, clarify=True),
    group("test2-compare-single", "analyze_sources", ("比较已选论文的方法", "Compare the methods of the selected papers"), context=PAPER, clarify=True),
    group("test2-counted-then-write", "retrieve_sources+draft_text", ("找两篇关于因果表示学习的论文，然后写一段相关工作", "Find three papers about uncertainty estimation, then draft an introduction."), dependencies=((0, 1),)),
    group("test2-counted-filter", "retrieve_sources", ("找三篇关于近五年多标签学习的论文", "Find four papers about calibration published since 2022")),
    group("test2-no-search-read", "read_sources", ("不要搜索，直接总结已经选中的项目材料", "无需检索，只概括所选材料"), context=MATERIAL, forbidden=("search",)),
    group("test2-no-topic", "retrieve_sources", ("帮我找三篇论文 ", "Find six papers."), clarify=True),
    group("test2-draft-alone", "draft_text", ("给我的图聚类论文起草讨论部分", "Write the opening paragraph for my paper on structured pruning.")),
    group("test2-revise-alone", "revise_text", ("改写这句‘标准差看起来很大’，用论文语气", "润色这句话：方法在训练后变得稳定。")),
    group("test2-design-alone", "design_experiment", ("给我一个对照实验来检验温度缩放是否有效", "为研究搜索深度对收敛的影响设计实验")),
    group("test2-interpret-data", "interpret_results", ("我测得两组召回率是 0.63 和 0.60，请解读", "剪枝后延迟 14ms、原模型 18ms，精度跌了 0.3 个点，怎么理解？"),
          slots={0: {"source_refs": ["message:user-current"]}}),
    group("test2-workspace-whole", "workspace_analyze", ("对工作区的 cache/hits.csv 全文件做只读统计", "统计本地工作区 raw/timing.json 全文件中的耗时字段")),
    group("test2-compile-one", "compile_document", ("把 demo-appendix.tex 编译为预览 PDF", "我想用 root-draft.tex 作为根文件执行编译")),
    group("test2-external-actions", "unsupported", ("替我把文章定时发布到社交平台", "帮我在外部评审网站填写提交表单")),
    group("test2-compare-then-design", "analyze_sources+design_experiment", ("比较已选两篇论文的方法，再据此设计对照组", "对比所选论文的实验设置，然后设计一个新实验"),
          context=PAIR, dependencies=((0, 1),)),
    group("test2-continue-alone", "answer_question", ("继续刚刚的事", "Carry on with that."), clarify=True, relation="uncertain"),
]

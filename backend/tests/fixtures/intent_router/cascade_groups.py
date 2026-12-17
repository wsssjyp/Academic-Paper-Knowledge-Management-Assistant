"""Synthetic intent benchmark groups. Each group belongs to one split."""

TOPICS = ("模型校准", "标签噪声", "异常检测", "图神经网络", "迁移学习",
          "低秩适配", "对比学习", "时序预测", "类别不均衡", "语义分割")

# Six expression families per action. The vocabulary substitutions stay in the same split.
TRAIN = {
    "answer_question": ("能解释一下什么是{q}吗", "我想理解{q}的基本原理", "{q}是什么意思",
                        "how does {q} work", "请把{q}这个概念解释清楚", "用通俗的话说说{q}"),
    "retrieve_sources": ("请搜索几篇关于{q}的论文", "找一些关于{q}的文献", "查找一下关于{q}的相关论文",
                         "检索关于{q}的相关文献", "search for papers on {q}", "请推荐些研究{q}的论文"),
    "read_sources": ("阅读选中论文的{q}相关段落", "帮我阅读一下已选材料里与{q}有关的部分", "先通读所选论文的{q}讨论", "概括选中文献的{q}内容",
                     "浏览已选材料的{q}部分", "read the selected paper on {q}"),
    "analyze_sources": ("比较两篇文献里{q}的假设", "对照所选论文的{q}实现", "分析论文中{q}思路的区别",
                        "找出所选文献在{q}设置上的差异", "compare the {q} methods in the selected papers", "用已有文献对照不同{q}方案"),
    "draft_text": ("起草关于{q}的引言", "替我撰写一节{q}相关工作", "为{q}论文写一个段落",
                   "draft a short introduction about {q}", "拟一版{q}研究的结论", "围绕{q}写一段论文背景"),
    "revise_text": ("把现有{q}章节润色得正式些", "改写这段{q}正文", "压缩{q}论文里已有的段落",
                    "revise the existing {q} paragraph", "修改{q}这段文字的逻辑衔接", "保留原意，重写给出的{q}表述"),
    "design_experiment": ("设计一个{q}消融实验", "给出验证{q}假设的对照组", "帮我拟定评估{q}的实验流程",
                          "design a controlled experiment for {q}", "{q}实验要怎么选基线和指标", "规划{q}实验的自变量和控制项"),
    "interpret_results": ("解读{q}的测量结果", "判断{q}表里的差异是否可信", "分析这组{q}实验的误差分布",
                          "interpret the scores from the {q} trial", "解释{q}结果中精度为何波动", "这些{q}结果能支撑什么结论"),
    "workspace_analyze": ("在工作区只读统计{q}文件的行数", "对本地{q}日志做离线分析", "在工作区解析{q}的 CSV 日志",
                           "analyze the local {q} log in the workspace", "检查工作区的{q}输出文件内容", "统计本地{q}文件中的空行"),
    "compile_document": ("构建{q}草稿的 PDF", "请编译{q}的 LaTeX 草稿", "把{q}文稿用 XeLaTeX 跑一遍",
                         "compile the {q} draft to PDF", "生成{q}论文的编译预览", "重新编译当前{q}项目"),
    "unsupported": ("替我把{q}报告发邮件", "帮我在远端机器自动训练{q}模型", "替我提交{q}论文到会议投稿系统",
                    "send the {q} paper to my colleague", "替我打电话询问{q}投稿进度", "替我支付{q}会议报名费"),
}

PAPER = {"selected_paper_ids": ["p1"]}
PAIR = {"selected_paper_ids": ["p1", "p2"]}
MATERIAL = {"selected_material_ids": ["m1"]}


def group(batch, intents, texts, *, context=None, slots=None, local=False, clarify=False,
          forbidden=(), relation=None, dependencies=()):
    return {"batch": batch, "intents": intents.split("+"), "texts": texts, "context": context or {},
            "slots": slots or {}, "local": local, "clarify": clarify, "forbidden": list(forbidden),
            "relation": relation, "dependencies": dependencies}


VALIDATION = [
    group("salutation-formal", "answer_question", ("您好。", "早上好～"), local=True),
    group("read-abstract-selected", "read_sources", ("概括已选论文", "概括所选文献"), context=PAPER, slots={0: {"source_refs": ["paper:p1"]}}, local=True),
    group("retrieve-look-up", "retrieve_sources", (("帮我检索关于知识蒸馏的论文", "知识蒸馏"), ("look for literature on active learning", "active learning")), slots={0: {"query": "{q}"}}, local=True),
    group("concept-explanation", "answer_question", ("解释一下什么是偏差方差权衡", "What does ROC AUC mean?"), local=True),
    group("compare-settings", "analyze_sources", ("对照这两篇文章的训练设置", "请把两篇论文的数据划分并排比较"), context=PAIR, slots={0: {"source_refs": ["paper:p1", "paper:p2"]}}),
    group("draft-abstract", "draft_text", ("写一版可解释性研究的中文摘要", "给长文本分类论文拟一版摘要，直接发在这里")),
    group("rewrite-pasted", "revise_text", ("把‘模型很厉害’改成学术论文措辞", "润色这句话：‘模型跑得有些慢’")),
    group("plan-protocol", "design_experiment", ("怎样验证伪标签阈值的影响？请给对照方案", "设计实验，检查学习率和收敛速度的关系")),
    group("interpret-limited", "interpret_results", ("解读这组数据：基线 81%，新模型 83%", "前三次复现实验的 F1 是 68、71、72，怎么理解波动？"), slots={0: {"source_refs": ["message:user-current"]}}),
    group("local-file", "workspace_analyze", ("在工作区统计 scratch/metrics.csv 的缺失值，分析整个文件", "在工作区对 output/runs.csv 做只读统计，检查整个文件")),
    group("compile-path", "compile_document", ("执行 LaTeX 编译，入口设为 appendix.tex", "请编译 figures.tex 并生成预览 PDF")),
    group("send-and-pay", "unsupported", ("把已完成的稿件发短信给导师", "替我交论文版面费")),
    group("find-missing-topic", "retrieve_sources", ("帮我找几篇论文", "检索相关工作给我看看"), clarify=True),
    group("read-missing-selected", "read_sources", ("概括这篇论文", "请总结我说的那份材料"), clarify=True),
    group("find-then-draft", "retrieve_sources+draft_text", ("先找知识追踪的论文，然后撰写相关工作", "查找弱监督分割的研究，再为我的论文写一段综述"), dependencies=((0, 1),)),
    group("read-without-search", "read_sources", ("不需要检索，概括所选论文", "不再搜索，直接阅读选中的论文"), context=PAPER, slots={0: {"source_refs": ["paper:p1"]}}, forbidden=("search",)),
    group("resume-ambiguous", "answer_question", ("做下去", "接着来吧"), clarify=True, relation="uncertain"),
]


HOLDOUT = [
    group("greet-casual", "answer_question", ("嗨！", "HELLO!!"), local=True),
    group("gratitude", "answer_question", ("谢谢你～", " Thank you! "), local=True),
    group("summary-selected", "read_sources", ("总结已选材料。", "总结选中的项目材料"), context=MATERIAL, slots={0: {"source_refs": ["material:m1"]}}, local=True),
    group("retrieve-request-formal", "retrieve_sources", (("请帮我找关于视觉提示学习的论文", "视觉提示学习"), ("请帮我找关于概率校准的论文", "概率校准")), slots={0: {"query": "{q}"}}, local=True),
    group("retrieve-request-en", "retrieve_sources", (("find papers about vision transformers", "vision transformers"), ("find papers about semantic segmentation", "semantic segmentation")), slots={0: {"query": "{q}"}}, local=True),
    group("concept-direct", "answer_question", ("什么是模型剪枝？", "什么是时间序列预测？"), local=True),
    group("concept-en", "answer_question", ("What is label smoothing?", "What is few-shot learning?"), local=True),
    group("read-paper-all", "read_sources", ("帮我阅读所选的论文", "阅读一下选中论文"), context=PAPER, slots={0: {"source_refs": ["paper:p1"]}}, local=True),
    group("why-request", "answer_question", ("为什么残差连接有助于训练？", "为什么小批量梯度的方差通常更大？")),
    group("greeting-plus-task", "retrieve_sources", ("你好，查找 prompt tuning 的研究论文", "嗨！请帮我检索并行训练相关论文")),
    group("compare-methods", "analyze_sources", ("比较选中的论文怎样构造正负样本", "两篇已选文献的推理策略有什么差别？"), context=PAIR, slots={0: {"source_refs": ["paper:p1", "paper:p2"]}}),
    group("draft-discussion", "draft_text", ("围绕模型校准起草讨论部分，给我聊天草稿", "帮我写一段数据增广论文的局限性")),
    group("revise-claim", "revise_text", ("把‘这个方法完全解决了误差’改为审慎的论文说法", "这句话‘参数设定随便选的’帮我改成学术表述")),
    group("plan-reproducibility", "design_experiment", ("安排一个检验随机种子敏感性的实验", "给出评估稀有类别泛化的分组实验方案")),
    group("interpret-ranking", "interpret_results", ("模型 A 的准确率 81%，B 为 79%。这些结果意味着什么？", "新模型延迟 18ms，旧模型 24ms，精度均约 82%，请解读这个对比"), slots={0: {"source_refs": ["message:user-current"]}}),
    group("workspace-check", "workspace_analyze", ("分析工作区 logs/error.txt 整份文件里的错误频次", "请在工作区只读统计 outputs/stats.json 全文件的记录数")),
    group("compile-document", "compile_document", ("用 chapter-test.tex 做入口编译一下", "生成 report-preview.tex 的编译预览")),
    group("unsupported-external", "unsupported", ("替我把稿件上传到会议投稿系统", "替我登录外部平台给合作者发消息")),
    group("retrieve-then-write-en", "retrieve_sources+draft_text", ("Find work on contrastive pretraining, then draft a related-work paragraph.", "搜索表征对齐的新论文，然后据此写背景"), dependencies=((0, 1),)),
    group("compare-and-interpret", "analyze_sources+interpret_results", ("先比较选中论文的损失函数，再解读我跑出的 A 组 72%、B 组 79%", "先归纳已选论文的数据增强差别，然后解释我测得的两组误差 0.31 与 0.25"), context=PAIR, dependencies=((0, 1),)),
    group("negative-search-selected", "read_sources", ("别搜索，只总结选中的论文", "不要查新文献，禁止检索，概括已选论文"), context=PAPER, slots={0: {"source_refs": ["paper:p1"]}}, forbidden=("search",)),
    group("negative-write", "revise_text", ("不要写入文件，只把‘结果不错’改成谨慎的学术句子", "把‘泛化特别好’改成更克制的说法，不要修改文件"), forbidden=("write",)),
    group("retrieval-missing-topic", "retrieve_sources", ("可以帮我找些期刊论文吗？", "查几篇文献给我"), clarify=True),
    group("missing-source", "read_sources", ("用两句话概括我说的那篇论文", "读一下这篇文章的局限性"), clarify=True),
    group("ambiguous-continuation", "answer_question", ("继续", "Go on."), clarify=True, relation="uncertain"),
]

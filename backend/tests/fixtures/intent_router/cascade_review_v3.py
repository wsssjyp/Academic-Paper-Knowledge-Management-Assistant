"""Training variants prompted by v2 errors and the user's two gold-label reviews."""

# Explicitly scoped series. Each list contains new expressions, separated from the reviewed v2 requests.
# The optional CPU route labels examples whose intent needs contextual model interpretation.
TRAINING = (
    ("find-then-write", ("retrieve_sources", "draft_text"), "fallback", (
        "先检索跨模态对齐的研究，再用查到的文献写本文背景",
        "替我搜集图检索论文，读完后为我的稿件补一个相关工作段落",
        "先查三篇跨域标注论文，然后草拟相关研究小节",
        "查找关于开放词表检测的论文，再据此写引言",
        "Locate research on selective classification and use it to write part of the literature review.",
        "Search for work on multimodal fusion before drafting the background for my paper.",
        "Gather two studies on model calibration, then draft a paragraph that cites them.",
        "First look up papers on long-context reasoning, and then write an overview of related research.",
    )),
    ("polish-stated-sentence", ("revise_text",), None, (
        "请将论文句子‘迭代到后面模型不再抖动’润色成正式学术表述",
        "改写这句正文：训练后期损失不怎么动了",
        "把已有的‘这套系统后来很稳’改成适合论文的措辞",
        "请保留原意，润色‘参数更新在多轮后逐渐平缓’这一句",
        "Polish this manuscript sentence: the model settled down after training.",
        "Rephrase the line 'the loss stopped bouncing around' for an academic manuscript.",
        "Revise this sentence for clarity: the estimates remained stable in later epochs.",
        "Rewrite 'the predictions got much steadier' in formal academic language.",
    )),
    ("interpret-pruning-tradeoff", ("interpret_results",), None, (
        "蒸馏后每次推理快了 3 毫秒，但测试 F1 下降 0.4，帮我解读",
        "量化从 24 毫秒降到 16 毫秒，准确率从 91.2% 变为 90.5%，怎么理解这种权衡？",
        "裁剪后吞吐提高两成，少数类召回掉了一个百分点。根据这些测量解释结果。",
        "我的模型压缩后部署延时减少但误差上升，请解读报告里的这组对照结果",
        "Inference fell from 27 ms to 20 ms after compression, but recall lost 0.8 points. Interpret that trade-off.",
        "Quantization raises speed by 25% and lowers accuracy by 0.5 points. What do these measurements mean?",
        "Explain the result: the compact model is faster while achieving slightly lower F1.",
        "Interpret the measured latency and accuracy changes after pruning: 19 to 13 ms, 83 to 82 percent.",
    )),
    ("context-only-continuation", ("answer_question",), "fallback", (
        "照之前说的接着做吧。",
        "沿着刚才的继续。",
        "之后那一步也做一下。",
        "那你按原来的往下走。",
        "Proceed with the earlier thing.",
        "Continue where we left off.",
        "Please do the next bit we discussed.",
        "Pick up from there, please.",
    )),
    ("selected-material-reading", ("read_sources",), None, (
        "把当前指定的项目附件内容概括一下。",
        "阅读我打勾的项目材料，给我一个简明总结。",
        "已选的研究资料能给一段摘要吗？",
        "请根据本轮选中的资料整理其主要内容。",
        "Give me a brief recap of the selected project documents.",
        "Read the project source I picked and summarize its main points.",
        "Could you give me a concise overview of the materials I selected?",
        "Outline the material marked as selected in the project.",
    )),
    ("count-without-topic", ("retrieve_sources",), None, (
        "给我检索四篇论文吧。",
        "想找两篇文献，请帮我查。",
        "能不能找五篇研究论文给我？",
        "替我查找 8 篇论文。",
        "Could you locate four academic papers?",
        "Find me two research articles, please.",
        "Look up seven papers for me.",
        "Can you search for a set of five publications?",
    )),
    ("draft-discussion-missing-evidence", ("draft_text",), None, (
        "为我的图表示学习论文拟一版讨论章节。",
        "帮这篇密度聚类稿件起草讨论，我还没贴实验结果。",
        "请撰写我的稀疏聚类论文的结果讨论小节。",
        "帮我把聚类论文的讨论章节写出来，随后我可以补数据。",
        "Draft a discussion for my manifold clustering manuscript.",
        "Write the discussion section for my clustering paper; I have not shared the findings yet.",
        "Can you draft a discussion of the results in my graph partitioning paper?",
        "Help me compose the discussion section of my community detection manuscript.",
    )),
)


# ID-keyed overlay keeps the original benchmark and the exact model predictions reproducible.
REVIEWS = {
    "holdout-test2-read-missing-02": {
        "expected": {"needs_clarification": False,
                     "slots": [{"task_index": 0, "values": {"source_refs": ["paper:p1"]}}]},
        "reason": "用户复核：此处只说已选材料，唯一已选论文可作为阅读来源。",
    },
    "holdout-test2-draft-alone-01": {
        "expected": {"needs_clarification": True},
        "reason": "按当前样本无论文、材料或研究结果复核：请求撰写具体论文的讨论部分，可以先补事实。",
    },
}

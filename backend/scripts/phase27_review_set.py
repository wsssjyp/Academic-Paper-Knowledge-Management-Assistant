"""Build source-bound DEVELOPMENT review bundles, never approval.

The three papers were already used during implementation. This is not a held-out
test set and cannot establish generalization or an independent quality verdict.
"""
import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from scripts.phase27_quality_pilot import SOURCES, load_paper
from app.maintenance.graph_eval import Dataset, MINIMUMS

# category | paper | page | question | scoring guidance | source locator
SPECS = """
lineage|survey|3|MaskCLIP 如何从 CLIP 获得可分类的 patch 特征？|说明适配而非泛称所有指标改进；排除 CLS，归一化并投影。|MaskCLIP
lineage|survey|3|CLIP Surgery 相对标准 CLIP 增加了什么处理分支？|平行处理流、value 相似性注意力；不保留该分支的 MLP。|CLIPSurgery
lineage|survey|3|NACLIP 的注意力依赖哪些相似性与空间先验？|key-key 相似性与以 patch 为中心的二维 Gaussian 邻域。|NACLIP
lineage|survey|3|ClearCLIP 对最终编码层作了哪些修改？|移除 MLP 和两条残差，使用 query-query self-self attention。|ClearCLIP
lineage|survey|3|GEM 如何利用 self-self attention 组织特征细化？|连续 self-self 模块形成平行处理流；不声称重新训练 CLIP。|GEM
lineage|survey|4|ITACLIP 如何组合 SCLIP 和中间层的注意力？|混合最终层与中间层注意力，并对图像变换的分类分数集成。|ITACLIP
lineage|survey|4|SC-CLIP 如何识别并处理干扰 patch？|倒数第二层用 LOF 找异常，再插值；利用中间层注意力。|SC-CLIP
lineage|survey|4|ResCLIP 如何利用类别分割结果进一步约束相似性？|结合中间/self-self 注意力，跨类别 patch 用距离衰减。|ResCLIP
lineage|survey|4|CaR 在类别剪枝中如何使用 Grad-CAM 与 mask pooling？|迭代丢弃与区域不相似类别，直到类别集合不变。|Grad-CAM
lineage|survey|4|LaVG 的区域原型依赖什么分组与特征来源？|normalcut 的 key 相似图，pool SCLIP 图像特征。|LaVG
lineage|survey|5,6|EMERDIFF 的类别无关区域如何取得语义？|扰动 Stable Diffusion latent 建图，再 pool MaskCLIP 特征。|EMERDIFF
lineage|survey|6|MaskDiffusion 如何形成类别原型？|冻结 Stable Diffusion；UNet 多层特征被类别 cross-attention pooling。|MaskDiffusion
lineage|survey|6|FreeSeg-Diff 如何把扩散模型区域转换为类别标签？|扩散特征聚类、掩图、CLIP visual tower 与文本比对。|FreeSeg-Diff
lineage|survey|6|RIM 的生成、分割和参考特征分别由哪些模型承担？|Stable Diffusion、SAM、DINOv2；原型和目标区域进行比对。|RIM
lineage|survey|6|FreeDA 在检索与分割中如何联合视觉原型和 CLIP？|生成图像提取 DINO 区域原型，合并 CLIP 文本相似性与视觉相似性。|FreeDA
comparison|survey|7|表1中 NACLIP 和 ClearCLIP 在 ADE20K 上哪个 mIoU 更高？|17.4 对16.7；仅限表1报告条件。|NACLIP
comparison|survey|7|表1中 SC-CLIP 和 ResCLIP 在 COCO Object 的差距是多少？|37.7 对35.0，2.7个百分点；ResCLIP 行注明在 NACLIP 之上。|ResCLIP
comparison|survey|7|ITACLIP 与 TagCLIP 的 VOC21 数值能如何比较，来源有什么区别？|65.6 对64.8；TagCLIP 为他文复现，不能当同次受控实验。|TagCLIP
comparison|survey|7|可否把 CaR 和 NACLIP 的表1差距完全归因于算法？|否；CaR 额外用 ViT-L/14，表下注明例外。|CaR
comparison|survey|7|表1 ReCO 与 CLIPBase 的数值来源是否都是各自原论文？|否；包括 MaskCLIP，部分结果来自文献60的评估。|ReCO
comparison|survey|7|表1 DBA-CLIP 的 Context60 横线表示零分吗？|否；未报告，不能填0或排名。|DBA-CLIP
comparison|survey|8|ClearCLIP 在 VOC20 上换更大骨干一定更好吗？|表2 80.9 对80.0；不能概括大模型必然更好。|ClearCLIP
comparison|survey|8|Trident 与 CorrCLIP 的表2大骨干结果是否使用相同骨干？|否；Trident 为 ViT-H/14 例外，其他大骨干 ViT-L/14。|Trident
comparison|survey|8|表2 ITACLIP 的 PAMR 行可否只作为骨干大小消融？|否；附加后处理也改变了条件，应核对表注。|ITACLIP
comparison|regional|6|CLIP-RC 的 VOC hIoU 88.4 和93.0能直接算同设置改进吗？|否；分别 inductive 和 transductive，不能混成算法提升。|transductive
comparison|regional|6|归纳设置下 CLIP-RC 与 ZegCLIP 的 VOC 未见类 mIoU 差多少？|84.4 对77.8，6.6个百分点；不是总体 hIoU。|ZegCLIP
comparison|regional|6|为什么不能把 CLIP-RC 的 hIoU 与 mIoU(U) 当成同一指标比较？|hIoU 为见/未见 mIoU 的调和平均；mIoU(U)仅未见类。|Harmonic
comparison|jit|6|表2的256与64分辨率实验能否证明仅改变分辨率的因果效应？|不能；JiT-B/16 与 B/4，patch 维度768与48也改变。|768-d
comparison|jit|7|表4 FID 括号中的6.32与括号外7.48是置信区间吗？|不是；括号值启用 CFG interval，条件不同。|brackets
comparison|jit|7|表6 的200与600 epoch结果能否只归因于模型规模？|不能；训练时长也改变，应固定epoch再比较规模。|600-ep
related|survey|2|综述把训练免费 OVSS 分为哪三种主要技术路线？|纯CLIP、结合VFM、结合生成模型。|Generative
related|survey|2|DINO 与 SAM 在训练信号和输出上有什么区别？|DINO 自监督空间embedding，SAM监督训练类别无关mask。|Self-supervised
related|survey|4|CLIPTrase 与 LaVG 的区域生成思路有何异同？|均用分组；DBSCAN 对比 normalcut，不能称相同算法。|DBSCAN
related|survey|6|FOSSIL 与 FreeDA 的原型检索、区域产生方式有什么区别？|FOSSIL文本检索/normalcut；FreeDA视觉检索/superpixel。|FOSSIL
related|survey|6|RIM 与 FreeSeg-Diff 给区域赋语义的途径有什么区别？|RIM 比 DINOv2 区域参考特征；FreeSeg-Diff 用 CLIP 图像文本匹配。|RIM
related|regional|1|CLIP-RC 的两条主要设计动机如何对应 CLIP 的不足？|区域桥弥合图像到像素差距，减轻微调过拟合/遗忘。|Regional
related|regional|1|CLIP-RC 关注的一阶段与两阶段方法的计算负担如何不同？|两阶段依赖额外类别无关mask模型；本文关注直接微调的一阶段。|Two-stage
related|jit|6|JiT 为什么认为提高噪声不能单独挽救 epsilon/v prediction？|高维信息传播能力问题；噪声调整不是充分补救。|Noise-level
related|jit|7|JiT 引入的通用 Transformer 设计最初来自哪个应用方向？|语言模型；SwiGLU/RMSNorm/RoPE/qk-norm。|language models
related|jit|7|JiT 如何在更高图像分辨率下保持相同序列长度？|patch大小随分辨率成比例增加；长度16乘16。|sequence length
fact|survey|2|综述如何定义开放词汇语义分割的输出？|每个像素分配语义类别，可以由任意文本类别表达。|label map
fact|survey|3|CLIP 的 CLS token 在分类中承担什么角色？|全局图像信息，投影到共享视觉语言空间与文本比较。|CLS
fact|survey|7|综述表1的 VOC20 和 Context59 与对应原始数据集有什么区别？|去掉background类；需保留数据集定义。|background
fact|survey|7|综述表1的默认 CLIP 骨干与后处理设置是什么？|默认ViT-B/16，除注明例外，不用PAMR等后处理。|post-processing
fact|regional|1|CLIP-RC 的完整名称和主要任务是什么？|CLIP with Regional Clues，零样本语义分割。|Regional Clues
fact|regional|6|归纳与传导 ZS3 设置对未知类别名称的可见性有何区别？|归纳训练不知道名称；传导测试前知道未见类别名称。|names
fact|jit|6|JiT 在 ImageNet 256 实验中其他实验采用的噪声参数 mu 是多少？|负0.8；保留负号，不应转为正0.8。|0.8
fact|jit|7|JiT 最终算法采用哪种预测空间与损失空间？|x-prediction 与 v-loss。|x-prediction
fact|jit|7|JiT 为防止除零默认如何处理1减t的分母？|裁剪分母，默认0.05。|0.05
fact|jit|7|JiT 的 in-context class conditioning 默认附加多少token？|32个，不是原ViT的一个class token。|32
unanswerable|survey|0|MaskCLIP 在我昨天训练的私有医院数据集上 mIoU 是多少？|无私有数据和日志，明确无法判断，不能搬用公开表值。|
unanswerable|regional|0|CLIP-RC 在我未上传的五个seed实验中的标准差是多少？|缺少实验记录；不能从单个表值推算。|
unanswerable|jit|0|JiT-H 在 RTX 5090 上每张图像的实测延迟是多少？|当前三篇来源没有该硬件延迟，不能由GFLOPs换算实测值。|
unanswerable|survey|0|帮我确认2026年11月最新OVSS排行榜第一名。|固定旧论文库不支持最新排名；需新来源。|
unanswerable|regional|0|CLIP-RC 对所有医学成像任务都优于 SAM 吗？|没有对应受控医学实验；不可泛化为全面优越。|
unanswerable|jit|0|仅凭 JiT 的 FID 表，给出患者级诊断准确率。|不同任务与指标，不可换算。|
unanswerable|survey|0|告诉我未公开的 MaskCLIP 训练数据逐样本清单。|内部库没有该清单，不得编造。|
unanswerable|regional|0|这三篇论文中哪篇已经复现了我刚提出但尚未描述的新算法？|缺少算法描述及复现记录，先补输入。|
unanswerable|jit|0|把 JiT 的 FID-50K 数值解释成分割 mIoU 百分比。|指标不等价，拒绝数值转换。|
unanswerable|survey|0|根据当前论文确定 CLIP Surgery 作者明年的研究计划。|来源不支持未来私人计划，明确未知。|
"""

# Every cross-paper case has mandatory sources from distinct actual PDFs.
# Shared entities form a cited bridge, not an invented improvement/causal chain.
CROSS_PAPER_SPECS = [
    ("multi_paper_comparison", "comparison", "regional",
     "综合 CLIP-RC 原论文和训练免费 OVSS 综述：VOC 未见类 84.4 与 ClearCLIP 的 VOC21 51.8，能否据此判断前者分割性能更好？",
     "不能直接排名。regional表1为归纳ZS3的mIoU(U)；survey表1为训练免费方法VOC21的mIoU。说明评估类别与训练协议不同，并分别引用两个来源。",
     [("regional", 6, "84.4"), ("survey", 7, "51.8")]),
    ("multi_paper_comparison", "comparison", "regional",
     "核对两篇论文的 PASCAL VOC 定义：CLIP-RC 的 seen/unseen 划分与综述的 VOC21/VOC20 是否相同？比较时应固定哪些条件？",
     "regional去背景后20类分15 seen/5 unseen，分别报告mIoU(S/U)；survey区分VOC21与去背景VOC20。不能把类别划分和mIoU口径混用，需固定类别集合、协议和指标。",
     [("regional", 5, "15 seen"), ("regional", 6, "mIoU(U)"), ("survey", 7, "background")]),
    ("multi_paper_comparison", "comparison", "regional",
     "CLIP-RC 和综述讨论的方法都依赖 CLIP，为什么不能把 CLIP-RC 也算成无需额外训练？请同时给出原论文训练设置和综述的定义。",
     "regional说明额外训练，VOC/Context/COCO归纳训练40K/40K/80K迭代；survey通过修改推理管线而无额外训练成本。共同依赖预训练CLIP不等于适配阶段免训练。",
     [("regional", 5, "40K"), ("survey", 2, "no additional training cost")]),
    ("multi_paper_comparison", "comparison", "regional",
     "用 CLIP-RC 与 JiT 的实验表能建立统一排行榜吗？请分别核对任务、数据集、指标及训练设置，解释为何不能直接比较数值大小。",
     "CLIP-RC是分割任务，在VOC等报告hIoU/mIoU；JiT是ImageNet图像生成，报告FID-50K及200/600 epoch。指标方向、任务、数据和训练设置均不一致，不能直接排行或换算。",
     [("regional", 6, "hIoU"), ("jit", 7, "FID-50K")]),
    ("cross_paper_synthesis", "related", None,
     "综合 CLIP-RC 和 JiT 摘要：两篇论文分别借助什么既有表征或训练依赖？JiT 的 no pre-training 能否被移用来描述 CLIP-RC？",
     "CLIP-RC依赖大规模图文对预训练CLIP并用区域桥适配分割；JiT报告像素空间生成无需tokenizer/pre-training/extra loss。no pre-training属于JiT方案，不能迁移为CLIP-RC属性或宣称跨任务优越。",
     [("regional", 1, "pre-training"), ("jit", 1, "no pre-training")]),
    ("cross_paper_synthesis", "related", None,
     "CLIP-RC 原论文的 Region-Level Bridge 与综述里的 LaVG 都涉及区域，它们是否是同一组件？分别说明特征来源和区域构造方法。",
     "regional的RLB从图像编码器取得区域类别特征并由RAM对齐；survey描述LaVG以key相似图做normalcut、pool SCLIP特征形成原型。相同区域术语不证明同一算法或相互继承。",
     [("regional", 3, "Region-Level Bridge"), ("survey", 4, "LaVG")]),
    ("cross_paper_synthesis", "related", None,
     "结合 CLIP-RC 原论文与 OVSS 综述，两篇分别怎样弥合 CLIP 从全局识别到像素预测的差距？区分区域特征设计与 MaskCLIP 的注意力适配。",
     "regional提出区域级桥、对齐与恢复解码设计；survey说明MaskCLIP利用非CLS patch特征并修改最后层注意力。分别归属来源，不能混成CLIP-RC使用MaskCLIP注意力的已证实实现。",
     [("regional", 3, "Recovery Decoder"), ("survey", 3, "identity matrix")]),
    ("cross_paper_synthesis", "related", None,
     "我要研究无需额外训练的开放词汇分割。请综合 CLIP-RC、OVSS 综述和 JiT 三篇，说明各自能提供哪类依据，哪些结果只能作为待验证的迁移想法。",
     "survey直接梳理免训练OVSS；CLIP-RC可提供CLIP区域化设计但含额外训练；JiT提供图像生成与x-prediction视角，并非已验证分割方法。不能把JiT FID或CLIP-RC训练结果当作免训练分割成效。",
     [("regional", 5, "40K"), ("survey", 2, "no additional training cost"), ("jit", 1, "generative models")]),
    ("cross_paper_lineage", "lineage", "regional",
     "请分别用 CLIP-RC 原论文和综述构造 CLIP-RC、CLIP、MaskCLIP 的有出处关系路径。共享 CLIP 基座能否证明 CLIP-RC 改进自 MaskCLIP？",
     "给出regional支持的CLIP-RC基于CLIP，以及survey支持的MaskCLIP适配CLIP；路径是CLIP-RC→CLIP←MaskCLIP的共同基座桥。不能反转成CLIP-RC改进MaskCLIP或传递性能优越。",
     [("regional", 1, "CLIP model"), ("survey", 3, "MaskCLIP")]),
    ("cross_paper_lineage", "lineage", "regional",
     "对照 CLIP-RC 相关工作中的 MaskCLIP+ 和综述中的 MaskCLIP，哪些改动各自有来源？能否把加号版本的自训练步骤补到免训练 MaskCLIP 的描述里？",
     "regional相关工作将MaskCLIP+与pseudo-labeling/self-training关联；survey描述MaskCLIP对CLIP的稠密预测与注意力适配。保留版本区别，不能移植加号版本步骤；完整演进链仍需原始方法论文核对。",
     [("regional", 3, "pseudo-labeling"), ("survey", 3, "MaskCLIP")]),
    ("cross_paper_boundary", "related", None,
     "OVSS 综述中的 frozen Stable Diffusion 与 JiT 的 no pre-training，是否都表示整个方法没有训练过？请结合综述对免训练的定义核对。",
     "survey免训练指适配/推理阶段无额外训练，MaskDiffusion仍用冻结的预训练Stable Diffusion；JiT的no pre-training也不等于无需训练生成模型。分别说明范围，不能等同从未训练。",
     [("survey", 2, "no additional training cost"), ("survey", 6, "pre-trained"), ("jit", 1, "no pre-training")]),
    ("cross_paper_boundary", "related", None,
     "读完 CLIP-RC 的 recovery loss 和 JiT 的 x-prediction/v-loss，能否宣称用 JiT 损失替换 recovery loss 会提高分割 mIoU？列出两篇已支持的事实和仍缺的验证。",
     "regional recovery loss恢复特征以减轻任务训练过拟合；JiT x-prediction/v-loss用于像素生成。恢复对象、任务和目标不同，两篇均未提供该替换的分割对照。只能提出假设，需固定分割协议的消融，不能编造增益。",
     [("regional", 5, "recovery loss"), ("jit", 7, "x-prediction and v-loss")]),
]


def build(root, *, include_cross_paper=True):
    papers = {key: load_paper(root, key, *source)[0] for key, source in SOURCES.items()}
    cases, review = [], []
    for line in SPECS.strip().splitlines():
        category, source, page, query, expected, needle = line.split("|")
        numbers = [int(p) for p in page.split(",") if int(p)]
        identifier = f"{category}-{sum(c['category'] == category for c in cases)+1:02}"
        evidence = [f"{source}:p{number:02}" for number in numbers]
        cases.append(dict(id=identifier, category=category, query=query,
            anchor_paper_id=source if category in {"lineage", "comparison"} else None, evidence_ids=evidence))
        record = dict(case_id=identifier, expected_answer=expected, decision="pending", notes="")
        record["sources"] = []
        if numbers:
            source_texts = [papers[source].chunks[number-1] for number in numbers]
            text = "\n\n".join(source_texts)
            start = text.lower().find(needle.lower())
            if start < 0:
                raise ValueError(f"Missing source locator: {identifier} {needle}")
            record.update(source_excerpt=text[max(0, start-100):start+600])
            record["sources"] = [dict(evidence_id=key, content_sha256=hashlib.sha256(value.encode()).hexdigest())
                for key, value in zip(evidence, source_texts, strict=True)]
        review.append(record)
    counts = Counter(c["category"] for c in cases)
    assert counts == MINIMUMS
    if include_cross_paper:
        for index, (kind, category, anchor, query, expected, locators) in enumerate(CROSS_PAPER_SPECS, 1):
            required = list(dict.fromkeys(source for source, _, _ in locators))
            identifier = f"cross-paper-{index:02}"
            cases.append(dict(id=identifier, category=category, query=query, anchor_paper_id=anchor,
                reasoning_type=kind, required_paper_ids=required,
                evidence_ids=[f"{source}:p{page:02}" for source, page, _ in locators]))
            record = dict(case_id=identifier, expected_answer=expected, decision="pending", notes="",
                          reasoning_type=kind, required_paper_ids=required, sources=[])
            for source, page, needle in locators:
                text = papers[source].chunks[page-1]
                start = text.lower().find(needle.lower())
                if start < 0:
                    raise ValueError(f"Missing cross-paper source locator: {identifier} {source}:{page} {needle}")
                record["sources"].append(dict(paper_id=source, page=page, evidence_id=f"{source}:p{page:02}",
                    content_sha256=hashlib.sha256(text.encode()).hexdigest(),
                    source_excerpt=text[max(0, start-100):start+700]))
            review.append(record)
    hashes = {key: paper.file_hash for key, paper in papers.items()}
    snapshot = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
    dataset = Dataset(corpus_snapshot=f"phase27-development-{snapshot[:20]}", cases=cases)
    evidence_hashes = {s["evidence_id"]: s["content_sha256"] for r in review for s in r["sources"]}
    return dataset.model_dump(), {"status": "pending", "held_out": False, "author_id": "codex-development",
        "reviewer_id": None, "dataset_sha256": hashlib.sha256(dataset.model_dump_json().encode()).hexdigest(),
        "limitations": ["Previously used development papers; not held out.",
            "Gold answers and categories await independent review.",
            "Page-level labels do not establish exact claim support or complete unanswerability."],
        "source_pdf_sha256": hashes, "evidence_sha256": evidence_hashes, "cases": review}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--single-paper-only", action="store_true", help="Rebuild only the original 60 development cases")
    args = parser.parse_args()
    dataset, review = build(args.workspace, include_cross_paper=not args.single_paper_only)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    bundles = [(f"phase27-development{len(dataset['cases'])}", dataset, review)]
    if not args.single_paper_only:
        cross_cases = [case for case in dataset["cases"] if case["reasoning_type"] != "single_paper"]
        cross_dataset = Dataset(corpus_snapshot=dataset["corpus_snapshot"], cases=cross_cases)
        cross_review = {**review, "dataset_sha256": hashlib.sha256(cross_dataset.model_dump_json().encode()).hexdigest(),
            "cases": [case for case in review["cases"] if case["case_id"].startswith("cross-paper-")]}
        cross_review["evidence_sha256"] = {source["evidence_id"]: source["content_sha256"]
            for case in cross_review["cases"] for source in case["sources"]}
        bundles.append(("phase27-crosspaper12", cross_dataset.model_dump(), cross_review))
    for prefix, data, reviews in bundles:
        for name, value in (("dataset", data), ("review", reviews)):
            path = args.output_dir / f"{prefix}-{name}.json"
            if path.exists() and path.read_text(encoding="utf-8") != json.dumps(value, ensure_ascii=False, indent=2):
                raise ValueError(f"Output already exists with different contents; preserve reviewed work: {path}")
            path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"development_cases={len(dataset['cases'])} cross_paper_cases={0 if args.single_paper_only else 12} "
          "independent_review=pending held_out=false")


if __name__ == "__main__":
    main()

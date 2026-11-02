# 统一修复评测编排（2026-11-02）

本目录只操作独立 Compose 项目 `paper-repair-evaluation-20261102`、数据库
`repair_acceptance` 和专用卷。API 为 `127.0.0.1:28680`，Sandbox control 为
`127.0.0.1:28690`，Qdrant collection 为 `repair_papers`。业务源码只读挂载当前
`backend/app`；供应商凭据从 Settings 送入 Compose 子进程环境，生成文件只含变量引用。
不修改普通应用部署，也不删除旧评测或当前项目卷。

默认固定 500,000 token。20,000 组必须显式切换环境变量并重建 API；两组结果不合并。
脚本使用当前已有评测镜像与编译镜像；无镜像或 Docker 不可用时如实记录阻塞。

## 执行顺序

以下从仓库根目录执行；有真实模型和 Embedding 调用。输出固定到新证据目录，已经存在的
live 文件禁止覆盖；不要在原证据上重跑。额外批次应复制编排并改用新的项目名、端口与输出目录。

```powershell
python deploy/repair-evaluation/prepare_labels.py
python deploy/repair-evaluation/source_manifest.py before
python deploy/repair-evaluation/launch.py up -d --wait
python deploy/repair-evaluation/sandbox_probe.py
docker compose -f deploy/repair-evaluation/generated-compose.json exec -T api python /evaluation/retrieval_probe.py
python deploy/repair-evaluation/live_probe.py --profile configured500000
# 如最终审查补丁改变业务源，稳定后重新创建API、另记版本，再独立复测同18条：
# python deploy/repair-evaluation/source_manifest.py review2-before
# python deploy/repair-evaluation/live_probe.py --profile configured500000 --batch review2
# python deploy/repair-evaluation/source_manifest.py review2-after
# docker exec paper-repair-evaluation-20261102-api-1 python /evaluation/memory_persistence_probe.py --cohort live-configured500000-review2.json
python deploy/repair-evaluation/branches_probe.py
$env:SMOKE_AGENT_MAX_TOKENS='20000'
python deploy/repair-evaluation/launch.py up -d --no-deps --wait api
python deploy/repair-evaluation/live_probe.py --profile default20000
python deploy/repair-evaluation/source_manifest.py after
python deploy/repair-evaluation/launch.py down
python deploy/repair-evaluation/finalize_evidence.py
python deploy/repair-evaluation/summarize.py
python deploy/repair-evaluation/finalize_evidence.py --inventory-only
```

独立 Router 80 条可并行采集：`python deploy/repair-evaluation/intent_runner.py`。
它仍调用原生产 sampler/scorer，原标签与评分器不变。冻结后不按预测结果调优提示。

## 六类业务目标

每类三次，共 18 次；顺序和输入由 `live_probe.py:CASES` 预先固定、记录哈希。每次使用独立
thread，同组同一合成项目启用结构化记忆；项目显存8GB、随机种子42。检索底座必须先种入
三篇合成论文；其结果与 Agent 业务目标分开计数。查询包括记忆确认、普通问答、材料研究、
实验设计、聊天写作候选和论文检索后总结。

业务成功需要 `completed && delivered`、非空有效摘要以及相应引用/约束/成果检查。
专业目标还需该角色 completed 且 accepted 的产物；如果 Runtime 暴露
`collaboration_outcome.goal_completed`，必须为 true。blocked 说明不是目标成功。
写作核对 accepted candidate/patch 的实际内嵌内容；不接受仅“已完成”声明。
这些程序检查不等于独立学术质量评审。

所有 failed、waiting 和探针错误保留在计划分母18中。成功与失败耗时分别报告。
首段文字过滤 `answer.aborted` 的 generation；不是供应商首 token。用量仅聚合公开 Router
与主/子回答模型，不把累计快照重复相加；后台提取、Embedding 或无 usage 的调用成本未知。

## 四分支边界

`branches_probe.py`：真实摘要、稳定引用回读、记忆召回/遗忘/重启及跨用户隔离；长历史是直接
写入 PostgreSQL Checkpoint 的合成夹具，不是正常用户 API 逐轮流量。
`sandbox_probe.py`：确定性按钮编译和权限/产物/SSE；不经过模型写作或正式稿接受。
`retrieval_probe.py`：三篇短合成文档的真实 Embedding/Qdrant/Postgres/MCP；不是论文语料质量评测。
本轮不扩展负载、15分钟空闲回收、破坏性故障、学校模板等项目。

## 标签复核

40 条新样本由 `prepare_labels.py` 一次性冻结到 `intent-candidates40.jsonl`，仅为候选标签。
manifest 包含 SHA-256、待人工复核状态；禁止用于开发提示调优，未人工审核不宣称正式达标。
原80中澄清错误附原始输入、模型问题及复核问题到 `intent-label-review-queue.json`，没有改原标签。

人工复核完成后，提供 JSON：`status="approved"`、`reviewer`、`reviewed_at`、与候选完全相符的
`candidate_sha256`、全部40条 `approved_case_ids`。调用：

```powershell
python deploy/repair-evaluation/approved_intent_runner.py --live --human-review <review.json>
```

脚本拒绝无审核、哈希不同或不完整批准。任何标签内容更改都需要重新冻结并重新审核；不能根据
预测结果修改金标抬高成绩。未提供审核文件时继续完成其余实现/回归，40条正式验收保持未验证。

## 清理与证据

`launch.py down` 只移除本项目服务/网络，保留卷；编排拒绝 `-v`/`--volumes`。
Sandbox 探针回收自己新注册用户的实例。`finalize_evidence.py` 检查本项目残留容器，并对新证据
扫描已配置供应商密钥、生成字节级 SHA-256 清单。扫描不输出凭据；生成的 Compose 文件被忽略。
首次 before/after 源码清单和采集元数据记录真实时间及源码哈希；变更必须在报告中披露。

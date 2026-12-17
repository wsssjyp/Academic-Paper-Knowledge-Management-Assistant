# 修复范围最小完整回归（2026-11-03）

结论：**论文关系写入、Embedding 拆批及实验任务通过；真实写作仍未通过，不能宣布全部修复完成。** 本轮只测试现有修复，没有继续修改业务代码。

## 范围与环境

- 意图 `primary_intent` 归一化、缓存来源失效及专业子任务完成后的意图复用。
- 论文重复方法关系、重试/并发来源合并，以及 Embedding 批量上限和返回索引校验。
- 独立项目 `paper-minimal-retest-20261103`，新 PostgreSQL 16 / Redis / Qdrant / 文件卷 / 测试用户，API `127.0.0.1:28980`。全新隔离库避免旧论文哈希去重，不删除原失败论文。
- 使用挂载的当前修复源码及真实模型、MinerU、Embedding、内部 MCP。六个关键业务源码文件从运行中快照到最终采集哈希一致。
- 未运行全仓测试、原80条/新40条路由评分、正式18次业务、完整六论文/九查询/六专业任务验收；未重建普通部署镜像。普通应用未启动、部署、迁移或切换数据；原测评文件和阶段18–26结论保持原样。
- 图谱 MCP 不可用，generation/coverage 未知；按精确修改文件和既有记录回退核对，不作全仓完整性声明。

## 结果

| 检查 | 结果 | 证据与限度 |
| --- | --- | --- |
| 后端定向回归 | 73个不同测试通过，0失败，无剩余跳过 | 首轮72通过/1跳过；随后为跳过的真实PG用例提供专用数据库，1通过。没有重复执行已通过用例 |
| 真实PG关系 | 通过 | 随机schema；重复描述、同论文重试、跨论文并发、并发方法节点、来源合并、旧元数据保留 |
| 真实Embedding拆批 | 通过 | 显式旧配置32，上限20；45条请求实际为20/20/5，返回45个1024维向量 |
| DPR完整上传 | ready，425.84秒 | 原冻结PDF及SHA256；生产上传→MinerU→模型标签→PG关系→向量索引，43个chunk |
| MPNN完整上传 | ready，515.66秒 | 原冻结PDF及SHA256；相同完整流程，51个chunk |
| 两篇索引完整性及检索 | 2/2通过 | PG chunk数与Qdrant point数分别43/43、51/51；全部point含dense/sparse，两条查询均召回预期论文。仅服务冒烟，不是MCP/Agent检索质量验收 |
| 原固定实验任务 | 通过，200.609秒 | 保持原输入和合成材料；专业结果审核接受、goal_completed、最终交付，保留8GB/42；intent revision仅1次。工具事件未包含代码执行、工作区写入或外部检索工具 |
| 原写作候选链 | **未通过** | 两次模型识别后仍ValidationError，waiting_for_input/intent_recovery；没有候选，接受与编译未执行。此次在授权关口前即失败，不将其等同于原授权后失败的全部原因 |
| Qdrant健康检查命令 | 通过 | 在实际Qdrant容器执行修复后的bash/dev-tcp HTTP检查，退出码0 |

DPR真实数据库中，同一条 `IMPROVES_ON` 边保留了多条该论文来源描述，覆盖到了原唯一约束冲突的实际形态；未删除唯一约束或补造历史来源。

写作失败只持久化异常类型，没有原始模型响应和字段级校验信息，**无法确认它与已修复的primary_intent不一致同因**。归一化和严格拒绝非法结构的定向测试通过，不代表该真实写作场景已恢复。本轮不重试失败业务、不扩大修复循环；其后的候选接受/编译不能计为通过。

## 证据

- [离线命令与结果](minimal-retest-2026-11-03/offline-results.json)：从实际工具输出记录；初轮终端流未另存完整日志，此限制已注明。
- [真实Embedding请求规模](minimal-retest-2026-11-03/embedding-live45.json)
- [两篇完整入库](minimal-retest-2026-11-03/live-ingestion.json)、[索引完整性](minimal-retest-2026-11-03/index-integrity.json)
- [实验Run、SSE及工具事件](minimal-retest-2026-11-03/live-experiment.json)
- [真实写作失败](minimal-retest-2026-11-03/writing.json)、[持久化状态/意图事件/关系来源](minimal-retest-2026-11-03/persisted.json)
- [源码哈希](minimal-retest-2026-11-03/source-hashes.json)

费用未配置有效金额计价，模型标签/Embedding用量未完整汇总，**本轮总费用未知**；失败消耗不扣除。实验Run记录的budget_state tokens为304120，写作意图事件已知token合计13300；两者不代表全部测试费用或全部供应商用量。

测试环境收束记录见 [environment-final.json](minimal-retest-2026-11-03/environment-final.json)。专用容器停止，数据库和文件卷、失败现场及证据保留；不清理原应用数据。

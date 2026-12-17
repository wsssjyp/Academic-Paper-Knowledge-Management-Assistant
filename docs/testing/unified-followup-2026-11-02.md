# 统一评测修复与隔离验收（2026-11-02—03）

**结论：主要代码已实施，整体未通过验收。** 正式业务交付17/18，未达到18/18；路由与真实论文链路仍有P1。遵守本轮最多两轮Review→修复的约定，停止扩展自动修复。阶段18–26保持进行中。

普通应用未部署、迁移或切换数据；保留LangGraph、内部MCP、agent-state-v1、历史及既有数据。独立环境为 `paper-followup-evaluation-20261102`，数据库 `followup_acceptance`，独立用户/卷/沙箱，API端口28880。原测评和已有工作区修改未覆盖。冻结与测试对象是包含这些既有修改的工作区快照，并非仅Git HEAD；本轮未把用户原有修改混入模块提交。

## 分项结果

| 维度 | 结果 | 判定 |
| --- | --- | --- |
| 正式业务六类×三次 | 17/18 | 未通过18/18门槛 |
| 原80条路由 | 任务/角色72/80；必要参数44/48；澄清召回100%，精确率45.45%；禁止动作100%，依赖93.75% | 未通过；仅原评分器回归 |
| 新40条人工路由集 | 已列完整上下文/预期与争议，未收到逐条裁决 | 正式验收待完成 |
| 真实六论文 | 6份版本化PDF与SHA256冻结；4篇入库失败，2篇在重复故障后停止尝试；0篇ready | 未通过 |
| 真实9查询/6专业任务 | 所需论文未成功入库，全部阻塞；未测得检索质量，专业任务0/6交付 | 未完成，不能替换为模拟语料通过 |
| PostgreSQL16迁移与账本 | 16.15，revision 0019；4项真实事务/并发检查通过 | 指定范围通过 |
| 预算HTTP | 20,000准确停止、提高500,000后同Run续行交付、过期Checkpoint拒绝；独立500,000任务交付 | 指定范围通过 |
| 确定性编译/隔离/SSE/产物 | 18项通过 | 不等同于全部底座验收 |
| 记忆/上下文 | 真实召回、遗忘排除、手动整理、来源回读；重启后Checkpoint哈希一致及遗忘状态保留 | 指定范围通过 |
| 同会话队列 | 序号、幂等、两任务交付及串行顺序通过 | 指定范围通过 |
| 模型写作→候选接受→编译 | 授权后路由ValidationError，暂停，未产出候选 | 全链未通过；不是编译器失败 |
| 后端离线 | 752通过、3跳过、0失败，共755；冻结前后源码一致 | 离线指定范围通过 |
| 浏览器/类型 | 11项模拟HTTP浏览器检查与TypeScript检查通过 | 不代表真实后端界面验收全部完成 |

各维度不合并通过率。失败、暂停及阻塞不移出分母。

## 实现和审查

实现内容见[实施记录](../changes/2026-11-03-unified-evaluation-repair.md)。主要包括模型能力快照与输入预算、根Run持久预算账本、闭合工具调用投影、有界子任务观察、可纠正控制错误、共享引用/格式纠错、路由限制保留及额度界面。

第2轮审查发现的三个P1——恢复执行取消Checkpoint、根剩余时间未约束正在执行的调用、缓存命中未结算预留——已修复，并通过新增定向回归及最终离线测试。[审查原记录](unified-followup-2026-11-02/review-2.md)保留修复前结论，不追溯覆盖。首次离线741通过/4失败/3跳过的证据也保留；最终为752/0/3。

模型新策略默认关闭，只有隔离环境启用。模型窗口为精确当前供应商/请求模型的显式配置，未按名字猜测；窗口1,048,576、输出预留8,192、安全余量52,429、输入预算987,955。缺少匹配tokenizer，本轮输入计数为UTF-8保守估算；供应商用量单独记录。能力依据见[配置来源](unified-followup-2026-11-02/environment-capabilities.json)。未对普通部署启用能力或新迁移。

本轮是代码与窗口策略组合后的结果；未执行独立真实64,000兼容对照，不能分别归因两者的改善。真实长历史检查为手动整理：估算输入167,074→75,769，保留8GB/42约束并验证原文回读；不据此宣称所有自动整理故障路径通过。

## 未解决问题

1. **P1：路由识别失败及过度澄清——部分修复，后续处理。** 固定业务 `experiment_1` 因intent ValidationError进入waiting_for_input，测评Runner随后取消以收束，仍记交付失败。原80条必要参数和澄清精确率未达标，仍遗漏一条任务依赖。授权写作链同样在识别阶段暂停。不得将单纯暂停说明计为成功。


   2026-11-03状态补充：已修复模型输出中`primary_intent`与合法任务列表不一致的冗余摘要字段问题，在模型解析边界确定性归一化并记录修改前后值；严格任务、参数、依赖和来源校验保留，56项定向回归通过。该修复不证明原两次ValidationError均为同一原因。其余路由问题暂缓处理；后续仅纳入导致校验失败、异常暂停、不必要等待或阻断执行的问题。原澄清精确率45.45%仅代表与旧标签的一致程度，6条标签不一致案例不直接认定为6次产品缺陷；旧成绩与失败原证据不变。

2. **P1：真实论文关系入库冲突。** DPR报 `uq_paper_relations_edge` 唯一约束冲突：重复的 `IMPROVES_ON` 关系导致事务失败。论文未达到ready。
3. **P1：Embedding批量不匹配。** Sparse/Dense、MPNN及数据库最终状态中的MoleculeNet均被真实服务拒绝，错误明确说明批量不能超过20。未绕过生产上传/解析/标签/索引流程；其余两篇在同类故障重复后停止，未假定通过。
4. 新40案例人工裁决、六专业任务原文事实/引用复核、模型候选接受编译链仍未完成。完整崩溃/未知写恢复故障演练、真实64,000对照及有效计价金额上限验收也未完成。

## 测试数据

原六类固定输入和原80条评分器均保持不变。固定输入及其SHA256在[正式18次证据](unified-followup-2026-11-02/live-final18-ready.json)中；本轮未修改旧标签或旧成绩。

真实论文固定为DPR 2004.04906v3、Sparse/Dense 2005.00181v3、MPNN 1704.01212v2、MoleculeNet 1703.00564v3、LoRA 2106.09685v2、QLoRA 2305.14314v1。PDF、哈希、页数与证据预览见[语料清单](unified-followup-2026-11-02/public-corpus/corpus-manifest.json)，9查询和6任务在 `deploy/followup-evaluation/corpus.py` 中冻结。论文文件就绪不等于入库或专业验收通过。

[人工复核清单](unified-followup-2026-11-02/intent-human-review.md)的40例保持待裁决；“可以，就先这样吧”仅按先保持现状处理，未解释为逐条金标批准，也未用于提示调优。

## 用量、失败成本及验收脚本问题

- 正式18次加授权写作链共19个根任务的账本已知模型用量为1,782,904 token。该范围最后没有未知模型用量行；其中暂停实验13,433 token、授权写作暂停13,187 token，失败消耗不扣除。
- 原80条路由捕获已知用量525,418 token，包含失败预测，不从统计中删除。其他预算/底座探针单独留有账本或事件，不能把上述两项当作全部费用。
- 论文逐chunk标签提取、后台记忆提取及Embedding缺少完整可汇总账单，均标记未知；未配置有效金额计价，本轮总费用未知，不能按零报告。
- 重启后过早连接的预备尝试发生HTTP断连，未创建业务Run；记录 `live-final18.json` 和 `budget-http.json`，没有覆盖或冒充正式通过。健康核验后以新名称运行正式批次。
- 早期预算辅助脚本因Windows GBK写入失败留下空文件；从已持久化SQL只读恢复为 `budget-http-recovered.json`，未重放未知写操作。
- 另一预算辅助脚本只检查Run行的Checkpoint，漏读会话state，错误报续行失败；按实际界面路径补测为[thread-state预算结果](unified-followup-2026-11-02/budget-http-thread-state.json)，全部通过。旧尝试保留并标为脚本问题，未作为产品P1。
- 首次写作探针停在预期授权关口；授权后的独立尝试才用于写作链判断。诊断收集脚本处理空final_answer时曾报错，修正读取逻辑后只读采集，没有重执行业务。

## 证据入口

- [最终分项JSON](unified-followup-2026-11-02/final-summary.json)、[源码冻结哈希](unified-followup-2026-11-02/frozen-source.json)
- [离线总结](unified-followup-2026-11-02/offline-release-summary.json)、[完整日志](unified-followup-2026-11-02/offline-release-pytest.log)、[浏览器证据](unified-followup-2026-11-02/browser/summary.json)
- [正式业务18次](unified-followup-2026-11-02/live-final18-ready.json)、[账本与持久诊断](unified-followup-2026-11-02/persisted-diagnostics.json)
- [原80条路由成绩](unified-followup-2026-11-02/intent-report.json)、[来源哈希/模型与调用配置](unified-followup-2026-11-02/intent-metadata.json)
- [真实PG预算检查](unified-followup-2026-11-02/budget-postgres.json)、[HTTP预算续行](unified-followup-2026-11-02/budget-http-thread-state.json)
- [18项沙箱/编译检查](unified-followup-2026-11-02/sandbox-results.json)、[上下文与记忆](unified-followup-2026-11-02/live-foundation.json)、[重启后核验](unified-followup-2026-11-02/restart-after.json)、[队列](unified-followup-2026-11-02/queue.json)
- [论文链路结论](unified-followup-2026-11-02/public-corpus-acceptance.json)、[生产入库尝试](unified-followup-2026-11-02/live-public6-ingestion-only.json)、[最终数据库状态](unified-followup-2026-11-02/paper-database-final.json)、[被入库阻断的9查询](unified-followup-2026-11-02/public9-blocked.json)
- [授权写作链](unified-followup-2026-11-02/writing-chain-authorized.json)

图谱MCP工具不可用，generation及coverage未知；采用精确源码和测试回退，不作全仓完整性声明。没有普通应用发布或数据切换，也没有将本轮记录为阶段18–26完成。

验收结束后已停止本轮6个专用容器，独立数据库卷和全部证据保留，未删除或切换数据。见[环境收束记录](unified-followup-2026-11-02/environment-final.json)。

# 阶段 26 — 长期记忆有效性、相关性召回与治理完善

实施日期：2026-10-28—2026-10-29。

状态：进行中。本轮交付实现和离线验证；真实 PostgreSQL/Qdrant/模型、应用迁移及数据切换尚未验收，不登记阶段完成。阶段 18–25 的状态及验收结论保持原样。设计依据：`docs/plans/phase-26.md`。

## 实现

- PostgreSQL 新增条目、不可变修订、来源证据、遗忘抑制、幂等变更、项目模式、来源任务和索引任务。只有有效、当前版本、在有效期内且未被抑制的条目参与召回。明确更正检查旧目标、基础版本、用户原话和来源时间；固定或模糊冲突待确认。精确重复合并来源，近似重复只产生待确认建议。
- 人工条目、用户输入提取、Agent 更新建议、画像和历史导入经统一提交服务。来源原文从拥有者对应的 Run/笔记修订读取；模型推测和无登记结果类型的成功回执不能生成有效事实。正式正文、编译、章节状态继续读业务记录。
- 用户输入与 Run 提交在同一事务登记来源事件，后台逐事件处理，包含失败和取消 Run 中实际已提交的用户输入。提取在锁外执行，提交使用独立记忆锁、版本与租约检查。保留五次重试、退避和人工重试。旧 Store 笔记使用独立 journal 锁；前台不运行提取，启用新方案后停止旧研究内容自动追加。
- 独立异步 Qdrant collection 按 Embedding 模型、端点、维度和索引版本隔离；manifest、payload 索引、条目 ID/版本 point ID、事务索引队列。服务端固定用户和项目/显式全局偏好过滤；Qdrant 只给候选标识，最终内容回查 PostgreSQL。
- 语义候选 40、事实键精确匹配、固定项优先、默认最多 12 条，记忆预算为总字符预算的四分之一。Embedding/向量查询合计默认两秒，异常或超时降级到固定项及精确匹配；数据库错误不回退内存。固定项溢出和未整理输入覆盖不足明确标记。
- 每次模型调用重新检查条目版本、权限、状态和有效期，并刷新模型系统上下文；退休的记忆工具缓存不重新注入。Run 留存实际使用引用、方法、同步水位、成本与降级信息。子任务只接收主 Agent 显式选中的当前 Run 引用并再次核验，不获得长期记忆写权限。
- `/api/v2/memory` 提供分页列表、来源与修订、创建/修订、检索、确认/拒绝、固定/取消、归档、遗忘和恢复、项目模式、诊断与重试。修改携带基础版本及幂等键。全局偏好可在项目面板管理；其他项目事实不能跨项目读取。
- 工作笔记保留章节及自由笔记/历史，增加有效、待确认和已失效/遗忘视图。保留未保存编辑、刷新和项目切换保护。研究画像使用条目 ID 与版本共同检查替代后的 CAS，固定画像修改和建议应用进入待确认流程。
- 历史导入支持预览、固定截止水位、分页续跑及来源修订/哈希幂等。旧笔记默认保守接为待确认候选，不自动把旧助手推断提升为事实。显式过期及整理建议由有界持久维护任务处理。CLI 提供索引初始化/重建，默认预览；没有应用启动批量导入。
- `off → shadow → on` 按项目持久配置。影子模式不改变模型输入；仅预留实验分组标签并记录 `experiment_enabled=false`，未启动线上 A/B。

## 文件

- 数据与接口：`backend/app/models/structured_memory.py`、`backend/app/agent/memory/structured.py`、`backend/app/api/memory_entries.py`、`backend/app/api/profile.py`、`backend/alembic/versions/0017_structured_memory.py`。
- 更新与运行接入：`backend/app/agent/memory/{pipeline,runtime,updates,files,backends}.py`、`backend/app/agent/runtime/core.py`、`backend/app/agent/subagents/{executor,roles}.py`、`backend/app/{repositories/conversation,services/workers,agent/service,agent/state/types,models/orm,main}.py`。
- 索引、召回、维护和评估：`backend/app/agent/memory/{index,recall,maintenance,evaluation}.py`、`backend/scripts/memory26.py`、`backend/tests/fixtures/phase26_memory_cases.json`。
- 前端：`web/components/{StructuredMemoryPanel,WorkNotesPanel}.tsx`、`web/app/profile/page.tsx`、`web/lib/{api,types}.ts`、`web/e2e/phase26-memory.spec.ts`。
- 回归：`backend/tests/test_phase26_{lifecycle,index,recall,runtime}.py`；旧画像/记忆测试适配新的显式测试注入和仅建议写入口。

## 验证与审查

最终可复现命令、结果与两轮有界审查记录见 `docs/testing/phase26-memory-2026-10-29.md`：后端 284 passed、2 skipped，19 项浏览器用例及 TypeScript 检查通过。本轮使用显式 SQLite SQL 替身、Qdrant-local、固定模型/候选回放及浏览器模拟 API。这些验证不能证明 PostgreSQL 分布式锁、真实 Qdrant payload 索引性能或真实模型提取/检索质量。

评估语料共 80 个固定标注多轮案例，20 个保留案例；输出 Recall@K、当前事实选择、失效事实误用、无依据写入、上下文成本及延迟。保留集记录：`docs/testing/phase26-memory-replay-holdout.json`。结果为固定候选回放；没有写入预测时无依据写入率为 null，不据此宣称真实模型效果改善。

## 发布与待验收

本轮未执行真实迁移、导入、collection 初始化、应用部署或模式切换，未改写或清理既有数据。新模式默认 off，`agent-state-v1` 与原始会话保留。真实服务验收后才可更新 backend、worker、web 为同一版本并逐项目切换。

维护命令在 backend 目录执行：

```powershell
python scripts/memory26.py evaluate --split holdout
python scripts/memory26.py preview-import --user USER --project PROJECT
python scripts/memory26.py init-index
python scripts/memory26.py rebuild-index --user USER --project PROJECT
```

需要实际导入或初始化时显式加 `--apply`；本轮未执行。迁移到 `0017_structured_memory`、独立服务的实际隔离/租约/重启恢复/索引删除失败、真实 Embedding 两秒期限和模型提取质量、历史导入后人工确认及普通应用发布，均为后续验收项。

遗忘停止长期召回并抑制旧来源，保留审计和原始会话；不承诺清除既有会话中的原文。历史导入的保守候选需要人工确认。Codebase Memory 工具本轮未提供，源码核验采用定向文件检查，未声称图谱覆盖完整。

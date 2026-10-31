# 最近功能简单真实冒烟测试

日期：2026-10-31（Asia/Shanghai）。用户要求测试最近几个阶段，内容保持简单。

结论：基本对话、真实记忆语义召回及遗忘、短历史整理队列、历史重启恢复通过。
资料子 Agent 的 Skill → MCP → 带证据交付 → 主审核链路取得真实通过证据，
但主 Run 最终交付失败，整体冒烟未通过。未将任何阶段登记完成。

## 环境和范围

- 当前工作区源码，独立 Compose 项目 `paper-recent-smoke-20261031`。
- PostgreSQL 16、Redis 7、Qdrant 1.13.2、真实 HTTP MCP contract、真实聊天模型
  `deepseek-v4-flash` 和已配置的真实 Embedding 服务，无模型/数据库替身。
- 独立库实际迁移到 `0018_context_history`，已通过 SQL 单独核对 revision。
- 仅在测试 API 启用意图 Router 和上下文管理，测试项目按 off → shadow → on 启用记忆。
- 使用新注册用户、新建项目和一句人工构造的消融材料：基线 80%、移除模块 X 后 75%，
  未提供样本量、随机种子和误差范围。材料明确标注为合成测试数据。
- Sandbox 关闭；不访问普通应用数据库、目录或论文库，不做普通应用部署、历史清理或模式切换。
- 测试结束后已移除本次专用容器和网络；保留独立测试卷便于定位。

## 测试结果

| 简单场景 | 结果 | 证据和限制 |
|---|---|---|
| 服务就绪与迁移 | 通过 | PostgreSQL/Redis/Qdrant/MCP 就绪；SQL revision 为 0018 |
| 一句话普通问答与 Router | 通过 | 真实模型完成，记录 intent.recognized；8.34 秒 |
| Run 重复入队 | 通过 | 同一幂等键返回相同 Run ID，没有重复创建 |
| 手工记忆 → 后台索引 → 语义召回 | 通过 | 查询使用 semantic 方法，候选 1 条，degraded=false，约 174 ms |
| 遗忘后过滤及重启持久性 | 通过 | 遗忘条目不再进入召回，重启后状态仍为 forgotten |
| 专业资料任务，默认 20,000 token | 失败 | Router 和两个主模型调用合计 20,027 token，派发前触发 max_tokens；10.23 秒 |
| 同类单材料任务，隔离预算 100,000 | 部分通过 | 子任务真实完成并 accepted，但主 Run 最终失败；48.78 秒 |
| 子任务读取固定 Skill | 通过 | subtask.tool.finished 中 read_subagent_skill=ok，含入口与交接规范读取 |
| 子任务真实 MCP 阅读材料 | 通过 | project_material_read=ok，返回材料原文与行号证据 |
| handoff 和主 Agent 审核 | 通过 | handoff=ready、带 evidence，持久 review=accepted |
| Checkpoint 历史读取和 API 重启 | 通过 | 独立重启用例的 14 条消息完整相同；会话授权 cookie 继续有效 |
| 短对话手动整理 | 通过 | 持久 Run 幂等、没有新增用户消息，返回“无需整理”，summary_version=0 |
| 另一用户访问上下文 | 通过 | 实际认证用户跨用户读取返回 404 |

这里的整理测试仅验证短历史安全跳过与持久队列，没有验证长对话的真实模型摘要质量。
记忆用例验证手工确认条目和真实语义索引，没有把后台用户输入提取质量登记通过。
本轮不覆盖写作/实验角色、沙箱编译、Checkpoint Redis 缓存、压力或故障注入。

## 已确认的问题

### P1：简单资料任务仍不能稳定完成最终交付

默认预算用例 `4d31b827-e5d6-43de-869d-e06263a7d80b` 在派发前失败。
事件中的 Router、两次主模型 total_tokens 分别为 6,407、6,530、7,090，
日志明确为 `run exceeded max_tokens`，前端/API 仅显示 `Tool execution failed`。

为了区分预算与协作实现，只在隔离环境中将总预算提高到 100,000，补测一次
`e75799a3-60d5-40fa-964c-8a19f49e7c19`。其子任务
`d27d2806-faa7-5214-9855-d1a66c2ddc5e` 已完成且审核 accepted；
Skill、真实 MCP、证据引用、输出分页读取及主审核均有持久事件支持。

但同一 Run、没有新用户输入时，记录到三次 intent.recognized，revision 为
1 → 2 → 3。子任务固定 revision=1，计划固定 revision=1，而最新意图为 3。
最终检查因此提示“需要资料 Agent 的已审核结果”及“必须为当前意图修订重新记录任务计划”。
主 Run 最后再次因 max_tokens 失败；最后成功 Checkpoint 已计 90,794 tokens、10 次迭代。

源码 `backend/app/agent/runtime/core.py::_prepare_context_node` 在来源消息不可见或
治理版本变化时使意图过期；最终检查仅接受当前 revision 子任务。本轮证据确认了
版本反复变化及其交付阻塞，没有进一步断言是哪一个治理来源触发，也没有修改这些逻辑。
提高预算未解决问题，不应将其作为修复结论。

### P2：历史消息展示时间随整理 Checkpoint 改变

基线先读取历史、执行短历史整理、再重启读取时，8 条消息的 ID、角色、正文和其他字段一致，
但 created_at 全部从 `2026-10-31T09:13:14.848487+00:00` 改为
`2026-10-31T09:13:17.836388+00:00`，同时 checkpoint_id 改变。
这是整理前后快照元数据差异，不是消息丢失；按消息原始发生时间展示仍需复核。
单独“不插入整理、仅重启”的用例中，14 条消息包括元数据完整相同。

原始基线 JSON 保留了早期整包相等断言的 false，随后追加按稳定消息字段核对的通过记录；
不能将该整包断言当作历史内容丢失证据。

## 证据和复现

- `docs/testing/recent-features-smoke-2026-10-31.json`：默认预算测试、记忆、上下文、原始历史及复核。
- `docs/testing/recent-features-specialist-2026-10-31.json`：预算补测、子任务原始事件、交接、审核和 Checkpoint 诊断。
- `deploy/recent-smoke/README.md`：独立环境启动、两组探针和停止命令。

准备环境时修正了测试编排的 MCP secret 长度、允许的容器主机别名和本地 HTTP 代理设置；
现有本机旧镜像缺少当前源码声明的 markdown-it-py，在专用测试派生镜像中补齐。
初版探针跳过 shadow 直接启用 on 被 409 正确拒绝，已按项目模式契约调整。
这些准备问题未归为应用功能缺陷，也未替换普通应用镜像或修改用户配置。

本轮只增加测试编排、探针和记录，未修复业务代码；阶段 18–26 的状态保持不变。

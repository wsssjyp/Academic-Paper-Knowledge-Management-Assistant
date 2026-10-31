# 上下文压缩、历史找回与临时支线管理实施记录

日期：2026-10-29。依据 `docs/plans/context-compression-and-history-retrieval.md`。

状态：实现与离线回归；真实 PostgreSQL/Qdrant/模型验收及应用切换尚未执行。
新增能力默认关闭；保留 `agent-state-v1`、现有原始 Checkpoint 与应用数据。
阶段 18–26 的状态和真实环境验收结论保持不变。

## 已实现

- 独立 `context_state` 保存带来源任务记录、覆盖范围、原文 hash、压缩水位、分类缓存与支线状态，不依赖 `memory.summary`。
- 统一计量指令、工具 schema、摘要、原始轮次和回读；工作预算 64,000，常规水位 75% / 50%，4 个真实用户轮次间隔，20% 减量门槛，最多 3 批摘要。模型窗口、输出预留、匹配 tokenizer 均显式配置；未知 tokenizer 使用标注的保守估计。
- 固定指令与工具顺序稳定，动态运行/记忆块后置；摘要、分类、回答、检索和回读分别记账。缺失供应商 usage、缓存和费用数据保持未知；供应商实际输入可向上校准预算估计。
- 中央图定义保留旧 `agent` 节点身份作为准备/提交入口，新增 `model` 与 `context_recovery`；摘要与准备输入先 Checkpoint，再正式生成。模型节点恢复时重新核验治理版本，变化即重新准备；已完成写工具不重放。
- 硬预算下只外置已保存原文和关键词投影的大型工具正文，再处理较早完整轮次。必要输入无法安全容纳则使用现有 `waiting_for_input` 暂停，新增恢复类型继续同一 Run。
- PostgreSQL 历史来源、分块、覆盖/回填/检索游标/向量任务；关键词与独立版本化 Qdrant collection 的 RRF 候选，最终权威回查。语义不可用时明确降级，分页整体输入按约 2,000 tokens 控制。
- `context_search`、`context_read` 为 Runtime 本地只读能力，作用域由服务端注入。子任务只检索明确分配引用；自身待审的运行上下文与对外交接审核分开，正式审核状态由真实持久子任务及父 Run 校验。
- 更正、遗忘、过期、审核撤销与会话 tombstone 即时阻断自动注入/读取；无法证明旧生成内容依赖安全时保守屏蔽。原始历史继续保留。
- 用户范围内相同工具正文按 hash 复用文件，每次调用独立记录；同一调用身份返回不同正文报冲突。下载使用实际 API 并保留 `/download` 兼容路由。
- 完整临时支线在高置信分类及无约束/未完成操作时才移出后续输入；混合、否定、约束与不确定轮次保留。明确切换更新主任务，追问可重新纳入，不自动创建主任务续跑。
- 聊天面板提供预算、持久整理结果、覆盖/降级、支线恢复和分页原文；手动整理复用持久队列、锁和幂等键，不创建用户消息，不执行业务工具；上下文暂停时只提供同 Run 恢复。

## 主要文件

- `backend/app/agent/context/`：预算、引擎、支线、usage、Runtime 适配、历史服务、语义索引和工具。
- `backend/app/agent/{runtime,state}/`：图节点、事务恢复与确定的整理运行边界。
- `backend/app/api/context.py`、`backend/app/models/context_history.py`、`backend/alembic/versions/0018_context_history.py`。
- `web/components/ContextPanel.tsx`、`ResearchChat.tsx`、`ResearchTimeline.tsx` 与 API/types。
- `backend/tests/test_context_{engine,history,runtime,api}.py`、`fixtures/context_cases.json`，以及旧图/队列迁移回归。
- `web/e2e/context-management.spec.ts` 与 `web/playwright.context.config.ts`。

## 验证

- 80 条带来源/行为标注的 fixture，加预算、覆盖、治理、持久恢复、SQL 权限/审核、usage 和 API 专项回归。
- 新增及既有 Runtime、历史 facade、Run 状态守卫、队列、专业协作、阶段 26 治理与会话删除的相关组合回归，共 518 项通过。
- 9 项隔离 Mock Playwright 通过；覆盖默认关闭、刷新、幂等整理、同 Run 恢复、暂停禁止新整理、原文分页、支线恢复、未知用量及 1440/768/390 宽度；已检查截图。TypeScript 检查通过。
- 0018 升降级 SQL 离线生成，HTTP 验收脚本仅执行 plan-only 模式；未连接真实服务。

最终命令与数量记录在 `docs/testing/context-management-offline-2026-10-29.md`。

## 必要修复与实施差异

1. 初始迁移过去使用不断增长的当前 ORM，并遗漏后续阶段表的排除。改为固定初始表成员清单，避免新历史表及既有后续阶段表被提前创建；没有执行应用迁移。
2. 维护 Run 没有用户消息，0018 将 `runs.user_message_id` 改为允许 NULL，ORM 显式保存 NULL；普通请求仍生成用户消息标识。降级只回填兼容元数据，不创建历史消息。
3. 未推断实际模型窗口，未知 tokenizer 采用保守估计；实际窗口和 tokenizer 匹配、摘要专业质量、支线分类阈值及真实费用均待隔离环境校准，不以离线 token 减少宣称节费。

## 后续隔离环境验收

步骤见 `docs/testing/context-management-offline-2026-10-29.md`。迁移、回填、向量索引与应用切换必须独立执行；本轮不将方案或既有阶段登记为真实验收完成。

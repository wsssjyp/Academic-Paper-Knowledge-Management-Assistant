# 阶段 25 实施记录

日期：2026-10-18。

状态：进行中。完整方案、代码和离线定向验证已交付；真实环境验收未执行，不登记阶段完成。完整设计见 `docs/plans/phase-25.md`。保留既有数据与历史；不部署或切换应用。

## 设计决策

- 主 Agent 专注规划、协调、分级审核、整合和长期记忆；专业任务统一委派。
- researcher 仅内部检索/阅读，writer 只交独立候选，experimenter 只读解读/方案及用户运行代码。
- 主 Agent 统一协调交接；普通任务自主推进，重要研究决策向用户确认。工作区执行授权及正式正文接受独立。
- 两个并行子任务；每任务最多两轮返工；资料缺口直接报告阻塞，不自动复算或重放未知操作。
- 四个项目维护 Skill；主 Agent 选取，快照固定版本，子 Agent 按需读取；程序校验结构与硬边界，主 Agent 审核专业质量。

## 实际实施

- 生产主运行时启用 `specialists-v1`。主 Agent 提交结构化计划；最终回答前必须取得所需角色的接受结果，或明确记录阻塞。普通交流及确定性操作可以不委派专业角色；自然语言任务分类及专业质量由主模型判断，程序不宣称能够证明其语义正确。
- 角色工具白名单在派发、恢复和实际调用三处限制；外部检索和子任务 Shell 不可见且不可执行。实验角色无写工具；写作角色只有授权时的自身输出写入。主 Agent 可读取精确来源审核，但发现性检索交给资料角色。既有业务关系创建仍走原审批。
- 派发包含目标、筛选上下文、验收要求、角色与技能；不复制完整父会话。下游仅接受当前父 Run 已审核来源，较长内容投影明确分页指针，避免无界上下文。子任务没有独立长期记忆，中断/失败继续沿用父取消传播和租约 fencing。
- 新增统一 ready/needs_input handoff。检查来源 ID、输出路径、技能加载回执、文件写入回执和写作候选内容。资料 ready 必须有实际来源，信息不足直接 needs_input。
- 审核存于既有 JSONB result，accepted/revision_requested/blocked 幂等且不可改判；返工原子创建独立 ID、namespace 和输出目录，最多两轮，保留技能快照、授权、上下文和原截止时间。失败/取消/未知结果不能接受，缺资料不能自动返工。
- 无沙箱研究同样使用 PostgreSQL 持久子任务队列，不回退内存。原同步接口只保留无新策略的明确测试注入/旧调用兼容；新专业委派必须使用持久调度。旧可能有写入的子任务拒绝自动恢复，需要协调，历史不清理。
- 四个项目维护 Skill 保存版本、SHA-256 和自包含内容快照，按角色限定，由主 Agent 选择。`read_subagent_skill` 只读取本任务选中的指定文件，恢复和委派工具重放均不重新选择新版源内容。原用户上传/沙箱技能机制保留，两者不能互相授予权限。
- `read_subagent_output` 支持主 Agent 分页审核；子任务只能读取主 Agent 分配的已接受来源。`save_reviewed_candidate` 直接将已审核 writer 的完整 candidate 交给原授权保存机制，不重新经模型复制正文；patch 仅为建议，不能当完整正文保存。正式稿仍由用户接受。
- 长工具输出 Artifact 绑定真实父 Run，调用 ID 加子任务前缀，避免子任务不是 Run 行导致的外键问题与跨子任务冲突。等待可重复，但仍消耗工具次数和时间预算；新主 Run 的原有时间预算额外包含十分钟子任务等待，token/次数上限不扩大。
- 前端按 Run 和子任务合并状态，展示角色、目标、技能版本、交付物元数据、审核理由/轮次及超时状态；不展示子任务完整未审候选、公开中间消息或 provider reasoning。新对话入口明确仅内部资料并提交 `allow_external_search=false`；历史不重写。

## 主要修改文件

- 后端：`agent/subagents/{roles,executor,durable,__init__}.py`、`agent/runtime/{core,run_manager}.py`、`agent/{service,governance}.py`、`agent/state/{definitions,types}.py`、`agent/tools/capabilities.py`。
- Skill：`agent/skills/managed.py`、`agent/skills/managed_builtin/*/SKILL.md`、`managed_builtin/shared/handoff.md`、`backend/pyproject.toml` 包资源声明。
- 前端：`web/components/{ResearchChat,ResearchTimeline}.tsx`、`web/e2e/phase25.spec.ts`。
- 新增测试：`backend/tests/test_phase25_{managed_skills,reviews,runtime}.py`。
- 文档：本记录、`docs/plans/phase-25.md` 和 `AGENTS.md` 的阶段 25 条目。

## 验证结果

均为显式替身/隔离内存存储和模拟 API 回归，未连接真实应用数据或模型。

后端在 `backend` 目录运行：

```powershell
python -m pytest tests/test_phase25_managed_skills.py tests/test_phase25_reviews.py tests/test_phase25_runtime.py tests/test_phase24_subtasks.py tests/test_phase20_runtime.py tests/test_phase21_graph.py tests/test_phase22_runtime.py tests/test_mcp_boundaries.py tests/test_governance.py tests/test_agent_runtime.py tests/test_phase23_compilation.py tests/test_phase23_progress.py -q
```

结果：170 passed。新测试分别为 Skill 27、持久审核 11、真实图/调度接口集成 26；其余为既有 Runtime/MCP/图定义/编译等回归。新集成测试真实执行主图→派发→队列调度→子图读取 Skill/取得证据→handoff→主审核→引用校验，只有模型和存储显式替换；不代表真实 PostgreSQL 锁或模型行为验收。既有 Qdrant 客户端产生一条不安全连接配置警告，本轮未请求向量服务。

前端在 `web` 目录：`npx tsc --noEmit --incremental false` 通过；`npx playwright test e2e/phase25.spec.ts` 使用已有 Edge，3 passed，覆盖角色去重、双任务、审核更新、未审正文隐藏、旧/新超时、新 Run 内部检索参数。既有 `phase23-chat.spec.ts` 两项使用 `PHASE23_BROWSER_CHANNEL=msedge` 通过；不与新测试重复计数。

四个 Skill 通过 skill-creator 的 `python -X utf8 .../quick_validate.py <skill目录>`。初次校验遇 Windows GBK 默认编码，改为显式 UTF-8；随后发现顶层 version 不符合标准，改放 metadata.version 后四项通过。

首轮联合后端回归发现 RunManager 的旧测试替身缺少新增属性，改为兼容读取后通过。新增长输出测试首次受本机上下文预算影响未进入持久化分支，固定隔离预算后通过。未据这些失败触碰本机私密配置。

## Review 与调整

- 第一轮独立只读 Review 发现一个 P1：写作意图过滤会隐藏精确论文读取工具。专业角色及主审核改为先保留精确读取可见性，再应用角色/授权白名单；新增真实 MCP contract 可见性回归。
- 第二轮独立只读复核确认该 P1 已修复，限定范围内无其余已确认 P0/P1。未进行第三轮自动 Review 修复循环。
- 后续自查补齐长交付物分页、直接引用已审核候选保存及子任务长工具输出的父 Run 归属；相关源范围和权限边界均有定向回归。

## 偏差、未验收项与部署条件

- 不新增数据库结构迁移；角色、技能快照、交接和审核复用现有子任务 JSONB。运行需现有 0014 及后续表结构和可用 Worker。
- 原始补丁不直接套用/写入正文；需要保存时由写作角色基于准确基础内容生成完整候选，主 Agent 审核并整合，防止把 diff 文本当作源文件。
- 真实模型的分类/拆分/审核质量、真实 PostgreSQL 并发审核与进程重启恢复、真实 MCP/沙箱候选保存和完整浏览器链路尚未执行。保留独立验收步骤；不能据 170 项离线结果登记阶段完成。
- `AGENTS.md` 因正式新增阶段规划而增加阶段 25 条目，说明专业角色、技能和审核边界；影响后续实施 Agent 的任务边界，不改开发协作角色及阶段 18–24 的状态。

本轮代码发现因无可调用 codebase-memory MCP 工具使用定向源码回退，不宣称图谱覆盖完整。

## 阶段边界

不创建真实沙箱、不连接或迁移原应用数据库、不调用真实付费模型、不清理会话/笔记/正文、不部署。保留用户既有 Dockerfile、docker-compose、配置、上传和文档变更。阶段 18–24 保持原状态。

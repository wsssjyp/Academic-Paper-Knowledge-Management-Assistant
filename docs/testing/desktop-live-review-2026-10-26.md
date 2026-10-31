# 桌面界面真实后端联调检查

日期：2026-10-26。基于用户“后端已启动，实际测试并列出需要后端配合的改进”的要求执行。本次是测试与改进评估，未修改业务代码、部署配置或项目阶段状态。

## 环境与范围

- 使用 `http://localhost:3000` 最新前端连接实际 `:8000` 后端；`:8080/api/v2/health` 同样返回 200，`:8080/chat` 包含新版界面框架。
- 浏览器检查桌面 1440×900；写作区另检查 1280×800，无页面横向溢出。没有执行手机验收。
- 当前身份为后端允许的 `default_user`。已有一篇论文、一个原有项目，原有会话列表为空。
- Postgres、Redis、Qdrant 和 MCP readiness 正常。`models: ok` 在健康接口中表示配置凭据存在；另通过真实对话与默认模型连接测试确认本轮聊天模型实际可调用，没有据此验证 embedding 或全部模型角色。
- 沙箱返回 `status=disabled`，未启用沙箱或执行新编译、Shell、正式稿接受、删除、迁移或清理。

## 已通过的真实操作

| 检查 | 结果 |
| --- | --- |
| 总览与前端 API 代理 | 健康接口返回 200，依赖状态正确显示 |
| 论文库搜索与清除搜索 | 搜索无匹配时显示空态，清除后恢复真实论文 |
| 论文详情 | 接口和摘要、标签、关系加载正常；元数据内容存在下述问题 |
| 新建项目与会话 | 通过页面创建独立测试项目和会话 |
| 异步研究对话 | 问题成功入队、真实模型回答成功，Run 最终 `completed`、`done=true`、`delivered=true` |
| 流式事件与历史 | 后端保留 `answer.delta`、`answer.validated`、`run.delivered` 等事件；刷新后回答恢复，Checkpoint ID 存在；过程卡有下述缺陷 |
| 草稿编辑/保存/恢复 | 只在测试项目 `main.tex` 文末追加注释，显示未保存；保存为 revision 1，刷新后注释与修订恢复 |
| 模型连接按钮 | 默认角色实际返回 `default: deepseek-v4-flash · ok`，等待期间按钮与刷新均禁用，完成后恢复 |
| 历史 PDF 文件 | 原项目可读到历史成功编译产物，PDF GET 返回 200、`application/pdf`、73,416 bytes；页面正确提示历史 PDF 为 revision 0，当前草稿为 revision 5 |

历史 PDF 在当前内置浏览器的 iframe 中呈黑色区域，浏览器控制台未捕获错误。仅确认接口和页面绑定正常，未将其渲染能力记为通过，也不能据此断言 PDF 文件损坏。需要普通 Edge 或其他支持 PDF 插件的浏览器复核，或增加可诊断的前端 PDF 查看器。

## 需要优先修复的问题

### P1：研究画像及建议接口无会话参数时稳定返回 500

实测：

- `GET /api/v2/profile` → 500，页面只显示 `HTTP 500`。
- `GET /api/v2/profile/suggestions` → 500。
- 两个接口在传入本轮真实 `thread_id` 后均返回 200。

后端日志明确为 `langgraph.store.base.InvalidNamespaceError: Namespace labels cannot be empty strings`，命名空间分别包含 `('default_user', 'memory', 'thread', '')` 和 `('default_user', 'memory', 'suggestions', '')`。

对应源码：`backend/app/api/profile.py:39`、`:71`，`backend/app/agent/memory/service.py:16`、`:114`。路由把缺失的 thread_id 转成空字符串，服务仍读取 thread/suggestions 命名空间。

**后端配合：** 无会话参数的全局画像查询只读取全局范围，不访问空 thread 命名空间；明确全局建议与会话建议的契约；线程写入缺失有效会话时返回清晰的 4xx。避免通过给空字符串换一个哨兵值而意外改变旧历史归属。

**前端配合：** 失败时展示可重试的业务提示，避免让空白表单看起来像已成功读取；必要时禁止在读取失败后覆盖保存。

### P1：现有论文标题、作者等元数据错位

实际论文 `31eecf8c1ed2070e04f012e15bce2788`：

- `title` 是 `Jiachen Li1, Hongyun Wang2, ... and Bolong Zheng1` 这一作者行。
- `authors` 是 `arXiv:2603.27993v1 [cs.CV] 30 Mar 2026`，年份和 arxiv_id 为空。
- 论文已标记 `ready`，详情和引用将继续使用错误字段。

当前源码 `backend/app/services/parser.py:84` 的标题提取按前 3 个块的字符长度选择最长者，不能保证找到真实标题。该逻辑足以说明需要补充解析验证，但本次没有上传/重新解析论文，不能用这次检查代替新入库链路验收。

**后端配合：** 使用 PDF 元数据、版面/字体信息和作者规则共同验证标题；在清洗前提取 arXiv 等元数据；为已入库数据提供保留 paper_id、关系及索引一致性的修正流程。需要重提取这篇存量记录，单改前端不能恢复真实标题。

### P2：刷新后重复过程卡，并错误声称做了论文检索

本轮任务只要求两句能力说明。Checkpoint 及 Run 事件证明唯一工具调用为 `plan_research_task`，没有实际调用论文检索。

刷新或离开再返回 `/chat` 后出现两张“研究过程”卡：一张展示真实规划工具，另一张显示“论文库检索完成”。

前端原因：

- `web/components/ResearchChat.tsx:675` 在没有当前 Run 时再次以 `processMessages` 构建历史工具时间线，与按消息 Run ID 加载的时间线并存。
- `web/components/ResearchTimeline.tsx:17` 的 `/search|retriev/` 会把 `plan_research_task` 中 `research` 的子串 `search` 误认成检索；Checkpoint fallback 因而生成错误标签。

**前端可独立修复：** 按 `run_id + tool_call_id` 统一去重，只在确实没有对应事件时使用 Checkpoint fallback；对规划工具精确分类，未知工具不推断成检索。回归应同时覆盖完成任务刷新、没有 active Run、事件历史存在和仅有 Checkpoint 的情况。

后端已经提供所需的 Run ID、工具调用 ID 和事件，本项不要求新增接口。

### P2：真实图谱论文节点显示为 `[object Object]`

实测图谱返回 8 个节点、8 条边。页面首个节点显示 `Node [object Object]`，关系大量以不易阅读的论文 ID 作为起点。

原因：`backend/app/repositories/paper.py:473` 将原始 `paper_to_dict(paper)` 直接作为论文节点，其字段是 `paper_id/title`；方向和方法节点使用 `type/name`。`web/app/graph/page.tsx:63` 只认识 `node.name`，否则调用 `String(node)`。

**前端可以先修复：** 显示 `name ?? title ?? paper_id`，识别论文类型，并用节点映射把边上的 ID 展示成可读标题；从论文详情提供“查看图谱”入口，减少手工粘贴 ID。

**后端建议配合：** 统一图谱节点为稳定的 `id/type/label`，边统一引用节点 ID；论文完整字段放在属性或独立 `paper` 中。若改契约，应与前端同步，保持现有接口兼容。

### P2：画像页的“当前线程”没有绑定实际会话

源码确认：`web/app/profile/page.tsx:71` 调用 `api.saveProfile(profile, scope)`，未提供第三个 threadId 参数；切换 scope 只改变标签，未重新加载对应会话画像。实际请求将发送 `thread_id: null`。

本轮没有点击画像保存，避免更改用户级研究偏好。因此这是由页面行为和源码确认的契约问题，不声称执行过写入复现。

**前端配合：** 显式选择项目/会话，或从对话进入时携带 thread_id；切换范围后读取对应资料，未选会话时禁用会话保存。

**后端配合：** 会话范围要求有效 thread_id，不能接受空命名空间并以 500 结束。与第一项一并解决。

## 后续体验改进

- 优先让研究回答成为视觉重点：仅一次规划的过程卡默认收起为简短状态行；工具、角色和 `ready/completed` 等状态使用中文业务名称，技术标识留在详情中。当前 `plan_research_task` 等名字直接暴露在主阅读区。
- 论文库可增加方法名搜索。真实输入 `PPCR` 当前无结果，因为只搜索标题、作者、方向，而此方法已在 `proposed_methods` 中。现有接口已有数据，前端可完成；这不是现有占位文字承诺的筛选功能失效。
- 沙箱关闭时明确提示“当前无法新编译”，避免空 PDF 状态仍引导用户在对话中请求编译。继续保留历史产物与过期修订提示。
- PDF 增加“新窗口打开”与加载失败回退，或使用统一查看器，以便区分文件不存在、权限错误和浏览器 PDF 插件不可用。当前不能把 iframe 元素存在视为渲染成功。

建议顺序：画像接口/范围绑定 → 元数据修正 → 过程卡真实性与去重 → 图谱契约/展示 → 其他体验。

## 测试数据与证据

- 项目：`桌面联调检查 2026-10-26`，ID `d995e7ff-e218-438e-9338-825e09eff398`。
- 会话：`6f3c3e45-f1b5-4541-abb1-c25b1cabed10`。
- Run：`e7579e41-bee4-4c0e-9e92-6f330270e1f4`，30 条持久事件。
- 测试草稿：`main.tex` 文末注释 `% Desktop live smoke 2026-10-26`，revision 1；未接受为正式正文。
- 测试记录保留以便复核；原项目 revision 5 只读检查，未保存或接受修改；没有删除论文、历史或文件。
- 本地截图在 `.taste-skill/live/`：`draft-saved.png`、`timeline-after-refresh.png`、`graph-node-error.png`、`profile-500.png`、`paper-metadata.png`、`model-connectivity.png`、`draft-original-1280.png`。截图未放入 Git，避免将应用内容作为产品资源提交。

本轮不改变阶段 18–25 的进行中状态或既有验收结论，不代表检索、上传解析、完整沙箱编译及正式发布链路已验收。

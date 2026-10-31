# 桌面联调问题修复与复验

对应问题记录：[真实后端联调检查](desktop-live-review-2026-10-26.md)。本轮修复业务缺陷与桌面体验，不变更阶段 18–25 的状态。

## 完成内容

1. **画像接口和范围绑定**：无会话参数时只读取全局命名空间；线程写入缺少会话返回 422，不再触发空命名空间异常；有会话参数时校验当前用户归属。存储不可用返回 503，不伪装为空画像或保存成功。前端增加明确的会话选择、范围切换加载、请求竞态保护、未保存修改确认及加载失败后的保存禁用。
2. **论文元数据**：优先使用有效 PDF title/author 元数据，缺失时利用首页文字字号和连续标题块，排除 arXiv 水印/机构行；清洗正文前提取首页 arXiv ID 和年份。新增单篇、默认只预览、显式应用且强制备份的维护命令。
3. **过程卡真实性**：按 Run 聚合事件和 Checkpoint 工具消息，不再独立重复渲染同一 Run；规划工具精确分类，避免 `research` 的子串被误判为 `search`，显示中文规划状态。兼容没有最终答案和仅有 Checkpoint 的历史，保留子任务信息隔离。
4. **图谱展示**：后端在保留旧字段的基础上提供 typed `id/type/label/name`，边增加 typed source/target ID 和显示标签；前端同时兼容新旧返回形状，显示论文标题及中文关系。论文详情提供图谱直达入口。
5. **体验**：论文库可搜索提出/比较的方法名，论文状态和模型角色中文化；仅有规划时精简过程展示。PDF 提供持续可见的新窗口打开入口、下载和 iframe onError 提示；沙箱关闭时明确说明当前不能新编译，保留历史产物和过期修订提示。

主要修改：`backend/app/{api/profile.py,agent/memory/service.py,services/parser.py,services/paper_metadata.py,repositories/paper.py,maintenance/repair_paper_metadata.py}`；`web/app/{profile,graph,library,settings}`，以及 ResearchChat、ResearchTimeline、DraftWorkbench、PdfPreview、SandboxPanel。

## 存量论文修正

维护命令只作用于 `31eecf8c1ed2070e04f012e15bce2788`。先核对原 PDF SHA-256 与数据库记录一致，再预览、备份并应用：

```sh
python -m app.maintenance.repair_paper_metadata --paper-id 31eecf8c1ed2070e04f012e15bce2788
python -m app.maintenance.repair_paper_metadata --paper-id 31eecf8c1ed2070e04f012e15bce2788 --apply --backup-file /data/uploads/metadata-backups/31eecf8c1ed2070e04f012e15bce2788-20261026.json
```

实际结果：

- 标题：Progressive Prompt-Guided Cross-Modal Reasoning for Referring Image Segmentation。
- 作者：Jiachen Li、Hongyun Wang、Jinyu Xu、Wenbo Jiang、Yanchun Ma、Yongjian Liu、Qing Xie、Bolong Zheng。
- 年份：2026；arXiv：2603.27993；去重键修正为 arXiv ID。
- 原 paper_id 和文件名保留，已有图谱关系与引用标识不变。
- 前后核对：**8 个 SQL 分块、7 条直接关系、8 个向量点保持一致**；逐点 ID、dense/sparse 向量哈希，以及除元数据以外的完整 payload 哈希一致。未重新生成 embedding 或改写 BM25 文档。
- 已同步数据库和 Qdrant 的 title/authors/year/arxiv_id。备份状态为 completed，保存在应用持久上传卷的上述 JSON；本地副本及前后审计为 `.taste-skill/live/metadata-repair-backup.json`、`metadata-before.json`、`metadata-after.json`，不进入 Git。

维护命令拒绝正在入库、原文件哈希不匹配、去重键冲突、缺失索引点等情况；SQL 提交失败会按原 point 恢复原元数据及缺失键，恢复失败标记 reconciliation_required。应用过程通过现有数据库清理保护函数延迟处理取消，避免 Qdrant 后台线程仍写入时退出 SQL 事务。系统强制终止后的 prepared 记录需要人工核对，不能把未知状态当作可自动重放。

## 验证

- 后端 **26 项唯一相关 pytest 用例通过**：MemoryService、parser、profile scopes、graph display、metadata repair。覆盖全局无会话读取、不同会话隔离、归属拒绝、缺失会话、存储不可用、作者行/水印误识别、多块标题、保留身份、SQL 失败补偿与取消保护。
- 前端 **34 项唯一相关 Playwright 用例通过**：10 项新增真实返回形状/竞态回归、21 项既有桌面/对话/草稿回归、3 项 phase25 子任务安全回归。首次冷编译导致的 2 项等待超时在热服务复跑通过，没有把超时算作功能通过。
- TypeScript 检查和 Next.js 生产构建通过，13 个静态页面生成成功。
- 后端只读 Reviewer 完成两轮有界审查。首轮发现元数据修复在取消期间的一致性问题，已修复并增加定向用例；第二轮未发现明确 P0/P1。

真实后端复验：

| 项目 | 结果 |
| --- | --- |
| 无会话 GET profile、suggestions | 均为 200 |
| 缺失会话的线程画像保存 | 422，无写入 |
| 测试会话画像 | 页面保存“桌面修复验证”，刷新并重新选择会话后恢复；全局画像未覆盖 |
| 原有会话历史 | 回答恢复；研究时间线 1 张，无虚构“论文库检索完成” |
| PPCR 方法搜索 | 找到真实论文，标题、8 位作者及年份正确 |
| 论文详情与图谱 | 从详情直达带 paper_id 的图谱；节点及关系可读，无 `[object Object]` |
| 依赖健康检查 | 原有容器恢复后，数据库、Redis、Qdrant、MCP 及 API readiness 正常 |

截图保存在 `.taste-skill/fixed/`，不作为产品资源提交。真实画像验证只改上轮独立测试会话 `6f3c3e45-f1b5-4541-abb1-c25b1cabed10`，未保存原项目正文或接受候选。

## 运行环境与限制

当前 `localhost:3000` 已运行本轮生产构建。后端和内部 MCP 已定向加载本轮源码并重启，存量修正已经写入现有持久数据。验收期间发现原有 Postgres/Redis/Qdrant/Web/Nginx 容器停止，已启动现有容器，保留原配置和数据卷。

没有执行正式镜像发布；容器代码的定向验证变更不能替代后续按已提交源码重建镜像。仓库原有 Dockerfile、config.py、docker-compose.yml 和其他用户未提交变更未纳入本轮提交。

PDF 仍使用浏览器原生 iframe，不声称已解决所有浏览器 PDF 插件兼容性；本轮增加可靠的新窗口/下载回退。沙箱保持关闭，未执行新编译、全容器发布验收、历史清理或项目阶段完成登记。

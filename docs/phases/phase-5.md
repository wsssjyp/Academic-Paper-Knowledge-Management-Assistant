# 阶段 5 完成总结 — 前端界面

**完成日期**：2026-09-08

## 目标实现情况

阶段 5 已完成论文助手的核心工作界面：

1. 左侧面板支持上传 PDF、展示论文列表和论文详情。
2. 上传成功后自动选中新论文，并展示方向、方法、数据集和摘要。
3. 右侧工作区提供“知识图谱”和“实验建议”两个标签页。
4. 知识图谱使用 React Flow 渲染论文 1-hop 子图，支持缩放、平移和 Minimap。
5. 实验建议支持输入研究问题、设置 Top-K，并展示报告的综述、实验方案、风险、下一步和来源。
6. 顶栏每 10 秒轮询后端健康状态。
7. `GET /api/papers` 从 Neo4j 读取论文列表，前端刷新后不再丢失论文库。

## 实际修改文件

| 文件 | 说明 |
|---|---|
| `frontend/package.json` | Vite / React / Tailwind / React Flow / lucide 依赖 |
| `frontend/src/App.tsx` | 页面骨架、后端状态轮询、论文加载和上传状态 |
| `frontend/src/services/api.ts` | 上传、论文列表、子图、建议和健康检查 API |
| `frontend/src/components/*` | 顶栏、论文列表、论文详情、图谱、建议表单等组件 |
| `frontend/src/components/ui/*` | 按钮、输入框、文本域、徽章和 Tabs 基础组件 |
| `backend/app/routers/papers.py` | `GET /api/papers` 接入 Neo4j |
| `backend/app/services/graph_store.py` | 新增 `list_papers()` |
| `backend/tests/test_graph_api.py` | 论文列表接口测试 |

## 验证结果

- 后端测试：`24 passed, 0 failed, 0 errors, 3 warnings`
  - 命令：`python -m pytest tests -q -p no:langsmith -p no:cacheprovider --disable-warnings`
- 前端构建：`tsc --noEmit && vite build` 通过
- 生产依赖审计：`npm audit --omit=dev`，`0 vulnerabilities`
- Neo4j 5.26.30 实例连接成功，schema 初始化成功
- 后端实际启动成功：`http://127.0.0.1:8000`
- 前端实际启动成功：`http://127.0.0.1:5173`
- 浏览器检查：桌面和 390x844 移动视口布局无重叠；图谱、建议、上传、列表和在线状态可用

图片检查显示 Neo4j Browser 已连接 `neo4j://localhost:7687`，后端驱动使用 `.env` 凭据连接成功。

## 与计划的偏差

- 没有生成独立的 `docs/plans/phase-5.md`，直接按 AGENTS.md 阶段目标实施。
- 为保证刷新后论文库可恢复，补充实现了 `GET /api/papers` 的 Neo4j 查询和前端加载逻辑。

## 遗留问题

| 级别 | 描述 |
|---|---|
| P2 | 尚未实际上传论文，OpenAI 标签提取和推荐生成没有产生真实 API 请求 |
| P2 | 上传去重注册表仍是内存版，重启后依赖现有文件和 Neo4j MERGE 的行为 |
| P2 | 前端暂未加入自动化浏览器测试 |

## 下一阶段就绪状态

阶段 6（测试 + 打磨）可以开始，重点应覆盖真实 PDF 上传、API 错误路径、浏览器自动化测试、移动端细节和性能。

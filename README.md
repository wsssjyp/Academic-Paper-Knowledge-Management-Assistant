# 论文助手

AI/ML 论文知识管理助手：上传论文 PDF 后自动解析文本、提取结构化标签，写入 Neo4j 知识图谱和 Qdrant 混合索引；用户提出实验方向后，系统通过三层上下文记忆、Query Rewrite、稠密向量 + BM25 混合检索和图谱上下文生成结构化实验建议。

## 功能

- PDF 上传、文本解析、元数据与去重
- LLM 标签提取：研究方向、方法、数据集、创新点、实验结果
- Neo4j 紧凑知识图谱：论文、方向、方法及关系；数据集、创新点和结果保存在 Paper 属性中
- Qdrant 稠密向量 + BM25 稀疏向量混合检索，使用 RRF 融合排名
- 实验建议工作台：thread 会话、追问、失败重试、来源绑定和结构化建议报告
- 三层上下文记忆：最近消息、rolling summary、全局/thread 局部研究画像
- 我的研究：手动画像字段、待确认自动建议、应用与忽略
- 前端界面：论文库、论文详情、知识图谱、实验建议工作台

## 技术栈

- 后端：FastAPI、Python 3.11+、PyMuPDF、Pydantic Settings
- 图谱：Neo4j Community 5.x（Bolt）
- 向量库：Qdrant 单节点，dense + sparse named vectors
- Embedding：阿里云百炼 `qwen3.7-text-embedding-flash`
- LLM：OpenAI 兼容聊天接口，默认 DeepSeek
- 会话存储：SQLite，`backend/data/recommendations.db`
- 前端：Vite、React 18、Tailwind CSS、React Flow、lucide-react
- 测试：pytest、FastAPI TestClient、Playwright

## 目录结构

```text
backend/                 FastAPI 后端
  app/
    models/              Pydantic 数据模型
    prompts/             LLM prompt 模板
    routers/             API 路由
    services/            PDF、标签、图谱、向量、BM25、建议服务
  tests/                 后端测试
frontend/                React 前端
  src/components/        UI 组件与页面组件
  src/services/          API 客户端
  e2e/                   Playwright E2E
docs/
  plans/                 阶段规划
  phases/                阶段完成总结
AGENTS.md                项目与 Agent 实施规范
```

## 环境要求

- Python 3.11+
- Neo4j Community 5.x
- Node.js 18+
- 阿里云百炼 DashScope API Key
- Docker（用于运行 Qdrant）

## 后端启动

1. 创建配置：

```powershell
cd backend
Copy-Item .env.example .env
```

2. 配置 `.env`：

```text
EMBEDDING_API_KEY=sk-your-dashscope-key
EMBEDDING_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
EMBEDDING_MODEL=qwen3.7-text-embedding-flash
# 可选；不设置时启动阶段动态探测向量维度
# EMBEDDING_DIM=1536
CHAT_API_KEY=sk-deepseek-...
CHAT_BASE_URL=https://api.deepseek.com
CHAT_MODEL=deepseek-v4-flash
QDRANT_URL=http://localhost:6333
QDRANT_COLLECTION=papers
# 可选；本地 Docker 无认证时留空
QDRANT_API_KEY=
BM25_INDEX_PATH=./data/bm25_index.json
NEO4J_URI=bolt://localhost:7687
NEO4J_USER=neo4j
NEO4J_PASSWORD=your-password
UPLOAD_DIR=./uploads
```

`OPENAI_API_KEY` / `OPENAI_BASE_URL` 仍可作为 embedding 和 chat 的兼容回退，但显式的 `EMBEDDING_*` 与 `CHAT_*` 配置优先级更高。

3. 安装依赖：

```powershell
python -m pip install -e ".[dev]"
```

4. 启动 Qdrant：

```powershell
docker compose up -d qdrant
docker compose ps
```

5. 启动 Neo4j，并确认 Bolt 端口 `7687` 可访问。

6. 启动后端：

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

后端启动时会初始化上传目录、Neo4j 约束和 Qdrant collection，并校验 BM25 统计与 Qdrant 文档数是否一致。

## 前端启动

```powershell
cd frontend
npm install
npm run dev
```

访问：`http://127.0.0.1:5173`

前端开发服务器通过 `/api` 代理到 `http://127.0.0.1:8000`。

## API 概览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 健康检查 |
| POST | `/api/papers/upload` | 上传 PDF，解析并写入 Neo4j、Qdrant dense + BM25 索引 |
| GET | `/api/papers` | 查询已入库论文 |
| GET | `/api/graph/subgraph/{paper_id}` | 查询论文 1-hop 子图 |
| POST | `/api/recommendations` | 根据研究问题生成实验建议 |
| GET/POST | `/api/recommendation-threads` | 查询或创建建议 thread |
| GET/PATCH/DELETE | `/api/recommendation-threads/{thread_id}` | 查询、重命名或删除 thread |
| POST | `/api/recommendation-threads/{thread_id}/messages` | 发起追问或原地重试失败消息 |
| PATCH | `/api/recommendation-threads/{thread_id}/profile` | 更新 thread 局部画像 |
| GET/PATCH | `/api/research-profile` | 查询或手动更新全局研究画像 |
| POST | `/api/research-profile/reset` | 重置全局研究画像 |
| GET | `/api/research-profile/suggestions` | 查询待确认画像建议 |
| POST | `/api/research-profile/suggestions/{id}/apply` | 应用画像建议 |
| POST | `/api/research-profile/suggestions/{id}/ignore` | 忽略画像建议 |

推荐请求示例：

```json
{
  "query": "如何提升 Transformer 的推理效率？",
  "top_k": 5
}
```

## 混合检索

每篇论文以 `title + abstract` 作为检索文本，同时写入 Qdrant 的两个 named vectors：

```text
dense  : qwen3.7-text-embedding-flash 生成的稠密向量
sparse : BM25 权重生成的稀疏向量
```

查询时两路独立检索，分别取候选集后使用 RRF（Reciprocal Rank Fusion）融合排名。任一路失败时会自动降级到另一路，只有两路都失败或都为空时才返回 404。BM25 的全局文档频率和 `chunk_id → unique_tokens` 映射持久化在 `BM25_INDEX_PATH`，启动时会校验 Qdrant 文档数量并在必要时自动重建。

## 索引迁移与重建

阶段 7 之后项目不再使用 ChromaDB，旧 `chroma_data/` 中的向量不会自动迁移到 Qdrant。升级后需要按以下顺序重建索引：

1. 启动 Qdrant：`docker compose up -d qdrant`
2. 配置 `EMBEDDING_*` 和 `QDRANT_*` 环境变量
3. 重新上传已有论文，让系统重新执行 embedding、BM25 统计和 Qdrant 写入
4. 确认 `backend/data/bm25_index.json` 已生成，且后端日志中没有文档数校验失败

如果只删除 Qdrant collection 但保留 `bm25_index.json`，启动时会根据文档数不一致自动重建 BM25 统计；如果两边的数据都清空，则需要重新上传论文。确认不再回滚到旧版本后，可以手动删除 `backend/chroma_data/` 释放磁盘空间。

## 知识图谱 Schema

节点：

```text
Paper Direction Method
```

主要关系：

```text
Paper -[:BELONGS_TO]-> Direction
Paper -[:PROPOSES]-> Method
Paper -[:COMPARES_WITH]-> Method
Method -[:IMPROVES_ON]-> Method
```

`Dataset`、`Innovation`、`Result` 不再创建节点。相关信息保存在 Paper 的 `raw_keywords`、`directions`、`proposed_methods`、`compared_methods`、`innovations`、`datasets`、`result_summaries` 和 `method_improvements` 属性中。推荐接口在 Neo4j 缺少图谱上下文时会使用 Qdrant 的 title 和 abstract 降级生成建议。

## 会话与记忆

推荐工作台使用 SQLite 持久化 thread、消息、rolling summary、全局研究画像和待确认画像建议。生成追问时加载最近 6 轮消息、thread summary 和研究画像，先执行 Query Rewrite，再复用 Qdrant + Neo4j 检索上下文。每 4 轮尝试更新一次 rolling summary；摘要失败不会阻断主报告。

上一轮来源只影响 Query Rewrite，不会作为本轮实验证据。主报告中的 `related_papers` 会在后端按本轮来源做代码级校验并裁剪。

## 测试

后端：

```powershell
cd backend
python -m pytest tests -q -p no:langsmith -p no:cacheprovider --disable-warnings
```

真实 Qdrant 集成测试默认跳过，设置 `RUN_QDRANT_INTEGRATION=1` 并启动 Qdrant 后启用：

```powershell
$env:RUN_QDRANT_INTEGRATION="1"
python -m pytest tests/test_qdrant_integration.py -q
```

真实 embedding API 可用性测试默认跳过，配置好 `EMBEDDING_API_KEY` 后启用：

```powershell
$env:RUN_EMBEDDING_API_TEST="1"
python -m pytest tests/test_embedding_api.py -q
```

前端构建：

```powershell
cd frontend
npm run build
```

前端 E2E（使用系统 Microsoft Edge）：

```powershell
cd frontend
npm run test:e2e
```

## 项目状态

阶段 1 至阶段 9 已完成：

1. 后端骨架 + PDF 解析
2. 标签提取
3. 知识图谱 + 向量存储
4. 实验建议 Agent
5. 前端界面
6. 测试 + 打磨
7. Qdrant 混合检索升级
8. 知识图谱 v2
9. 实验建议工作台与上下文记忆

更详细的阶段记录见 `docs/phases/`。项目实施规范与多 Agent 工作约定见 `AGENTS.md`。

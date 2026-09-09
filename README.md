# 论文助手

AI/ML 论文知识管理助手：上传论文 PDF 后自动解析文本、提取结构化标签，写入 Neo4j 知识图谱和 ChromaDB 向量索引；用户提出实验方向后，系统通过语义检索和图谱上下文生成结构化实验建议。

## 功能

- PDF 上传、文本解析、元数据与去重
- LLM 标签提取：研究方向、方法、数据集、创新点、实验结果
- Neo4j 知识图谱：论文、方法、方向、数据集、结果及关系
- ChromaDB 语义索引与 Top-K 检索
- 实验建议 Agent：图谱上下文 + LLM 结构化建议报告
- 前端界面：论文库、论文详情、知识图谱、实验建议

## 技术栈

- 后端：FastAPI、Python 3.11+、PyMuPDF、Pydantic Settings
- 图谱：Neo4j Community 5.x（Bolt）
- 向量库：ChromaDB 持久化
- LLM：OpenAI API
- 前端：Vite、React 18、Tailwind CSS、React Flow、lucide-react
- 测试：pytest、FastAPI TestClient、Playwright

## 目录结构

```text
backend/                 FastAPI 后端
  app/
    models/              Pydantic 数据模型
    prompts/             LLM prompt 模板
    routers/             API 路由
    services/            PDF、标签、图谱、向量、建议服务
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
- OpenAI API Key

## 后端启动

1. 创建配置：

```powershell
cd backend
Copy-Item .env.example .env
```

2. 配置 `.env`：

```text
OPENAI_API_KEY=sk-...
NEO4J_URI=bolt://localhost:7687
NEO4J_USER=neo4j
NEO4J_PASSWORD=your-password
UPLOAD_DIR=./uploads
CHROMA_PERSIST_DIR=./chroma_data
```

3. 安装依赖：

```powershell
python -m pip install -e ".[dev]"
```

4. 启动 Neo4j，并确认 Bolt 端口 `7687` 可访问。

5. 启动后端：

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

后端启动时会初始化上传目录、Neo4j 约束和 ChromaDB collection。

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
| POST | `/api/papers/upload` | 上传 PDF，解析并执行标签、图谱、向量写入 |
| GET | `/api/papers` | 查询已入库论文 |
| GET | `/api/graph/subgraph/{paper_id}` | 查询论文 1-hop 子图 |
| POST | `/api/recommendations` | 根据研究问题生成实验建议 |

推荐请求示例：

```json
{
  "query": "如何提升 Transformer 的推理效率？",
  "top_k": 5
}
```

## 知识图谱 Schema

节点：

```text
Paper Direction Method Dataset Innovation Result
```

主要关系：

```text
Paper -[:BELONGS_TO]-> Direction
Paper -[:PROPOSES]-> Method
Paper -[:COMPARES_WITH]-> Method
Paper -[:EVALUATED_ON]-> Dataset
Paper -[:HAS_INNOVATION]-> Innovation
Paper -[:ACHIEVES]-> Result
Result -[:ON_DATASET]-> Dataset
Method -[:IMPROVES_ON]-> Method
```

## 测试

后端：

```powershell
cd backend
python -m pytest tests -q -p no:langsmith -p no:cacheprovider --disable-warnings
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

阶段 1 至阶段 6 已完成：

1. 后端骨架 + PDF 解析
2. 标签提取
3. 知识图谱 + 向量存储
4. 实验建议 Agent
5. 前端界面
6. 测试 + 打磨

更详细的阶段记录见 `docs/phases/`。项目实施规范与多 Agent 工作约定见 `AGENTS.md`。

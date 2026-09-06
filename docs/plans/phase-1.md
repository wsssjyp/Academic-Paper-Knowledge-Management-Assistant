<!--
  Planner: Phase 1 — Backend Skeleton + PDF Parsing
  Generated: 2026-09-06
  Stage branch: phase/1-backend-skeleton
  AGENTS.md revision: 2026-09-06
-->
# Phase 1 — Backend Skeleton + PDF Parsing 实施规划

## 需求分析

搭建论文助手的 FastAPI 后端骨架，实现 PDF 论文上传与文本解析能力。用户通过 `POST /api/papers/upload` 上传 PDF → 服务端解析文本、提取元信息（标题/作者/abstract/arXiv ID）→ 生成去重键 → 保存文件到 UPLOAD_DIR → 返回 ParsedPaper JSON。

本阶段不涉及 LLM 调用、Neo4j/ChromaDB 存储，纯本地文本解析管线。

## API 契约

### POST /api/papers/upload

**Request**
```
Content-Type: multipart/form-data
Field: file (single PDF, max 50MB)
```

**Response** (200 — ParsedPaper)
```json
{
  "paper_id": "2501.12345v1",
  "title": "Attention Is All You Need",
  "authors": ["Ashish Vaswani", "Noam Shazeer", "..."],
  "year": 2017,
  "abstract": "The dominant sequence transduction models...",
  "arxiv_id": "1706.03762",
  "filename": "1706.03762.pdf",
  "full_text": "...",
  "chunks": ["chunk1...", "chunk2...", "..."],
  "dedup_key": "md5:abc123...",
  "file_hash": "sha256:def456..."
}
```

**Response** (400 — duplicate)
```json
{
  "detail": "Duplicate paper detected",
  "existing_paper_id": "2501.12345v1"
}
```

**Response** (422 — invalid file)
```json
{
  "detail": "File is not a valid PDF"
}
```

### GET /api/papers (stub)

返回空列表 `[]`。为后续阶段预留，本阶段仅注册路由桩。

## 后端原子任务清单

按 commit 粒度拆分为 4 个子任务，依赖关系线性（前一个完成后一个才能开始）：

### Task 1: pyproject.toml + config.py (commit: `feat: add pyproject.toml and config with Pydantic Settings`)

- 创建 `backend/pyproject.toml`：
  - Python 3.11+ requires
  - 依赖：fastapi>=0.115.0, uvicorn[standard]>=0.30.0, pydantic-settings>=2.0.0, PyMuPDF>=1.24.0, python-multipart>=0.0.9
  - [project.scripts] 入口 `paper-assistant = "app.main:main"` (optional)
  - [tool.setuptools.packages.find] include app*
- 创建 `backend/.env.example`：
  ```
  OPENAI_API_KEY=sk-...
  NEO4J_URI=bolt://localhost:7687
  NEO4J_USER=neo4j
  NEO4J_PASSWORD=password
  UPLOAD_DIR=./uploads
  CHROMA_PERSIST_DIR=./chroma_data
  ```
- 创建 `backend/app/__init__.py` (empty)
- 创建 `backend/app/config.py`：
  - class Settings(BaseSettings): 读取 OPENAI_API_KEY, NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD, UPLOAD_DIR, CHROMA_PERSIST_DIR
  - model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")
  - 模块级单例 `settings = Settings()`
- 创建 `backend/app/models/__init__.py` (empty)

### Task 2: PDF parser service + models (commit: `feat: add PDF parser service and Pydantic models`)

- 创建 `backend/app/models/paper.py`：
  - `class ParsedPaper(BaseModel)`: paper_id, title, authors: list[str], year: int|None, abstract, arxiv_id: str|None, filename, full_text, chunks: list[str], dedup_key, file_hash
  - `class TagSet(BaseModel)`: directions: list[str], proposed_methods: list[str], compared_methods: list[str], datasets: list[str], innovations: list[str], results: list[dict], method_improvements: list[dict]（为阶段 2 预留，本阶段不填充）
- 创建 `backend/app/services/__init__.py` (empty)
- 创建 `backend/app/services/parser.py`：
  - `parse_pdf(file_path: Path) -> ParsedPaper`:
    1. 用 fitz.open 打开 PDF
    2. 逐页提取文本块 (page.get_text("blocks"))
    3. 按 y 坐标排序，拼接为全文
    4. `clean_text()` 清理 artifacts：移除常见页眉页脚模式、参考文献之后的段落
    5. `extract_arxiv_id()`：正则 `\d{4}\.\d{4,5}(v\d+)?` 匹配 arXiv ID
    6. `extract_title()`：启发式——取前 200 字符中最大字号行、或全文首行（fallback）
    7. `extract_authors()`：启发式——在 title 之后 abstract 之前，匹配人名模式（大写字母开头、逗号分隔）
    8. `extract_abstract()`：匹配 "Abstract" 关键词后段落，直到下一节标题或空行
    9. `extract_year()`：从 metadata 或文本中提取四位年份
    10. `chunk_text(text, max_chars=8000, overlap=500)`：按字符分块，保留 overlap 重叠
    11. `compute_dedup_key(arxiv_id, title, first_author, year)`：优先 arxiv_id，无则 md5(title|first_author|year)
    12. `compute_file_hash(file_path)`：sha256
    13. paper_id 生成：arxiv_id 优先，无则 dedup_key
    14. 返回 ParsedPaper
- 所有辅助函数独立可测试（纯函数，不依赖外部状态）

### Task 3: Paper router (commit: `feat: add paper upload API endpoint`)

- 创建 `backend/app/routers/__init__.py` (empty)
- 创建 `backend/app/routers/papers.py`：
  - `router = APIRouter(prefix="/api/papers", tags=["papers"])`
  - `POST /api/papers/upload`：
    - 接收 `UploadFile = File(...)`
    - 校验 MIME type 为 application/pdf
    - 保存到 `UPLOAD_DIR/{uuid}.pdf`（去重检查 deferred 到正式文件名阶段）
    - 调用 `parse_pdf(temp_path)`
    - 去重检查：扫描已有论文的 dedup_key，重复则返回 400
    - 重命名文件为 `UPLOAD_DIR/{paper_id}.pdf`
    - 返回 ParsedPaper JSON
  - `GET /api/papers`：返回 `[]`（stub，为后续阶段预留）

### Task 4: FastAPI app entry point (commit: `feat: add FastAPI app entry point with CORS and route registration`)

- 创建 `backend/app/main.py`：
  - `app = FastAPI(title="论文助手", version="0.1.0")`
  - CORS 中间件：allow_origins=["*"]（开发阶段）
  - 注册 routers/papers.py 的 router
  - 启动时确保 UPLOAD_DIR 存在
  - `@app.get("/api/health")` 健康检查端点
- 首次 `uvicorn app.main:app --reload` 可启动

## 数据流

```
用户 PDF 文件
    │
    ▼
POST /api/papers/upload (multipart)
    │
    ▼
保存临时文件 → parser.parse_pdf()
    │
    ├── fitz.open → 逐页 blocks → 排序拼接 → clean_text()
    ├── extract_title / authors / abstract / arxiv_id / year
    ├── chunk_text(max_chars=8000, overlap=500)
    ├── compute_dedup_key / compute_file_hash
    │
    ▼
去重检查 (dedup_key 查内存/文件列表)
    │ 重复 → 400
    │ 新论文 ↓
    ▼
重命名 → UPLOAD_DIR/{paper_id}.pdf
    │
    ▼
返回 ParsedPaper JSON
```

## 验证标准

| # | 验证项 | 方法 |
|---|--------|------|
| 1 | `uvicorn app.main:app` 启动无报错 | 手动启动 |
| 2 | `curl -F "file=@paper.pdf" localhost:8000/api/papers/upload` 返回 title、authors、abstract、full_text | 手动 curl |
| 3 | arXiv PDF 的 arxiv_id 被正确提取（如 1706.03762） | 用标准 arXiv PDF 测试 |
| 4 | chunk_text 分块边界正确：8000 字符 + 500 重叠 | 单元测试 |
| 5 | 重复上传同一 PDF 返回 400 + existing_paper_id | 连续 curl 两次 |
| 6 | 非 PDF 文件返回 422 | curl 传 txt 文件 |
| 7 | `GET /api/health` 返回 200 | curl |
| 8 | UPLOAD_DIR 下生成 {paper_id}.pdf 文件 | ls 检查 |

## Git 分支与提交计划

```
master
  │
  └── phase/1-backend-skeleton
        ├── commit 1: feat: add pyproject.toml and config with Pydantic Settings
        ├── commit 2: feat: add PDF parser service and Pydantic models
        ├── commit 3: feat: add paper upload API endpoint
        └── commit 4: feat: add FastAPI app entry point with CORS and route registration
```

## 不涉及的内容

- 前端实现（阶段 5）
- LLM 调用 / OpenAI API（阶段 2）
- Neo4j / ChromaDB 集成（阶段 3）
- 实验建议 Agent（阶段 4）
- 测试文件（阶段 6）
- 去重的持久化存储（当前用内存/文件系统扫描，阶段 3 后走 Neo4j）

# 论文助手 Agent — 完整实施计划

## 概述

构建一个 AI/ML 论文知识管理助手。用户上传论文 PDF → 自动解析并提取结构化标签 → 构建 Neo4j 知识图谱 + ChromaDB 向量索引 → 用户查询实验方向时，agent 通过两阶段检索（语义搜索 + 图谱多跳查询）生成结构化建议报告。

## 技术栈

| 层 | 选型 |
|---|---|
| 后端框架 | FastAPI + Python 3.11+ |
| 前端框架 | Vite + React 18 + Tailwind CSS + shadcn/ui + ReactFlow |
| 图谱存储 | Neo4j 社区版 5.x（bolt 协议） |
| 向量存储 | ChromaDB（持久化模式） |
| LLM | OpenAI API（GPT-4o，标签提取走 structured output） |
| PDF 解析 | PyMuPDF (fitz) |
| 配置管理 | .env + Pydantic Settings |
| 测试 | pytest + FastAPI TestClient + Playwright |

## 知识图谱 Schema

**节点**

| 节点 | 属性 |
|---|---|
| Paper | paper_id, title, authors, year, venue, abstract, arxiv_id, filename |
| Direction | name |
| Method | name, method_type |
| Dataset | name, dataset_type |
| Innovation | summary |
| Result | metric_name, value |

**关系**

`
Paper -[:BELONGS_TO]-> Direction
Paper -[:PROPOSES]-> Method
Paper -[:COMPARES_WITH]-> Method
Paper -[:EVALUATED_ON]-> Dataset
Paper -[:HAS_INNOVATION]-> Innovation
(Paper)-[:ACHIEVES]->(Result)-[:ON_DATASET]->(Dataset)
Method -[:IMPROVES_ON]-> Method
`

## 项目结构

`
论文助手/
├── .agents/                     # 多 Agent 角色配置
│   ├── planner.toml             # 规划架构师
│   ├── backend.toml             # Python 后端工程师
│   ├── frontend.toml            # React 前端工程师
│   └── reviewer.toml            # QA 审查员
├── docs/
│   └── phases/                  # 各阶段完成后的 Planner 总结文档
├── backend/
│   ├── app/
│   │   ├── main.py              # FastAPI 入口，CORS，路由注册
│   │   ├── config.py            # Pydantic Settings (.env)
│   │   ├── routers/
│   │   │   ├── papers.py        # 上传/管理论文
│   │   │   ├── query.py         # 实验建议查询
│   │   │   └── graph.py         # 图谱数据 API（子图查询、节点浏览）
│   │   ├── services/
│   │   │   ├── parser.py        # PDF 解析 (PyMuPDF)
│   │   │   ├── tag_extractor.py # LLM 标签提取
│   │   │   ├── graph_store.py   # Neo4j 操作
│   │   │   ├── vector_store.py  # ChromaDB 操作
│   │   │   └── advisor.py       # 两阶段检索 + 建议生成
│   │   ├── models/
│   │   │   ├── paper.py         # Pydantic 数据模型
│   │   │   └── schema.py        # 图谱 schema 定义（NodeLabel/RelationType 枚举）
│   │   └── prompts/
│   │       ├── tag_extraction.py # 标签提取 prompt 模板
│   │       └── advisor.py       # 建议生成 prompt 模板
│   ├── tests/
│   │   ├── test_parser.py
│   │   ├── test_tag_extractor.py
│   │   ├── test_graph_store.py
│   │   └── test_api.py
│   ├── pyproject.toml
│   └── .env.example
├── frontend/
│   ├── src/
│   │   ├── App.tsx
│   │   ├── pages/
│   │   │   ├── Library.tsx       # 论文库列表 + 标签过滤 + 搜索
│   │   │   ├── PaperDetail.tsx   # 论文详情 + 标签展示
│   │   │   ├── Upload.tsx        # 拖拽上传 + 批量选择 + 去重提示
│   │   │   └── Advisor.tsx       # 实验建议查询 + 结构化报告
│   │   ├── components/
│   │   │   ├── GraphView.tsx     # ReactFlow 子图可视化
│   │   │   ├── PaperCard.tsx     # 论文卡片
│   │   │   ├── TagBadge.tsx      # 标签徽章
│   │   │   └── AdviceReport.tsx  # 结构化建议报告渲染
│   │   ├── lib/
│   │   │   └── api.ts            # 后端 API 调用封装
│   │   └── types/
│   │       └── index.ts          # TypeScript 类型定义
│   ├── vite.config.ts
│   ├── tailwind.config.ts
│   └── package.json
├── AGENTS.md                     # 本文件：完整实施计划（唯一事实源）
└── README.md                     # 项目说明（阶段 6 完成时写入）
`

---

## 多 Agent 协作流程

项目通过 .agents/*.toml 定义了四个角色，按以下流程协作完成每个阶段：

### 角色职责

| 角色 | 推理深度 | 负责范围 | 输出物 | 能否改代码 |
|---|---|---|---|---|
| **Planner** | high | 全项目 | 阶段规划文档 + 阶段完成总结 | 否（只出文档） |
| **Backend** | high | ackend/ | Python 代码实现 | 是 |
| **Frontend** | high | rontend/ | TypeScript/React 代码实现 | 是 |
| **Reviewer** | low | ackend/ + rontend/ | P0-P3 分级审查报告 | 否（只出报告） |

### 单阶段标准流程

`
用户需求 / 触发下一阶段
        │
        ▼
┌──────────────┐
│   Planner    │  阅读 AGENTS.md + 当前代码状态
│  (规划阶段)   │  输出：阶段规划文档 → 写入 AGENTS.md 的阶段计划
└──────┬───────┘
       │ 分发任务清单
       ▼
┌──────────────┐    ┌──────────────┐
│   Backend    │    │   Frontend   │  可并行执行
│  (实现后端)   │    │  (实现前端)   │
└──────┬───────┘    └──────┬───────┘
       │                   │
       └────────┬──────────┘
                ▼
       ┌──────────────┐
       │   Reviewer   │  审查全部变更
       │  (审查阶段)   │  输出：P0/P1/P2/P3 审查报告
       └──────┬───────┘
              │
       ┌──────▼───────┐
       │ 有 P0/P1？    │
       └──────┬───────┘
        是    │    否
       ┌──────▼───────┐     ┌──────────────┐
       │ Backend /    │     │   Planner    │
       │ Frontend 修复 │────▶│  (阶段总结)   │
       └──────────────┘     └──────┬───────┘
                                   │ 输出：阶段完成总结
                                   │ 写入：docs/phases/phase-N.md
                                   │ 更新：AGENTS.md 阶段变更记录
                                   ▼
                              阶段完成 ✓
`

### 如何触发

- 用户触发阶段后，**主 agent 充当 Planner** 产出规划文档 → 写入 `docs/plans/phase-N.md`
- 主 agent 从 master 创建阶段分支 `phase/{N}-{desc}`
- 主 agent 通过 `create_thread` 以 **`local` 环境**（非 worktree）下发 Backend / Frontend 子 agent
- **子 agent 只修改代码文件，禁止执行任何 git 操作**；子 agent 完成后主 agent 执行 `git add` + `git commit`
- 所有子 agent 完成后，主 agent 下发 Reviewer 子 agent 审查
- 修复循环：主 agent 交还 Backend/Frontend 子 agent 修复 P0/P1 → 主 agent commit 修复
- 全部通过后，主 agent merge 到 master → 写入阶段总结 → 更新 AGENTS.md

### 主 Agent 与子 Agent 职责划分

| 职责 | 主 Agent | 子 Agent（Backend / Frontend） |
|---|---|---|
| 产出规划文档 | ✅ | — |
| git 分支创建 / commit / merge | ✅ | ❌ 禁止 |
| 写入阶段报告 / 更新 AGENTS.md | ✅ | — |
| 修改业务代码文件 | ❌ 禁止 | ✅ |
| 安装依赖 / 执行构建验证 | ✅ | — |

**硬性约束**：
- 子 agent 通过 `create_thread` 下发，**只能使用 `local` 环境**（共享主 agent 的工作目录），禁止使用 `worktree`
- 子 agent 的 prompt 必须明确写死：**只修改指定目录下的代码文件，不执行任何 git 命令**
- 主 agent 在子 agent 运行期间不修改工作树文件，仅在子 agent 完成前后执行 git 操作


### 并行与串行规则

- Backend 和 Frontend 可并行执行当且仅当它们的任务无接口依赖（即 API 契约已在规划中确定）
- 如有接口依赖，先执行 Backend（提供 API），再执行 Frontend（对接 API）
- Reviewer 必须在 Backend 和 Frontend 都完成后才能启动
- 修复循环：主 agent 交还 Backend/Frontend 子 agent 各自修复自己被 Reviewer 标记的 P0/P1 问题，主 agent 负责 commit
- **所有 git 操作（分支创建、commit、merge）由主 agent 独占执行，子 agent 不得执行任何 git 命令**

### 变更追踪规则

1. **AGENTS.md 是本项目的唯一事实源**——任何阶段计划的变更必须体现在本文件中
2. **每次阶段完成后 Planner 必须**：
   - 在 docs/phases/phase-N.md 写入阶段完成总结（含实际实现的文件清单、偏离规划的地方、遗留问题）
   - 在 AGENTS.md 末尾的「阶段变更记录」表中追加一行
3. **实现过程中发现规划不合理**，Backend/Frontend 应立即反馈 Planner，Planner 更新 AGENTS.md 后再继续

### Git 分支与提交规范

项目采用**分支化阶段开发**，每个阶段在独立分支上进行，阶段全部完成并测试通过后才合并入主分支。

#### 分支命名

```
phase/{N}-{short-description}
```

示例：`phase/1-backend-skeleton`、`phase/2-tag-extraction`、`phase/5-frontend-ui`

- `{N}` 为阶段编号（1-6）
- `{short-description}` 为英文简短描述，连字符分隔

#### 阶段内提交粒度

每个阶段内的实现任务拆分为子任务，**每完成一个子任务立即 commit**。
子任务划分标准：**按功能模块划分**，一个子任务 = 一个完整的功能模块（包含 service + 对应的 router + 对应的 Pydantic model 变更），是一个独立可验证的功能增量。

示例——阶段 1 的 commit 序列：
```
phase/1-backend-skeleton
  ├── commit 1: "feat: add pyproject.toml and config with Pydantic Settings"
  ├── commit 2: "feat: add PDF parser service, models, and upload API"
  └── commit 3: "feat: add FastAPI app entry point with CORS and route registration"
```

#### 分支生命周期

1. **创建**：Planner 输出规划后，由**主 agent** 从 `master` 执行 `git checkout -b phase/{N}-{desc}`
2. **开发**：agent 在分支上逐个完成子任务，每个子任务完成后立即 commit。commit message 格式：`{type}: {description}`，type 为 `feat` / `fix` / `refactor` / `test` / `docs`，描述使用英文
3. **审查**：所有子任务完成后，Reviewer 审查 `git diff main...phase/N` 的全部变更。如有 P0/P1 问题，agent 在**同分支**上追加 fix commit
4. **合并前测试**：所有 P0/P1 修复完毕后，在分支上运行一次**全量测试**（pytest + 前端 build 验证）。全部通过后方可合并
5. **合并**：`git rebase main`（将阶段分支变基到最新 main）→ `git checkout main` → `git merge --no-ff phase/{N}-{desc}`。rebase 解决冲突在分支上，merge 保留 `--no-ff` 历史分叉
6. **推送与清理**：`git push origin main`，然后立即删除本地分支（`git branch -d`）和远程分支（`git push origin --delete`）

#### 跨阶段 Bug 修复（Hotfix）

当阶段 N 开发中发现已合并的阶段 M（M < N）的代码存在缺陷：

1. 暂停阶段 N，从 `main` 创建 `hotfix/{short-description}` 分支
2. 在 hotfix 分支上修复 + 测试通过
3. `git rebase main` → `git merge --no-ff hotfix/{desc}` 到 main → 推送 → 删除 hotfix 分支
4. 回到阶段 N 分支，`git rebase main` 吸纳修复，继续开发

#### 硬性约束

- **禁止**直接在 `main` 分支上开发
- **禁止**跨阶段的 commit 混在同一个分支
- **禁止**未通过全部测试的分支合并入 `main`
- **必须**每个子任务完成后立即 commit（不得攒多个子任务一次 commit）
- **必须**commit message 遵循 `{type}: {description}` 格式，描述使用英文
- **必须**合并前 `git rebase main`，合并时使用 `--no-ff`
- **必须**合并后立即删除本地和远程 feature/hotfix 分支
- 单阶段内的 review 修复必须在同一分支上追加 commit，不得另开分支
---

## 阶段实施计划

### 阶段 1 — 后端骨架 + PDF 解析

**状态**：待开始

**交付物**：可启动的 FastAPI 应用，能接收 PDF 并返回解析后的文本内容。

具体工作：
- pyproject.toml 依赖声明，pip install -e . 可安装
- config.py：Pydantic Settings 从 .env 读取所有配置
- main.py：FastAPI 应用创建 + CORS 中间件 + 路由注册桩
- services/parser.py：PyMuPDF 提取文本块 → 排序 → 拼接 → 清理 artifacts（页眉页脚、参考文献之后）→ chunk_text() 分块函数 → 启发式提取标题/作者/abstract → arXiv ID 正则匹配 → 文件 hash 生成 → compute_dedup_key() 去重键
- 
outers/papers.py：POST /api/papers/upload 接收 multipart PDF，调用 parser，返回 ParsedPaper 数据
- 文件保存到 UPLOAD_DIR

**可验证**：uvicorn app.main:app 启动，curl -F file=@paper.pdf localhost:8000/api/papers/upload 返回标题、作者、全文文本。

---

### 阶段 2 — 标签提取

**状态**：待开始

**交付物**：对任意论文文本，LLM 自动提取结构化 TagSet。

具体工作：
- prompts/tag_extraction.py：system + user prompt 模板，要求输出 JSON（directions, proposed_methods, compared_methods, datasets, innovations, results, method_improvements）
- services/tag_extractor.py：extract_tags(parsed_paper) — 将全文分 chunk（每 chunk ~8000 字符，500 重叠），每 chunk 调 OpenAI structured output（response_format 约束 JSON schema），合并去重各 chunk 结果
- 合并策略：同名实体取并集，results 按 metric+dataset 去重
- models/paper.py 中 TagSet 模型已定义（阶段 1 完成）

**可验证**：单元测试 mock LLM 响应，验证合并去重逻辑。真实调用时返回完整标签。

---

### 阶段 3 — 知识图谱 + 向量存储

**状态**：待开始

**交付物**：论文标签写入 Neo4j 图谱，abstract 向量写入 ChromaDB，完整 pipeline 串联。

具体工作：
- services/graph_store.py：
  - init_schema() — 创建 Neo4j 约束（Paper.paper_id unique 等）和索引
  - create_paper(paper, tags) — 创建 Paper 节点 + merge Direction/Method/Dataset/Innovation/Result 节点 + 创建所有关系
  - get_paper_subgraph(paper_id) — 返回某个论文的邻域子图
  - search_by_direction(direction) — 按方向查论文
- services/vector_store.py：
  - init_collection() — 创建 ChromaDB collection
  - index_paper(paper) — 将 abstract 向量化（OpenAI embedding）存入
  - semantic_search(query, k) — 语义搜索返回 Top-K 论文 ID
- 完整 pipeline：POST /api/papers/upload 扩展为解析 → 标签提取 → 图谱写入 → 向量写入 → 返回处理完成的 PaperDetail
- 
outers/graph.py：GET /api/graph/subgraph/{paper_id} 返回子图 JSON

**可验证**：上传论文后在 Neo4j Browser 看到节点和关系；语义搜索返回相关论文。

---

### 阶段 4 — 实验建议 Agent

**状态**：待开始

**交付物**：用户提问后，两阶段检索 + LLM 生成结构化建议报告。

具体工作：
- services/advisor.py：
  - dvise(question) — 主入口
  - 阶段一：问题 embedding → ChromaDB semantic_search(question, k=10)
  - 阶段二：以 Top-K 论文 ID 为种子，Cypher 多跳查询（共用 Dataset/Method、SOTA 对比、方法演进链）
  - 合成：将两阶段结果序列化为结构化 context 文本，拼入 advisor prompt → LLM 生成报告
- prompts/advisor.py：system + user prompt，输出方向概览 / 关键论文 / SOTA 对比 / 建议研究方向
- 
outers/query.py：POST /api/query/advise 接收 {question}，返回结构化报告 JSON

**可验证**：发送实验方向问题，返回包含论文引用和具体建议的结构化报告。

---

### 阶段 5 — 前端界面

**状态**：待开始

**交付物**：React 前端完整交互，可走通全流程。

具体工作：
- package.json + ite.config.ts + 	ailwind.config.ts：项目初始化，proxy 到 localhost:8000
- 	ypes/index.ts：Paper, TagSet, AdviceReport 等 TypeScript 类型
- lib/api.ts：封装所有后端 API 调用
- App.tsx：React Router 路由，三栏布局（论文库 | 详情/报告 | 图谱）
- pages/Library.tsx：论文列表 + 方向标签过滤 + 搜索框 + 年份排序
- pages/Upload.tsx：拖拽区域 + 批量文件选择 + 上传进度 + 去重结果提示
- pages/PaperDetail.tsx：论文元信息 + 标签徽章 + 结果表格
- pages/Advisor.tsx：问题输入框 + AdviceReport 渲染
- components/GraphView.tsx：ReactFlow 子图，颜色编码节点类型
- components/PaperCard.tsx / TagBadge.tsx / AdviceReport.tsx

**可验证**：前端可走通完整流程：上传论文 → 查看标签 → 在 Adviser 提问 → 查看报告 → 点击论文看到子图。

---

### 阶段 6 — 测试 + 打磨

**状态**：待开始

**交付物**：测试覆盖核心路径，错误处理完善。

具体工作：
- 	ests/test_parser.py：标准 arXiv PDF 解析正确性，chunking 边界，去重键生成
- 	ests/test_tag_extractor.py：mock OpenAI 响应，验证多 chunk 合并去重逻辑
- 	ests/test_graph_store.py：Cypher 生成正确性，节点 merge 幂等性
- 	ests/test_api.py：FastAPI TestClient 覆盖上传、查询、去重、图谱 API
- Playwright e2e：上传 → 查看标签 → 查询建议 → 浏览图谱完整流程
- 错误处理：Neo4j 连接失败降级、OpenAI API 重试（tenacity）、PDF 损坏提示
- README.md

---

## 关键设计细节

**去重策略**：优先 arxiv_id（正则 \d{4}\.\d{4,5}(v\d+)?），无则 md5(title|first_author|year)。

**Chunk 合并去重**：同名实体取并集；results 按 (metric, dataset) 组合键去重。

**两阶段检索**：阶段一语义搜索召回 Top-10；阶段二对每个召回论文展开 1-2 跳邻域。

**ReactFlow 子图**：中心 Paper 节点较大，周边放射状 Direction/Method/Dataset 节点，颜色编码类型，边带关系名。

## 假设

- Neo4j 社区版已本地安装运行在 olt://localhost:7687
- OpenAI API key 已配置在 .env
- 用户论文以英文 AI/ML 论文为主
- 单用户场景，无鉴权
- 论文量级 < 10000 篇
- Python 3.11+ / Node.js 18+ 环境可用

---

## 阶段变更记录

> 每次阶段完成后由 Planner 追加一行。详细总结见 docs/phases/phase-N.md。

| 阶段 | 完成日期 | 状态 | 总结摘要 | 详细文档 |
|---|---|---|---|---|
| 阶段 1 — 后端骨架 + PDF 解析 | 2026-09-06 | 已完成 | FastAPI 骨架搭建完成：9 个源文件，含 Pydantic Settings 配置、PDF 解析服务（PyMuPDF）、论文上传 API、去重检查。 | [docs/phases/phase-1.md](docs/phases/phase-1.md) |
| 阶段 2 — 标签提取 | — | 待开始 | — | — |
| 阶段 3 — 知识图谱 + 向量存储 | — | 待开始 | — | — |
| 阶段 4 — 实验建议 Agent | — | 待开始 | — | — |
| 阶段 5 — 前端界面 | — | 待开始 | — | — |
| 阶段 6 — 测试 + 打磨 | — | 待开始 | — | — |

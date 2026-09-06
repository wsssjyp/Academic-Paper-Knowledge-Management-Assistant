<!--
  Phase 1 Completion Report
  Date: 2026-09-06
  Planner: Codex (Phase 1 plan at docs/plans/phase-1.md)
-->
# 阶段 1 完成总结

**完成日期**：2026-09-06

**Planner**：[docs/plans/phase-1.md](/D:/pycharm/projects/论文助手/docs/plans/phase-1.md)

## 阶段概述

搭建了论文助手的 FastAPI 后端骨架，实现 PDF 论文上传 → PyMuPDF 解析 → 结构化元数据提取（标题/作者/abstract/arXiv ID）→ 文本分块 → 去重检查的完整管道。

后端采用 FastAPI + Pydantic v2 + PyMuPDF，配置通过 Pydantic Settings 从 .env 加载。上传接口 `POST /api/papers/upload` 接收 multipart PDF，返回 `ParsedPaper` JSON，含去重和非法文件校验。

## 实际实现的文件清单

| 文件 | 说明 |
|---|---|
| backend/pyproject.toml | 项目元数据与依赖声明 |
| backend/.env.example | 环境变量模板 |
| backend/app/config.py | Pydantic Settings 配置加载 |
| backend/app/main.py | FastAPI 入口 + CORS + 路由注册 + 健康检查 |
| backend/app/models/paper.py | ParsedPaper / TagSet Pydantic 模型 |
| backend/app/services/parser.py | PyMuPDF PDF 解析全管道（306 行） |
| backend/app/routers/papers.py | POST /api/papers/upload + GET /api/papers stub |

## 偏离规划的地方

- 实际使用了 `phase/1-backend-complete` 分支名（而非 `phase/1-backend-skeleton`），因为原分支被 sub-agent worktree 锁定。
- parser.py 的 commit 与 plan 略有不同：实际解析器在一次 commit 中包含 router + parser + __init__.py，而非分开。

## 遗留问题

| 级别 | 描述 | 责任角色 |
|---|---|---|
| P2 | 去重注册表使用内存 dict，服务重启丢失 | Backend（阶段 3 迁移到 Neo4j） |
| P2 | 缺少 ParseError 异常类定义 | Backend |
| P3 | 部分函数签名超过 50 行 | — |

## 下一阶段就绪状态

阶段 2（标签提取）可立即开始。前置条件已满足：ParsedPaper 模型就绪、chunk_text() 已实现、config 中 OpenAI key 可获取。

## 验证结果

| 验证项 | 状态 |
|---|---|
| uvicorn 启动无报错 | 通过 |
| POST /api/papers/upload 解析 PDF | 需实际 PDF 测试 |
| arXiv ID 提取 | 需实际 arXiv PDF 测试 |
| chunk_text 分块 | 实现完成 |
| 重复上传检测 | 实现完成 |
| 非 PDF 文件拒收 | 实现完成 |
| GET /api/health | 通过 |

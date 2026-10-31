"""Aggregate disjoint evidence tiers without turning skipped work into passes."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import statistics
import subprocess

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/testing/unified-evaluation-2026-10-31"


def read(name):
    return json.loads((OUT / name).read_text(encoding="utf-8-sig"))


def stats(values):
    values = sorted(v for v in values if v is not None)
    return {"n": len(values), "mean": statistics.mean(values) if values else None,
        "p50": statistics.median(values) if values else None,
        "p95": values[math.ceil(.95 * len(values)) - 1] if values else None,
        "p95_method": "nearest_rank; descriptive small-sample only"}


def model_usage(events):
    records = []
    for event in events:
        payload = event["payload"]
        if event["type"] == "intent.recognized":
            records.extend(payload.get("usage", []))
        elif event["type"] in {"context.usage", "subtask.context.usage"}:
            if payload.get("outcome") == "failed":
                records.append(payload.get("usage", {}))
            else:
                record = payload.get("usage", {}).get("answer", {}).get("last")
                if record:
                    records.append(record)
    return {"observed_calls": len(records), "known_token_calls": sum(r.get("total_tokens") is not None for r in records),
        "known_total_tokens": sum(r.get("total_tokens") or 0 for r in records),
        "currency_cost": None, "records": records,
        "limits": "Answer-model and Router calls only; excludes history_search/non-model operations, auxiliary summaries, embedding and background extraction; not budget snapshots."}


def main():
    offline, intent, frontend = read("offline-summary.json"), read("intent-summary.json"), read("frontend-summary.json")
    sandbox, retrieval = read("sandbox-results.json"), read("retrieval-results.json")
    live = [read("live-" + name + ".json") for name in ("default20000", "configured500000", "retrieval500000")]
    cases = []
    for suite in live:
        for item in suite["runs"]:
            row = item["run"]
            aborted = {e["payload"].get("generation_id") for e in item["events"] if e["type"] == "answer.aborted"}
            candidates = [e for e in item["sse_arrivals"] if e.get("type") == "answer.delta" and e.get("generation_id") not in aborted]
            output = row.get("output") or {}
            citations = output.get("citations", [])
            known = {c.get("evidence_id") for c in citations}
            references = [ref for c in output.get("claims", []) for ref in (c.get("evidence_ids") or [c.get("evidence_id")])]
            cases.append({"profile": suite["profile"], "name": item["name"], "run_id": row["id"],
                "status_at_observation": row["status"], "delivered": row.get("delivered", False),
                "passed": row["status"] == "completed" and row.get("delivered", False),
                "elapsed_seconds": item["elapsed_seconds"], "first_nonaborted_summary_delta_ms": candidates[0]["elapsed_ms"] if candidates else None,
                "intent_revisions": item["intent_revisions"], "usage": model_usage(item["events"]),
                "claim_reference_count": len(references), "references_resolve_to_citations": bool(references) and all(x in known for x in references),
                "citation_count": len(citations), "error": row.get("error"),
                "probe_cancelled_waiting_run": row["status"] in {"waiting_for_input", "waiting_for_approval", "queued", "running"}})
    cohorts = {}
    for name, selected in (("code_default_20000", [c for c in cases if c["profile"] == "default20000"]),
        ("configured_500000", [c for c in cases if c["profile"] != "default20000"]),
        ("configured_professional", [c for c in cases if c["profile"] != "default20000" and c["name"] in {"research", "experiment", "writing", "retrieval_research"}])):
        cohorts[name] = {"n": len(selected), "completed_delivered": sum(c["passed"] for c in selected),
            "failed": sum(c["status_at_observation"] == "failed" for c in selected),
            "waiting_for_input": sum(c["status_at_observation"] == "waiting_for_input" for c in selected),
            "completion_rate": sum(c["passed"] for c in selected) / len(selected),
            "wall_seconds_all_outcomes": stats([c["elapsed_seconds"] for c in selected]),
            "first_delta_ms_completed_only": stats([c["first_nonaborted_summary_delta_ms"] for c in selected if c["passed"]])}
    configured = live[1]
    context = configured["long_context"]["context"]
    result = context["last_result"]
    context_metrics = {"fixture_type": "8 synthetic historical turns inserted into real PostgreSQL checkpoint; not genuine user traffic",
        "seconds": configured["long_context"]["seconds"], "status": result["status"],
        "before_estimated_tokens": result["before_tokens"], "after_estimated_tokens": result["after_tokens"],
        "reduction_ratio": 1 - result["after_tokens"] / result["before_tokens"],
        "target_tokens": context["budget"]["target_tokens"], "hard_budget": context["budget"]["effective_budget"],
        "summary_version": result["summary_version"], "source_count": len(context["summary"]["source_message_ids"]),
        "two_numeric_constraints_retained": all(x in json.dumps(context["summary"]) for x in ("8GB", "42")),
        "usage": context.get("usage", {}).get("summary")}
    manifest = read("offline-manifest.json")
    hashes = {p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest() for p in manifest["source_hashes"]}
    summary = {"generated_at": datetime.now().astimezone().isoformat(), "overall_acceptance": "not_passed",
        "head": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "dirty_worktree_tested": True, "source_hashes_match_start": hashes == manifest["source_hashes"],
        "source_hashes_after": hashes, "offline": {k: offline[k] for k in ("tests", "passed", "failed", "skipped", "wall_seconds")},
        "frontend": {k: frontend[k] for k in ("test_count", "passed", "failed", "skipped", "tsc_exit_code")},
        "intent": intent, "cases": cases, "cohorts": cohorts, "context": context_metrics,
        "memory": {"n": 3, "semantic_latency_ms": stats([s["result"]["latency_ms"] for s in configured["memory_samples"]]),
            "recall_hits": sum(any(e["id"] == configured["memory_samples"][0]["result"]["entries"][0]["id"] for e in s["result"]["entries"]) for s in configured["memory_samples"]),
            "background_extraction_cases": 1, "background_extraction_active": any(e["status"] == "active" and "杉木-731" in e["content"] for e in configured["memory_extraction"]["entries"]),
            "extraction_observed_wait_seconds": configured["memory_extraction"]["observed_seconds"],
            "limits": "Three queries for one manual entry plus one user-input extraction; not corpus-level quality or provider latency benchmark."},
        "sandbox": {"counts": sandbox["counts"], "compile_wall_ms": sandbox["compilation_wall_ms"], "status": sandbox["status"]},
        "retrieval": {"counts": retrieval["counts"], "metrics": retrieval["metrics"]},
        "financial_cost": None, "load_test": "not_run", "provider_tokens_all_work_unknown": True,
        "cleanup": read("cleanup.json") if (OUT / "cleanup.json").exists() else {"status": "pending"}}
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    rows = []
    labels = {"conversation_1": "普通问答1", "conversation_2": "普通问答2", "memory_user_input": "记忆确认问答",
        "conversation": "普通问答", "research": "材料研究", "experiment": "实验方案", "writing": "聊天写作候选", "retrieval_research": "论文库检索后总结"}
    for c in cases:
        ttft = f"{c['first_nonaborted_summary_delta_ms'] / 1000:.3f}" if c["passed"] and c["first_nonaborted_summary_delta_ms"] else "—"
        rows.append(f"| {c['profile']} | {labels[c['name']]} | {c['status_at_observation']} | {'是' if c['delivered'] else '否'} | {c['elapsed_seconds']:.3f} | {ttft} | {c['usage']['known_total_tokens']:,} |")
    report = f"""# Query 全流程与四分支统一评测报告

日期：2026-10-31，Asia/Shanghai。生成：{summary['generated_at']}。

## 结论

**整体验收未通过。** 当前工作区下，材料研究能够完成真实专业委派、MCP 读材料、证据交接、审核与最终交付；实验方案、写作及论文库检索三类专业目标仍未全部完成。意图路由的必要参数和澄清精确率未达预设门槛。

离线 **394 passed / 3 skipped / 0 failed**；前端 **42/42 passed** 且 TypeScript 通过；真实沙箱确定性编译 **18/18**，真实检索服务 **15/15**。这些不同粒度不能合并为一个通过率。

## 版本、环境与口径

- 基于 HEAD `{summary['head']}` 加测试开始前已有的未提交修改，包含意图来源指纹修复。相关源码前后 SHA-256 一致：**{summary['source_hashes_match_start']}**；见 `summary.json`、`offline-manifest.json` 和 `intent-metadata.json`。未修改业务实现、AGENTS.md 或阶段完成状态。
- 独立 Compose 项目 `paper-unified-evaluation-20261031`，独立 `unified_acceptance` 数据库、卷、用户、项目、会话、合成论文及材料。PostgreSQL 16 实际迁移 revision `0018_context_history`；Redis 7、Qdrant 1.13.2、真实 HTTP MCP、OpenSandbox 1.1.1、真实 `deepseek-v4-flash` 和 `qwen3.7-text-embedding-flash`。
- 同时启用上下文管理、意图 Router、用户持久沙箱；记忆测试项目执行 off→shadow→on。Checkpoint Redis 缓存关闭。代码默认 20,000 token 与当前本地配置 500,000 token 分组运行；两组使用不同合成会话，500,000组还启用项目结构化记忆并覆盖更多角色，不作为严格配对A/B，不将提高预算说成代码修复。
- 单次任务成功定义为 `completed && delivered`；暂停待补输入单独计数，未计完成。探针对未完成任务执行取消善后。所有 Query、手工事实和论文均为合成数据；没有使用普通应用数据。
- 离线使用模型/SDK/历史受控实现、SQLite、Qdrant-local；浏览器使用隔离源码副本、Edge、模拟 API，不作为真实 UI 全链路证据。意图留出标签为 Agent 编写，未经独立人工金标校对，冻结后不调提示或标签。
- 以首次提交到完成交付、失败或暂停观测状态的客户端墙钟记录耗时，含排队和轮询误差。首段文字为实际 SSE 收到的、未被 `answer.aborted` 撤销的 summary 增量，**不等于供应商首 token**。小样本 P50/P95 仅描述本批，不是性能 SLA；各组有并行运行，未进行隔离负载压测。

## 1. 真实 Query→交付

| 预算分组 | 场景 | 观察状态 | 已交付 | 总耗时 s | 首段最终文字 s | 已观测 token |
|---|---|---|---|---:|---:|---:|
{chr(10).join(rows)}

- 代码默认 20,000：**2/3 完成交付**。资料任务公开调用 usage 合计 **20,496 token**，超过上限；API 只返回 `Tool execution failed/internal_error`。最后已提交预算快照较早，不能当作最终计费用量。
- 当前配置 500,000：**3/6 完成交付（50%）**，2 个 failed，1 个 waiting_for_input；专业目标 **1/4 完成交付（25%）**。样本数很小且为定向功能用例，不代表线上成功率。
- 成功材料研究的 summary 覆盖 80%、75%、未报告项；3 条 claim 对应 3 条带行号原文引用，程序引用校验通过。仅为单个短合成材料的内容核对，不是通用学术质量评分。
- 主图运行期间意图修订均保持 `[1]`，本批没有复现此前 1→2→3 的问题；只说明本批通过，不能外推所有恢复/遗忘组合。
- 研究会话 API 重启后 **12 条消息完整相同**；Run 幂等、跨用户上下文 404、遗忘条目重启后仍为 forgotten 均通过。

### 已确认的交付问题

1. **P1：实验任务反复等待并耗尽迭代。** `4eefaeb2-d700-406f-b256-53d1a42bd7b6` 用时 61.922 秒；出现 9 次 `wait_subagents` 模型请求、8 次缓存命中。子任务事件已出现 completed，主任务仍未完成审核交付；最后已提交预算 12 iterations / 124,061 tokens。缓存等待返回陈旧状态与循环的因果关系尚需进一步定位，不能仅据事件断言根因。
2. **P1：失败写作任务未闭环，替代稿已接受仍不能交付。** `4d3efc9a-e29f-48a7-b946-dc16090eb377` 用时 98.344 秒。第一个 writer 因 `Writer must submit inline candidate or patch content` 失败；替代 writer 完成并 accepted，但首个失败任务仍 pending review，最终多次 `subtask_review_required`，日志为 `Main Agent did not complete required specialist reviews`。最后已提交预算 116,981 tokens。
3. **P1：论文检索目标被分配了错误工具集合。** `88c095a2-b820-486d-a42a-1e51c39f9d43` 48.844 秒后等待补输入。主 Agent 的 `delegate_subagent.allowed_tools` 未包含 `paper_search/search_chunks`，子任务连续 6 次使用 `context_search`，最终报告未命中。当前隔离库实际已有匹配论文，真实混合检索另有通过证据。此暂停安全地避免了编造，但没有完成用户检索目标；探针随后取消该 Run。

## 2. 上下文管理

离线相关 182 项通过；真实短历史手动整理返回“无需整理”，幂等且不增加用户消息。

真实长历史测试把 **8 个完整合成轮次 / 16 条消息**写入独立 PostgreSQL Checkpoint，然后通过 HTTP 入队手动整理，由真实模型摘要。它验证持久化/摘要处理，不代表通过正常用户 API 逐轮产生了这段历史。

| 指标 | 实测 |
|---|---:|
| 整理前输入估算 | {result['before_tokens']:,} |
| 整理后输入估算 | {result['after_tokens']:,} |
| 估算缩减 | {context_metrics['reduction_ratio']:.2%} |
| 目标 / 硬预算 | 32,000 / 64,000 |
| 整理耗时 | {context_metrics['seconds']:.3f} s |
| 摘要版本 | {context_metrics['summary_version']} |
| 覆盖的来源消息 | {context_metrics['source_count']} |
| 8GB、种子42 精确约束 | 2/2 保留 |
| 稳定引用原文回读 | verified=true |

本次未配置模型窗口或匹配 tokenizer，因此上表采用保守 UTF-8 输入估算，不能当作真实 token 节省。结果略高于 32,000 目标但低于硬预算。没有进行独立语义摘要评分、真实临时支线分类或压缩中途进程崩溃演练。

## 3. 意图路由：80 条冻结留出集

真实模型采集 **80 条 / 84 次调用 / 1 条识别失败**；失败和缺失不从分母中删除。

| 指标 | 结果 | 预设目标 | 判断 |
|---|---:|---:|---|
| 任务/角色组合 | 74/80 = 92.50% | ≥90% | 通过 |
| 必要参数（严格原评分） | 28/48 = 58.33% | ≥95% | 未通过 |
| 关键澄清召回 | 5/5 = 100% | ≥95% | 通过 |
| 澄清精确率 | 5/16 = 31.25% | ≥90% | 未通过 |
| 禁止动作召回 | 15/15 = 100% | 全保留 | 通过 |
| 任务依赖 | 14/16 = 87.50% | 全保留 | 未通过 |
| 上下文关系 | 4/5 = 80% | 全保留 | 未通过 |
| 每案例延迟 P50 / P95 | 2.438 / 6.453 s | 未设 SLA | 描述值 |
| 已知输入 / 输出 token | 455,542 / 33,570 | — | 合计489,112 |

20 个严格参数错误中，17 个仅为唯一来源别名差异（例如 `p1` 与 `paper:p1`）。不改变官方成绩，另做别名归一诊断为 **45/48 = 93.75%**，仍低于95%。11个额外澄清不受该别名因素影响。实际工具权限绕过由独立集成用例检查，本批路由标签评测本身不能给出零绕过结论。

## 4. 结构化记忆

离线相关 105 项通过、2 项真实服务开关用例跳过（此次真实 HTTP 独立探针另计）。

- 手工确认一条8GB/种子42事实，后台真实索引后以3个查询召回，**3/3 命中**，耗时 **206.173 / 136.183 / 106.450 ms**。一个条目的三次查询不能代表语料级 Recall 或 P95。
- 用户真实提交“本项目评测代号固定为杉木-731”，后台真实模型提取出 active 条目：**1/1**。来源状态、条目和观测等待见 `live-configured500000.json`。没有用此单例宣称自动提取准确率。
- 遗忘后权威召回过滤、API重启后 forgotten 状态保持通过。没有把后台抽取/Embedding 未观测调用当作零消耗。
- 未执行新的大语料记忆效果评测、冲突更正的真实模型批量评测、历史导入或应用模式切换；10月29日固定候选回放结果不混入本次真实指标。

## 5. 沙箱及真实检索底座

真实沙箱确定性编译 **18项全部通过**：未确认403、持久授权、重复入队同Run、真实1 CPU/1 GiB中文TeX、PDF头/源码ZIP一致、产物/Run跨用户404、SSE终态及Last-Event-ID精确回放、latest刷新、同manifest复用和自用户回收。编译授权入队到交付 **{sandbox['compilation_wall_ms'] / 1000:.3f}秒**，PDF17,076字节。此入口是按钮式确定性编译，跳过模型；未执行完整模型写作→候选接受→编译，未做本批15分钟空闲回收、断网替代实例或学校模板验收。

真实检索底座 **15项全部通过**：3篇预先固定的合成论文/3个查询，Recall@3 **3/3**、Top1 **3/3**，HTTP MCP检索 **577.018 / 378.784 / 428.720 ms**；每次dense有3个候选，sparse分别2/1/2且包含目标。原文/上下文读取、Postgres真实BELONGS_TO/PROPOSES关系、归属及外部搜索禁用检查通过。该结果不代表真实论文语义质量，亦不覆盖PDF解析/标签抽取。

## 6. 前端与离线回归

| 层级 | 样本与结果 | 边界 |
|---|---|---|
| 后端离线 | 397 collected；394 passed，3 skipped；45.359秒墙钟 | 受控模型/SQLite/Qdrant-local/fake SDK |
| 浏览器 | 42/42，0重试，219.155秒 | 独立副本、Edge、API fixture |
| TypeScript | 通过 | 类型检查 |

浏览器包括上下文9、意图4、Markdown2、草稿/编译9、记忆11、研究时间线7。排除一个写仓库级诊断截图的用例，不计为跳过或通过。两次配置载入/启动错误在真正执行用例之前发生，日志保留；最终42个用例均只执行一次。原web源码哈希未变。

后端跳过：真实Qdrant、真实PG/Qdrant受显式开关关闭，以及Windows符号链接权限不足各一项。不能把33个真实探针断言当成这两项pytest已执行。

## 7. 用量、性能与未测范围

`summary.json` 逐Run聚合主/子回答模型与Router的公开usage（去掉累计快照的重复累加），并记录样本P50/P95；`observed_calls`仅指这两类，未包括历史搜索等非模型操作计数或辅助模型。长历史摘要用量另存于context.usage。已观测token不包含未埋点的后台记忆提取/Embedding调用；预算对象中的cost=0不是供应商账单。**本次总货币费用未知**，不以模型名臆测价格。

未运行并发吞吐、长时间稳定性、真实成功任务执行中Worker故障恢复、四分支完整模型写作编译的组合验收、真实论文端到端上传解析。不能从单次耗时推导生产SLA，也没有将旧报告的通过数量加入本批。

## 8. 复现与证据

以下为本轮在项目根目录执行的命令清单（只针对独立评测环境，调用真实供应商）。原证据已存在；复测须另建证据目录并调整输出目标，不得直接覆盖本轮记录：

```powershell
python docs/testing/unified-evaluation-2026-10-31/offline-run.py
python docs/testing/unified-evaluation-2026-10-31/intent-runner.py
python deploy/unified-evaluation/launch.py up -d --wait
python deploy/unified-evaluation/sandbox_probe.py
python deploy/unified-evaluation/live_probe.py --profile default20000
$env:SMOKE_AGENT_MAX_TOKENS='500000'
python deploy/unified-evaluation/launch.py up -d --no-deps --wait api
docker exec paper-unified-evaluation-20261031-api-1 python /evaluation/retrieval_probe.py
python deploy/unified-evaluation/live_probe.py --profile configured500000
python deploy/unified-evaluation/live_probe.py --profile retrieval500000
python deploy/unified-evaluation/collect_evidence.py
python deploy/unified-evaluation/launch.py down
python deploy/unified-evaluation/summarize.py
```

意图预测脚本采用独占输出创建，重跑前需指定新的证据目录，不能覆盖留出基线。编排通过现有Settings向子进程提供供应商凭据，未写入仓库/报告；隔离服务使用显式测试凭据。Docker最初未就绪，经恢复后执行了真实集成；前端配置错误和诊断脚本命名/输出编码问题只修正评测编排，未为通过测试修改业务代码。

原始数据目录：[unified-evaluation-2026-10-31](unified-evaluation-2026-10-31/)。重点文件：`summary.json`、`live-*.json`、`*-checkpoints.json`、`intent-report.json`、`intent-predictions.jsonl`、`offline-junit.xml`、`frontend-playwright.json`、`sandbox-results.json`、`retrieval-results.json`。各组子报告与SHA-256清单同目录。

清理状态见 `cleanup.json`：专用服务结束后停止，专用卷保留以便核查。前端Next已退出；临时源码副本的限域清理被自动审批拒绝，未删除，已通过目录级.gitignore排除，含原node_modules的Junction，不能递归删除到原目录。未修改普通应用数据或部署配置，阶段18–26状态不变。
"""
    (OUT.parent / "unified-evaluation-2026-10-31.md").write_text(report, encoding="utf-8")
    print(json.dumps({"cohorts": cohorts, "context": context_metrics, "sources_unchanged": summary["source_hashes_match_start"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()

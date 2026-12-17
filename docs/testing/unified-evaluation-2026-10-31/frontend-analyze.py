"""Summarize the final fixture browser batch separately from setup failures."""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import shutil

OUT = Path(__file__).resolve().parent
ROOT = OUT.parents[2]
WEB = ROOT / "web"
APP = OUT / "frontend-app"
metadata_path = OUT / "frontend-metadata.json"
metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
raw = json.loads((OUT / "frontend-playwright.json").read_text(encoding="utf-8"))
cases = []

def visit(suites, titles=()):
    for suite in suites:
        lineage = (*titles, suite.get("title", ""))
        for spec in suite.get("specs", []):
            for test in spec.get("tests", []):
                results = test.get("results", [])
                cases.append({"file": spec.get("file", suite.get("file")), "line": spec.get("line"),
                    "title": spec.get("title"), "project": test.get("projectName"),
                    "status": test.get("status"), "expected_status": test.get("expectedStatus"),
                    "attempts": len(results), "duration_ms": sum(item.get("duration", 0) for item in results),
                    "errors": [e.get("message", str(e)) for result in results for e in result.get("errors", [])]})
        visit(suite.get("suites", []), lineage)

visit(raw.get("suites", []))
counts = Counter(item["status"] for item in cases)
per_file = {}
for case in cases:
    row = per_file.setdefault(case["file"], {"count": 0, "passed": 0, "failed": 0, "skipped": 0})
    row["count"] += 1
    row["passed"] += case["status"] == "expected"
    row["failed"] += case["status"] in {"unexpected", "flaky"}
    row["skipped"] += case["status"] == "skipped"
after = {}
ignored = {"node_modules", ".next", ".git", "test-results", "playwright-report"}
for directory, dirs, names in os.walk(WEB):
    dirs[:] = [name for name in dirs if name not in ignored and not name.startswith(".env")]
    for name in names:
        path = Path(directory) / name
        if name.startswith(".env") or name.endswith(".tsbuildinfo") or path.suffix not in {".ts", ".tsx", ".mjs", ".json", ".css"}:
            continue
        after["web/" + path.relative_to(WEB).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
metadata["source_sha256_after_final_batch"] = after
metadata["sources_unchanged_after_final_batch"] = metadata["source_sha256_before"] == after
metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
screenshots = OUT / "frontend-artifacts/screenshots"
if (APP / "test-results").exists():
    screenshots.mkdir(exist_ok=True)
    for path in (APP / "test-results").rglob("*.png"):
        destination = screenshots / path.relative_to(APP / "test-results")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)
summary = {"test_count": len(cases), "passed": counts["expected"], "failed": counts["unexpected"],
    "flaky": counts["flaky"], "skipped": counts["skipped"], "test_retries": 0, "per_file": per_file,
    "tsc_exit_code": metadata["tsc_exit_code"], "playwright_exit_code": metadata.get("final_batch", {}).get("playwright_exit_code"),
    "playwright_stats": raw.get("stats"), "harness_errors": [e.get("message", str(e)) for e in raw.get("errors", [])],
    "setup_failures_before_execution": 2, "setup_failure_records": ["frontend-playwright.log", "frontend-playwright-retry.log"],
    "sources_unchanged": metadata["sources_unchanged_after_final_batch"], "versions": metadata["versions"],
    "excluded_test": metadata["excluded_test"], "cases": cases,
    "limitations": ["Real Edge browser with intercepted API fixtures; not real model/MCP/PostgreSQL/sandbox UI acceptance.",
        "Independent copied source tree, port 28580, no existing server reuse, proxy points to unused local port 1.",
        "Two setup errors occurred before execution; one final browser batch, no retries of test assertions.",
        "Excluded one memory diagnostics preview-export test that writes to a repository-level screenshot directory.",
        "Screenshots are retained; automated width assertions do not claim complete visual audit."]}
(OUT / "frontend-summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
lines = ["# 前端独立回归", "", "日期：2026-10-31（Asia/Shanghai）。", "",
    f"TypeScript --noEmit --incremental false 退出码 {summary['tsc_exit_code']}。最终 Edge 批次：{len(cases)} 个唯一用例，{summary['passed']} 通过、{summary['failed']} 失败、{summary['flaky']} flaky、{summary['skipped']} 跳过；重试次数为 0。", "",
    "| 文件 | 唯一用例 | 通过 | 失败 | 跳过 |", "|---|---:|---:|---:|---:|"]
lines += [f"| {name} | {v['count']} | {v['passed']} | {v['failed']} | {v['skipped']} |" for name, v in per_file.items()]
lines += ["", f"Playwright 报告时长 {raw.get('stats', {}).get('duration')} ms；最终批次外层耗时 {metadata.get('final_batch', {}).get('wall_seconds')} 秒。原 web 源码前后哈希一致：{summary['sources_unchanged']}。", "",
    "隔离方式：复制当前 web 源码到本次独立目录，复用已安装依赖；独立 Next 端口 28580，reuseExistingServer=false，API 代理指向无服务的本地端口 1。用例中的 API 全部由夹具响应，不接触普通应用。", "",
    "保留了两次前置编排错误：grepInvert 类型错误，以及 Windows shell 对 Unicode 转义绝对路径的处理错误。两次均发生在用例执行前；定向修正独立配置后仅运行最终一个浏览器批次，不把编排错误算成功用例，也不重跑失败断言。", "",
    "排除 memory 的一个诊断截图导出用例，因其会写到仓库级 .taste-skill；其余指定文件按现有断言执行。截图和失败 trace 保存在 frontend-artifacts；这些结果仅证明模拟 API 下的交互，不代表真实模型/数据库/MCP/编译全链路或完整视觉验收。", "",
    "完整命令、版本和源码哈希：frontend-metadata.json；原始浏览器结果：frontend-playwright.json；逐用例结果：frontend-summary.json；TS/最终浏览器日志：frontend-tsc.log、frontend-playwright-final.log。", ""]
for case in cases:
    if case["status"] == "unexpected":
        lines += [f"失败：{case['file']} — {case['title']}", "", *[f"```text\n{error}\n```\n" for error in case["errors"]]]
(OUT / "frontend.md").write_text("\n".join(lines), encoding="utf-8")
print(json.dumps({key: summary[key] for key in ("test_count", "passed", "failed", "skipped", "sources_unchanged")}, ensure_ascii=False))

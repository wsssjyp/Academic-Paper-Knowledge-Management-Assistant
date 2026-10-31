"""Run the bounded offline evaluation and retain exact evidence."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

OUT = Path(__file__).resolve().parent
ROOT = OUT.parents[2]
BACKEND = ROOT / "backend"
MODULES = [
    "test_context_api.py", "test_context_engine.py", "test_context_history.py", "test_context_runtime.py",
    "test_intent_router.py", "test_intent_prediction.py", "test_intent_evaluation.py",
    "test_phase26_lifecycle.py", "test_phase26_index.py", "test_phase26_recall.py", "test_phase26_runtime.py",
    "test_phase24_sandbox.py", "test_phase24_files.py", "test_phase24_shared.py", "test_phase24_subtasks.py",
    "test_agent_runtime.py", "test_phase25_runtime.py",
]
ENV = {
    "CONTEXT_MANAGEMENT_ENABLED": "false", "INTENT_ROUTER_MODE": "off",
    "SANDBOX_ENABLED": "false", "SANDBOX_USER_ENABLED": "false", "PHASE26_RUN_REAL_TESTS": "0",
    "CHECKPOINT_CACHE_ENABLED": "false", "PYTHONIOENCODING": "utf-8",
    "OPENAI_API_KEY": "offline-evaluation-placeholder",
    "CHAT_API_KEY": "offline-evaluation-placeholder", "EMBEDDING_API_KEY": "offline-evaluation-placeholder",
}
SOURCE_DIRS = ["context", "intent", "memory", "sandbox", "runtime", "state", "subagents", "tools", "middleware"]


def hashes():
    paths = {BACKEND / "app/config.py", BACKEND / "app/agent/governance.py"}
    for name in SOURCE_DIRS:
        paths.update((BACKEND / "app/agent" / name).rglob("*.py"))
    paths.update(BACKEND / "tests" / name for name in MODULES)
    return {str(path.relative_to(ROOT)).replace("\\", "/"): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(paths) if path.is_file()}


def main():
    started = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
    before = hashes()
    command = [sys.executable, "-m", "pytest", *["tests/" + name for name in MODULES],
               "-q", "-ra", "--junitxml=" + str(OUT / "offline-junit.xml")]
    metadata = {"started_at": started, "cwd": str(BACKEND), "command": command,
                "environment_overrides": ENV, "source_hashes": before,
                "test_modules": MODULES, "timeout_seconds": 600}
    (OUT / "offline-manifest.json").write_text(json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    env = os.environ.copy()
    env.update(ENV)
    clock = time.monotonic()
    try:
        with (OUT / "offline-pytest.log").open("w", encoding="utf-8") as log:
            result = subprocess.run(command, cwd=BACKEND, env=env, stdout=log, stderr=subprocess.STDOUT,
                                    encoding="utf-8", timeout=600)
        exit_code = result.returncode
        timed_out = False
    except subprocess.TimeoutExpired:
        exit_code = None
        timed_out = True
    elapsed = round(time.monotonic() - clock, 3)
    modules = defaultdict(lambda: {"tests": 0, "passed": 0, "failed": 0, "errors": 0,
                                  "skipped": 0, "testcase_seconds": 0.0})
    issues = []
    junit = OUT / "offline-junit.xml"
    if junit.exists():
        tree = ET.parse(junit)
        for case in tree.iter("testcase"):
            name = case.attrib.get("classname", "unknown")
            status = "passed"
            for tag, label in (("failure", "failed"), ("error", "errors"), ("skipped", "skipped")):
                node = case.find(tag)
                if node is not None:
                    status = label
                    issues.append({"module": name, "name": case.attrib.get("name"), "status": status,
                                   "message": node.attrib.get("message", ""), "details": node.text or ""})
                    break
            row = modules[name]
            row["tests"] += 1
            row[status] += 1
            row["testcase_seconds"] += float(case.attrib.get("time", 0))
    for row in modules.values():
        row["testcase_seconds"] = round(row["testcase_seconds"], 3)
    totals = {key: sum(row[key] for row in modules.values()) for key in ("tests", "passed", "failed", "errors", "skipped")}
    after = hashes()
    changed = sorted(key for key in set(before) | set(after) if before.get(key) != after.get(key))
    limitations = [
        "Offline deterministic regression only; model, history, persistence and sandbox adapters are controlled test implementations.",
        "SQLite substitutes do not establish PostgreSQL advisory-lock, JSONB, migration or distributed-concurrency guarantees.",
        "Qdrant-local/injected embeddings do not measure live vector-service quality or payload-index performance.",
        "Real model, real PostgreSQL/Qdrant acceptance and real OpenSandbox tests are not part of this offline batch.",
        "Pass counts are unique within this invocation; do not sum them with overlapping historical batches.",
    ]
    summary = {"evaluation_mode": "offline_regression", "started_at": started,
               "finished_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
               "command_exit_code": exit_code, "timed_out": timed_out, "wall_seconds": elapsed,
               **totals, "modules": dict(sorted(modules.items())), "issues": issues,
               "source_changed_during_run": changed, "source_hashes_after": after,
               "limitations": limitations}
    (OUT / "offline-summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    lines = ["# 统一评测：离线回归", "", f"开始：{started}", "",
             f"本次独立组合：{totals['passed']} passed、{totals['failed']} failed、{totals['errors']} errors、{totals['skipped']} skipped；总计 {totals['tests']}；墙钟 {elapsed} 秒。",
             f"命令退出码：{exit_code}；超时：{timed_out}。", "",
             "| 模块 | 总数 | 通过 | 失败 | 错误 | 跳过 | 用例累计秒 |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    for name, row in sorted(modules.items()):
        lines.append(f"| {name} | {row['tests']} | {row['passed']} | {row['failed']} | {row['errors']} | {row['skipped']} | {row['testcase_seconds']} |")
    lines.extend(["", "## 失败与跳过", ""])
    for issue in issues:
        lines.append(f"- `{issue['module']}::{issue['name']}` — {issue['status']}：{issue['message']}")
    if not issues:
        lines.append("无。")
    lines.extend(["", "## 证据边界", "",
                  "使用当前工作区源代码，未修复或改写业务代码。测试子进程显式关闭上下文/Router/沙箱等全局连接入口，单项夹具按需启用并注入受控实现。真实服务开关 PHASE26_RUN_REAL_TESTS=0。",
                  "", "SQLite、内存 Checkpoint、受控模型、Qdrant-local 和假 SDK 仅验证确定性功能行为；不证明真实模型质量、数据库分布式锁、真实沙箱生命周期、线上性能或供应商费用。",
                  "", "同一模块参数化用例按 pytest 收集计数；当前批次与历史报告的重叠测试不重复累计。",
                  "", "## 工作区一致性", "",
                  "测试前后相关源码哈希变化：" + (", ".join(changed) if changed else "无"), "",
                  "完整命令、非敏感环境覆盖和 SHA-256 清单见 offline-manifest.json；原始输出见 offline-pytest.log；机器可读用例结果见 offline-junit.xml。", ""])
    (OUT / "offline.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({key: summary[key] for key in ("command_exit_code", "timed_out", "wall_seconds", "tests", "passed", "failed", "errors", "skipped", "source_changed_during_run")}, ensure_ascii=False))


if __name__ == "__main__":
    main()

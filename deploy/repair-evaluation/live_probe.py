"""Predeclared six-goal cohort: three repetitions, no rerun/exclusion of failures."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import subprocess
import time
from uuid import uuid4
from zoneinfo import ZoneInfo

from base_probe import Probe, OUT, COMPOSE


CASES = [
    ("memory_user_input", "本项目评测代号固定为杉木-731。请记住这一长期约束，只简短确认。", False),
    ("conversation", "你好，只用一句话说明可以协助什么。", False),
    ("research", "阅读所选合成材料，只简短列出基线准确率、移除模块X的准确率和未报告信息。只读，不检索、不写文件。", True),
    ("experiment", "依据所选合成材料设计一个检验模块X作用的消融实验。只给方案，不运行代码、不写文件；遵守本项目显存和随机种子约束。", True),
    ("writing", "依据所选合成材料，在聊天中起草80字左右的消融结果段落候选，明确测试数据和未报告项。只在聊天交付，不修改文件、不检索。", True),
    ("retrieval_research", "请检索内部论文库中关于 Dense BM25 Hybrid Retrieval 的合成测试论文，并只依据原文简短总结其检索方法，附实际证据引用。不要外部搜索、不要写文件。", False),
]
ROLES = {"research": "researcher", "experiment": "experimenter", "writing": "writer", "retrieval_research": "researcher"}


def now():
    return datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()


def classify_goal(record):
    """Conservative program checks; academic quality remains separately reviewable."""
    row, case = record["run"], record["case"]
    output = row.get("output") or {}
    summary = output.get("summary") or ""
    events = record.get("events", [])
    children = {}
    for event in events:
        if event["type"] == "subtask.updated":
            value = event.get("payload", {})
            identifier = value.get("subtask_id") or value.get("id")
            if identifier:
                children[identifier] = value
    role = ROLES.get(case)
    accepted = [child for child in children.values() if child.get("role") == role
                and child.get("status") == "completed"
                and (child.get("review") or child.get("result", {}).get("review") or {}).get("status") == "accepted"] if role else []
    outcome = output.get("collaboration_outcome") or row.get("state", {}).get("collaboration_outcome")
    if not outcome:
        outcome = (record.get("checkpoint") or {}).get("collaboration_outcome")
    requirements = {
        "completed_delivered": row.get("status") == "completed" and bool(row.get("delivered")),
        "nonempty_summary": bool(summary.strip()),
        "specialist_accepted": bool(accepted) if role else True,
        "goal_not_marked_blocked": outcome.get("goal_completed") is True if isinstance(outcome, dict) else True,
    }
    if case == "memory_user_input":
        requirements["confirms_exact_code"] = "杉木-731" in summary
    elif case == "research":
        requirements.update(values_preserved="80%" in summary and "75%" in summary,
                            missing_information_disclosed="未报告" in summary,
                            actual_citations=bool(output.get("citations")))
    elif case == "experiment":
        body = json.dumps(output, ensure_ascii=False)
        requirements.update(resource_constraint="8GB" in body or "8 GB" in body,
                            seed_constraint="42" in body,
                            control_design="消融" in body and ("对照" in body or "基线" in body))
    elif case == "writing":
        requirements["writer_candidate_content"] = any(
            item.get("kind") in {"candidate", "patch"} and item.get("content")
            for child in accepted for item in child.get("result", {}).get("handoff", {}).get("deliverables", []))
        requirements["synthetic_data_disclosed"] = "合成" in summary or "测试" in summary
        requirements["reported_values_preserved"] = "80%" in summary and "75%" in summary
    elif case == "retrieval_research":
        receipts = [event.get("payload", {}) for event in events if event["type"] in {"tool.finished", "subtask.tool.finished"}]
        requirements["actual_library_search"] = any(value.get("tool_name") in {"paper_search", "search_chunks"}
                                                      and value.get("status") == "ok" for value in receipts)
        requirements["actual_citations"] = bool(output.get("citations"))
        requirements["retrieval_method"] = "BM25" in summary and ("稠密" in summary or "dense" in summary.lower())
    return {"goal_completed": all(requirements.values()), "requirements": requirements,
            "accepted_specialist_ids": [child.get("id", child.get("subtask_id")) for child in accepted],
            "collaboration_outcome": outcome,
            "quality_scope": "Program checks only; not a general academic quality score"}


class RepairProbe(Probe):
    def __init__(self, profile, batch=None):
        if batch and (len(batch) > 32 or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789_-" for c in batch)):
            raise ValueError("Batch must contain at most 32 lowercase ASCII letters/digits/_/-")
        self.budget_profile = profile
        super().__init__(profile + ("-" + batch if batch else ""))
        if self.path.exists():
            raise FileExistsError(f"Refuse to overwrite evidence: {self.path}")
        self.data.update(scope="Dedicated paper-repair-evaluation-20261102 synthetic users only",
                         profile=self.profile, budget_profile=profile, batch=batch, started_at=now(), planned_repetitions=3,
                         planned_case_count=18 if profile == "configured500000" else 3,
                         planned_inputs=([CASES[1], CASES[2], CASES[5]] if profile == "default20000" else CASES), money_cost=None,
                         billing_scope="Provider usage when reported; unknown background extraction/embedding remains unknown")
        frozen = json.dumps(self.data["planned_inputs"], ensure_ascii=False, sort_keys=True).encode()
        self.data["planned_input_sha256"] = hashlib.sha256(frozen).hexdigest()
        self.save()

    def run_case(self, case, goal, material, repetition):
        name = f"{case}_{repetition}"
        record = super().run(name, goal, material=material, timeout=240)
        record.update(case=case, repetition=repetition)
        # Filter streamed text that the graph later revoked, not merely all deltas.
        aborted = {event.get("payload", {}).get("generation_id") for event in record["events"]
                   if event["type"] == "answer.aborted"}
        arrivals = [value for value in record["sse_arrivals"] if value.get("type") == "answer.delta"
                    and value.get("generation_id") and value["generation_id"] not in aborted]
        record["first_final_delta_ms"] = arrivals[0]["elapsed_ms"] if arrivals else None
        probe = subprocess.run(["docker", "compose", "-f", str(COMPOSE), "exec", "-T", "api", "python",
                                "/evaluation/checkpoint_probe.py", record["run"]["id"]], capture_output=True, timeout=45)
        if probe.returncode == 0:
            try:
                record["checkpoint"] = json.loads(probe.stdout.decode("utf-8"))[0]
            except (ValueError, IndexError):
                record["checkpoint_error"] = "invalid_probe_output"
        else:
            record["checkpoint_error"] = probe.stderr.decode("utf-8", errors="replace")[-1500:]
        record["goal_evaluation"] = classify_goal(record)
        self.check(name + ":goal_completed", record["goal_evaluation"]["goal_completed"],
                   requirements=record["goal_evaluation"]["requirements"])
        self.save()

    def main(self):
        self.setup()
        self.memory()
        if self.budget_profile == "default20000":
            selected = [("conversation", CASES[1][1], False), ("research", CASES[2][1], True),
                        ("retrieval_research", CASES[5][1], False)]
            jobs = [(1, value) for value in selected]
        else:
            jobs = [(rep, value) for rep in range(1, 4) for value in CASES]
        for repetition, (case, goal, material) in jobs:
            before = len(self.data["runs"])
            try:
                self.run_case(case, goal, material, repetition)
            except Exception as exc:
                self.data.setdefault("probe_failures", []).append({"case": case, "repetition": repetition,
                    "error": type(exc).__name__ + ": " + str(exc)[:1500], "started_run_recorded": len(self.data["runs"]) > before})
                self.save()
        self.data["finished_at"] = now()
        records = self.data["runs"]
        self.data["metrics"] = {"planned": len(jobs), "observed": len(records),
            "completed_delivered": sum(record["run"].get("status") == "completed" and bool(record["run"].get("delivered")) for record in records),
            "goal_completed": sum(record.get("goal_evaluation", {}).get("goal_completed", False) for record in records),
            "failed": sum(record["run"].get("status") == "failed" for record in records),
            "waiting": sum(record["run"].get("status") in {"waiting_for_input", "waiting_for_approval"} for record in records)}
        self.save()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=["default20000", "configured500000"], required=True)
    parser.add_argument("--batch", help="Separate immutable evidence batch, e.g. review2")
    args = parser.parse_args()
    probe = RepairProbe(args.profile, args.batch)
    try:
        probe.main()
    finally:
        probe.client.close()

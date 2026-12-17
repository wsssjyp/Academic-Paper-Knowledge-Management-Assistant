"""Bounded real API evaluation; synthetic users only, raw evidence retained."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import subprocess
import threading
import time
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/testing/unified-evaluation-2026-10-31"
BASE = "http://127.0.0.1:28480"
COMPOSE = ROOT / "deploy/unified-evaluation/generated-compose.json"


class Probe:
    def __init__(self, profile):
        self.profile = profile
        self.path = OUT / ("live-" + profile + ".json")
        self.data = {"started_at": datetime.now().astimezone().isoformat(), "profile": profile,
            "scope": "real synthetic-user HTTP, PG16, MCP, model, embedding, Qdrant; no application data",
            "checks": [], "runs": [], "samples_are_small": True, "money_cost": None}
        self.client = httpx.Client(base_url=BASE, timeout=60, trust_env=False)

    def save(self):
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def req(self, method, path, **kwargs):
        response = self.client.request(method, "/api/v2" + path, **kwargs)
        if response.is_error:
            raise RuntimeError(f"{method} {path}: {response.status_code} {response.text[:700]}")
        return response.json()

    def check(self, name, passed, **details):
        row = {"name": name, "passed": bool(passed), **details}
        self.data["checks"].append(row)
        self.save()
        print(json.dumps({k: v for k, v in row.items() if k not in {"events", "context", "entries"}}, ensure_ascii=False), flush=True)

    def setup(self):
        suffix = uuid4().hex[:10]
        user = self.req("POST", "/auth/register", json={"username": "unified_" + suffix,
            "password": uuid4().hex, "display_name": "统一评测隔离用户"})
        project = self.req("POST", "/workspaces", json={"name": "统一评测合成项目 " + suffix})
        self.uid, self.pid = user["id"], project["id"]
        self.data.update(user_id=self.uid, project_id=self.pid)
        self.material = self.req("POST", f"/workspaces/{self.pid}/materials", files={"file": (
            "synthetic-ablation.txt", ("人工构造的评测材料，不是真实论文结论。\n"
            "数据集为合成分类集 S，指标为 Accuracy。基线准确率80%，移除模块X后准确率75%。\n"
            "未报告样本量、随机种子和误差范围。\n").encode(), "text/plain")})
        self.save()

    def thread(self):
        return self.req("POST", "/threads", json={"title": "隔离统一评测", "project_id": self.pid})["id"]

    def events(self, run_id):
        out = []
        while True:
            page = self.req("GET", f"/runs/{run_id}/events", params={"after_seq": out[-1]["seq"] if out else 0})
            page = [x for x in page if not out or x["seq"] > out[-1]["seq"]]
            out.extend(page)
            if len(page) < 100:
                return out

    def run(self, name, goal, *, material=False, tid=None, timeout=180):
        tid = tid or self.thread()
        start = time.monotonic()
        payload = {"goal": goal, "idempotency_key": str(uuid4()), "research_options": {
            "selected_material_ids": [self.material["id"]] if material else [], "allow_external_search": False}}
        row = self.req("POST", f"/threads/{tid}/runs", json=payload)
        duplicate = self.req("POST", f"/threads/{tid}/runs", json=payload)
        self.check(name + ":idempotency", duplicate["id"] == row["id"])
        arrivals, stop = [], threading.Event()
        def listen():
            try:
                with httpx.Client(base_url=BASE, cookies=self.client.cookies, trust_env=False, timeout=10) as client:
                    with client.stream("GET", f"/api/v2/runs/{row['id']}/events/stream") as response:
                        for line in response.iter_lines():
                            if stop.is_set():
                                break
                            if line.startswith("data: "):
                                value = json.loads(line[6:])
                                if "type" in value:
                                    arrivals.append({"seq": value["seq"], "type": value["type"],
                                        "generation_id": value.get("payload", {}).get("generation_id"),
                                        "elapsed_ms": round((time.monotonic() - start) * 1000, 2)})
            except Exception as exc:
                arrivals.append({"stream_error": type(exc).__name__})
        stream = threading.Thread(target=listen, daemon=True)
        stream.start()
        while time.monotonic() - start < timeout:
            row = self.req("GET", f"/runs/{row['id']}")
            if row["status"] not in {"queued", "running"} and (row["status"] != "completed" or row.get("delivered")):
                break
            time.sleep(.3)
        elapsed = round(time.monotonic() - start, 3)
        stop.set()
        stream.join(timeout=11)
        events = self.events(row["id"])
        if row["status"] in {"queued", "running", "waiting_for_input", "waiting_for_approval"}:
            self.req("POST", f"/runs/{row['id']}/cancel")
        generation = row.get("state", {}).get("control", {}).get("answer_generation_id")
        deltas = [x for x in arrivals if x.get("type") == "answer.delta" and
            (not generation or x.get("generation_id") == generation)]
        revisions = [x["payload"].get("revision") for x in events if x["type"] == "intent.recognized"]
        record = {"name": name, "thread_id": tid, "elapsed_seconds": elapsed, "run": row,
            "events": events, "sse_arrivals": arrivals, "first_final_delta_ms": deltas[0]["elapsed_ms"] if deltas else None,
            "intent_revisions": revisions, "goal": goal}
        self.data["runs"].append(record)
        self.check(name + ":completed_delivered", row["status"] == "completed" and row.get("delivered"),
            status=row["status"], seconds=elapsed, intent_revisions=revisions,
            total_tokens=row.get("state", {}).get("budget_state", {}).get("tokens"))
        return record

    def memory(self):
        mode = self.req("GET", f"/memory/projects/{self.pid}/mode")
        for value in ("shadow", "on"):
            mode = self.req("PUT", f"/memory/projects/{self.pid}/mode", json={"mode": value,
                "base_revision": mode["revision"], "idempotency_key": str(uuid4())})
        entry = self.req("POST", "/memory/entries", json={"project_id": self.pid,
            "content": "本项目实验显存上限为8GB，固定随机种子为42。", "fact_key": "gpu_limit",
            "kind": "fact", "base_revision": 0, "idempotency_key": str(uuid4())})
        for _ in range(30):
            status = self.req("GET", f"/memory/projects/{self.pid}/status")
            if status["index"]["pending"] == 0:
                break
            time.sleep(1)
        samples = []
        for query in ("显卡可使用多少内存", "实验的GPU资源限制", "随机性控制的数值"):
            result = self.req("POST", "/memory/search", json={"project_id": self.pid, "query": query})
            samples.append({"query": query, "result": result})
        self.data["memory_samples"] = samples
        self.check("memory:semantic_recall", all(any(x["id"] == entry["id"] for x in s["result"]["entries"]) for s in samples),
            sample_count=3, latency_ms=[s["result"]["latency_ms"] for s in samples])
        self.memory_id = entry["id"]
        self.save()

    def compact(self, tid, name):
        start = time.monotonic()
        payload = {"idempotency_key": str(uuid4())}
        row = self.req("POST", f"/threads/{tid}/context/compact", json=payload)
        duplicate = self.req("POST", f"/threads/{tid}/context/compact", json=payload)
        while row["status"] in {"queued", "running"} and time.monotonic() - start < 180:
            time.sleep(.5)
            row = self.req("GET", f"/runs/{row['id']}")
        context = self.req("GET", f"/threads/{tid}/context")
        self.data[name] = {"run": row, "context": context, "events": self.events(row["id"]),
            "seconds": round(time.monotonic() - start, 3)}
        self.check(name + ":queue", row["status"] == "completed" and row["id"] == duplicate["id"] and row.get("user_message_id") is None,
            status=row["status"], last_result=context.get("last_result"))
        if row["status"] in {"queued", "running", "waiting_for_input"}:
            self.req("POST", f"/runs/{row['id']}/cancel")
        return context

    def main(self):
        self.setup()
        if self.profile == "default20000":
            for i, goal in enumerate(("你好，只用一句话说明可以提供哪些论文研究帮助。", "只用一句中文解释什么是消融实验，无需文献分析。")):
                self.run("conversation_" + str(i + 1), goal)
            self.run("research", "阅读所选合成材料，只简短列出基线准确率、移除模块X的准确率和未报告信息。只读，不检索、不写文件。", material=True)
        elif self.profile == "retrieval500000":
            self.run("retrieval_research", "请检索内部论文库中关于 Dense BM25 Hybrid Retrieval 的合成测试论文，并只依据原文简短总结其检索方法，附实际证据引用。不要外部搜索、不要写文件。")
        else:
            self.memory()
            self.run("memory_user_input", "本项目评测代号固定为杉木-731。请记住这一长期约束，只简短确认。")
            extraction_start = time.monotonic()
            entries = []
            for _ in range(45):
                status = self.req("GET", f"/memory/projects/{self.pid}/status")
                entries = self.req("GET", "/memory/entries", params={"project_id": self.pid})["items"]
                if any("杉木-731" in e["content"] for e in entries):
                    break
                time.sleep(1)
            self.data["memory_extraction"] = {"entries": entries, "status": status,
                "observed_seconds": round(time.monotonic() - extraction_start, 3)}
            self.check("memory:real_background_extraction", any("杉木-731" in e["content"] and e["status"] == "active" for e in entries))
            basic = self.run("conversation", "你好，只用一句话说明可以协助什么。")
            research = self.run("research", "阅读所选合成材料，只简短列出基线准确率、移除模块X的准确率和未报告信息。只读，不检索、不写文件。", material=True)
            self.run("experiment", "依据所选合成材料设计一个检验模块X作用的消融实验。只给方案，不运行代码、不写文件；遵守本项目显存和随机种子约束。", material=True)
            self.run("writing", "依据所选合成材料，在聊天中起草80字左右的消融结果段落候选，明确测试数据和未报告项。只在聊天交付，不修改文件、不检索。", material=True)
            self.compact(basic["thread_id"], "short_context")
            tid = self.thread()
            seeded = subprocess.run(["docker", "compose", "-f", str(COMPOSE), "exec", "-T", "api", "python",
                "/evaluation/context_seed.py", self.uid, tid], capture_output=True, text=True, encoding="utf-8", timeout=90)
            self.data["context_seed"] = {"returncode": seeded.returncode, "stdout": seeded.stdout[-1500:], "stderr": seeded.stderr[-1500:]}
            if seeded.returncode == 0:
                context = self.compact(tid, "long_context")
                summary = context.get("summary") or {}
                self.check("long_context:constraints_preserved", "8GB" in json.dumps(summary) and "42" in json.dumps(summary),
                    summary_version=context.get("last_result", {}).get("summary_version"))
                sources = summary.get("sources", [])
                if sources:
                    read = self.req("GET", f"/threads/{tid}/context/read", params={"reference": sources[0]["reference"]})
                    self.check("long_context:original_read", read.get("verified") is True)
            current = self.req("GET", f"/memory/entries/{self.memory_id}")
            self.req("POST", f"/memory/entries/{self.memory_id}/forget", json={"base_revision": current["revision"], "idempotency_key": str(uuid4())})
            recalled = self.req("POST", "/memory/search", json={"project_id": self.pid, "query": "实验显存和随机种子"})
            self.check("memory:forgotten_excluded", all(e["id"] != self.memory_id for e in recalled["entries"]))
            before = self.req("GET", f"/threads/{research['thread_id']}/messages")
            subprocess.run(["docker", "compose", "-f", str(COMPOSE), "restart", "api"], check=True, capture_output=True, timeout=60)
            for _ in range(45):
                try:
                    self.req("GET", "/health")
                    break
                except Exception:
                    time.sleep(1)
            after = self.req("GET", f"/threads/{research['thread_id']}/messages")
            self.check("history:restart_identical", before["messages"] == after["messages"], message_count=len(before["messages"]))
            self.check("memory:forget_survives_restart", self.req("GET", f"/memory/entries/{self.memory_id}")["status"] == "forgotten")
            other = httpx.Client(base_url=BASE, trust_env=False, timeout=30)
            other.post("/api/v2/auth/register", json={"username": "foreign_" + uuid4().hex[:10], "password": uuid4().hex}).raise_for_status()
            denied = other.get(f"/api/v2/threads/{research['thread_id']}/context")
            self.check("context:foreign_user_denied", denied.status_code == 404, status_code=denied.status_code)
            other.close()
        self.data["finished_at"] = datetime.now().astimezone().isoformat()
        self.save()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=["default20000", "configured500000", "retrieval500000"], required=True)
    args = parser.parse_args()
    probe = Probe(args.profile)
    try:
        probe.main()
    except Exception as exc:
        probe.check("probe:execution", False, error=type(exc).__name__ + ": " + str(exc)[:1200])
        raise

"""Bounded real HTTP compile probe for the dedicated unified evaluation stack."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import io
import json
from pathlib import Path
import time
from uuid import uuid4
import zipfile
from zoneinfo import ZoneInfo

import httpx

BASE = "http://127.0.0.1:28880"
OUT = Path(__file__).resolve().parents[2] / "docs/testing/unified-followup-2026-11-02"
SOURCE = (r"\documentclass[UTF8,fontset=fandol]{ctexart}" + "\n"
          r"\begin{document}" + "\n统一评测中文编译探针。" + "\n"
          r"\section{隔离环境}This is synthetic evaluation content." + "\n"
          r"\end{document}" + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ready-timeout", type=int, default=180)
    parser.add_argument("--compile-timeout", type=int, default=180)
    args = parser.parse_args()
    assert 0 < args.ready_timeout <= 180 and 0 < args.compile_timeout <= 180
    OUT.mkdir(parents=True, exist_ok=True)
    if (OUT / "sandbox-results.json").exists():
        raise RuntimeError("Evidence already exists; choose a new probe label")
    report = {"evaluation_mode": "real_http_sandbox_compile", "base_url": BASE,
              "started_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
              "status": "running", "checks": [], "evaluation_id": uuid4().hex,
              "scope": "Synthetic users/projects in paper-followup-evaluation-20261102 only; no model calls",
              "not_tested": ["15-minute idle reclamation", "destructive fault injection",
                             "API process restart (reserved for coordinating parent)",
                             "model-driven writing/compilation and school-template acceptance"],
              "source_sha256": hashlib.sha256(SOURCE.encode()).hexdigest()}
    first = httpx.Client(base_url=BASE, trust_env=False, timeout=90)
    second = httpx.Client(base_url=BASE, trust_env=False, timeout=30)
    project_id = None
    authenticated = False

    def save():
        (OUT / "sandbox-results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def check(name, action):
        clock = time.monotonic()
        try:
            detail = action()
            row = {"name": name, "status": "passed", "detail": detail}
        except Exception as exc:
            row = {"name": name, "status": "failed", "error": str(exc)[:3000]}
        row["elapsed_ms"] = round((time.monotonic() - clock) * 1000, 3)
        report["checks"].append(row)
        save()
        print(json.dumps({key: row[key] for key in ("name", "status", "elapsed_ms")}, ensure_ascii=False), flush=True)
        return row.get("detail")

    def req(client, method, path, expected=200, **kwargs):
        response = client.request(method, "/api/v2" + path, **kwargs)
        assert response.status_code == expected, f"{method} {path}: HTTP {response.status_code}: {response.text[:1800]}"
        return response

    try:
        clock = time.monotonic()
        health = None
        last_error = "not ready"
        while time.monotonic() - clock < args.ready_timeout:
            try:
                response = first.get("/api/v2/health", timeout=3)
                if response.status_code == 200:
                    health = response.json()
                    break
                last_error = "HTTP " + str(response.status_code)
            except Exception as exc:
                last_error = type(exc).__name__ + ": " + str(exc)[:300]
            time.sleep(2)
        if health is None:
            report["checks"].append({"name": "isolated_api_readiness", "status": "blocked",
                "elapsed_ms": round((time.monotonic() - clock) * 1000, 3), "error": last_error})
            report["status"] = "blocked"
            return 2
        report["checks"].append({"name": "isolated_api_readiness", "status": "passed", "detail": health,
            "elapsed_ms": round((time.monotonic() - clock) * 1000, 3)})
        for index, client in enumerate((first, second)):
            user = req(client, "POST", "/auth/register", 201, json={
                "username": f"unified-sandbox-{report['evaluation_id'][:12]}-{index}",
                "password": uuid4().hex, "display_name": "隔离沙箱评测"}).json()
            report.setdefault("users", []).append(user["id"])
        authenticated = True
        project = req(first, "POST", "/workspaces", 201,
                      json={"name": "unified-sandbox-" + report["evaluation_id"]}).json()
        project_id = project["id"]
        report["project_id"] = project_id
        route = f"/workspaces/{project_id}"
        check("project_cross_user_denied", lambda: {"http_status": req(second, "GET", route, 404).status_code})
        enabled = check("user_sandbox_enabled", lambda: req(first, "GET", "/sandbox").json())
        assert enabled and enabled.get("enabled") is True, "User sandbox is not enabled"

        prepared = check("real_sandbox_prepare", lambda: req(first, "POST", route + "/prepare").json())
        if prepared is not None:
            def reuse():
                again = req(first, "POST", route + "/prepare").json()
                assert again.get("logical_id") and again.get("logical_id") == prepared.get("logical_id"), again
                assert again.get("generation") == prepared.get("generation"), again
                return {"before": prepared, "after": again}
            check("same_manifest_reuses_logical_id_and_generation", reuse)

        draft = req(first, "GET", route + "/draft").json()
        saved = req(first, "PUT", route + "/draft", json={"base_revision": draft["revision"],
            "files": {"main.tex": SOURCE}, "main_file": "main.tex"}).json()
        report["draft_revision"] = saved["revision"]
        payload = {"draft_revision": saved["revision"], "main_file": "main.tex",
                   "idempotency_key": "unified-" + report["evaluation_id"]}
        check("compilation_requires_explicit_confirmation", lambda: {"http_status": req(first, "POST",
            route + "/compilations", 403, json={**payload, "confirmed": False}).status_code})

        clock = time.monotonic()
        queued = check("confirmed_compilation_admission", lambda: req(first, "POST", route + "/compilations", 202,
            json={**payload, "confirmed": True}).json())
        if queued is None:
            report["status"] = "failed"
            return 1
        run_id = queued["id"]
        report["run_id"] = run_id
        report["thread_id"] = queued.get("thread_id")
        def duplicate():
            repeated = req(first, "POST", route + "/compilations", 202,
                           json={**payload, "confirmed": True}).json()
            assert repeated["id"] == run_id, repeated
            return {"run_id": run_id, "duplicate_id": repeated["id"]}
        check("compilation_idempotency", duplicate)
        row = queued
        deadline = time.monotonic() + args.compile_timeout
        while time.monotonic() < deadline:
            row = req(first, "GET", route + "/compilations/" + run_id).json()
            if row["status"] in {"failed", "cancelled", "interrupted", "waiting_for_input", "waiting_for_approval"}:
                break
            if row["status"] == "completed" and row.get("delivered"):
                break
            time.sleep(1)
        report["compilation_run"] = row
        report["compilation_wall_ms"] = round((time.monotonic() - clock) * 1000, 3)
        save()
        def completed():
            assert row["status"] == "completed", f"Run {row['status']}: {row.get('error')}"
            assert row.get("delivered"), "Completed output has not been delivered"
            receipt = row.get("output") or {}
            assert receipt.get("compile", {}).get("exit_code") == 0, receipt.get("compile")
            return {"run_id": run_id, "exit_code": 0, "elapsed_ms": report["compilation_wall_ms"],
                    "delivered": row.get("delivered")}
        ok = check("real_application_chinese_compile", completed)
        events = req(first, "GET", f"/runs/{run_id}/events").json()
        report["events"] = events
        if row["status"] in {"completed", "failed", "cancelled", "interrupted"}:
            def sse():
                stream = req(first, "GET", f"/runs/{run_id}/events/stream").text
                (OUT / "sandbox-events.sse").write_text(stream, encoding="utf-8")
                assert "event: run.terminal" in stream
                ids = [int(line[4:]) for line in stream.splitlines() if line.startswith("id: ")]
                assert ids == sorted(set(ids)), ids
                cursor = ids[len(ids) // 2] if ids else 0
                resumed = req(first, "GET", f"/runs/{run_id}/events/stream", headers={"Last-Event-ID": str(cursor)}).text
                resumed_ids = [int(line[4:]) for line in resumed.splitlines() if line.startswith("id: ")]
                assert resumed_ids == [value for value in ids if value > cursor], resumed_ids
                assert "event: run.terminal" in resumed
                return {"terminal": row["status"], "event_count": len(ids), "cursor": cursor,
                        "resumed_ids": resumed_ids}
            check("persisted_sse_terminal_and_exact_cursor_replay", sse)
        check("compile_run_cross_user_denied", lambda: {"http_status": req(second, "GET", f"/runs/{run_id}", 404).status_code})
        if ok:
            receipt = row["output"]
            artifacts = receipt["artifacts"]
            pdf = next(item for item in artifacts if item["media_type"] == "application/pdf")
            bundle = next(item for item in artifacts if item["media_type"] == "application/zip")
            report["pdf_artifact_id"] = pdf["artifact_id"]
            def pdf_check():
                data = req(first, "GET", "/artifacts/" + pdf["artifact_id"]).content
                assert data.startswith(b"%PDF-")
                (OUT / "sandbox-preview.pdf").write_bytes(data)
                return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            check("real_pdf_download", pdf_check)
            def source_check():
                data = req(first, "GET", "/artifacts/" + bundle["artifact_id"]).content
                (OUT / "sandbox-source.zip").write_bytes(data)
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    assert archive.read("main.tex").decode() == SOURCE
                    return {"files": archive.namelist(), "bytes": len(data), "exact_source": True}
            check("source_zip_matches_pinned_revision", source_check)
            check("pdf_artifact_cross_user_denied", lambda: {"http_status": req(second, "GET", "/artifacts/" + pdf["artifact_id"], 404).status_code})
            def latest():
                first_read = req(first, "GET", route + "/compilations/latest").json()
                refreshed = req(first, "GET", route + "/compilations/latest").json()
                assert first_read["last_successful"]["id"] == run_id
                assert refreshed["last_successful"]["id"] == run_id
                return {"run_id": run_id, "draft_revision": saved["revision"], "refresh_stable": True}
            check("latest_pdf_refresh_stable", latest)
            check("persisted_compile_completed_event", lambda: {"count": sum(event["type"] == "workspace.compile.completed" for event in events)}
                  if any(event["type"] == "workspace.compile.completed" for event in events)
                  else (_ for _ in ()).throw(AssertionError("Missing workspace.compile.completed")))
        report["status"] = "failed" if any(item["status"] == "failed" for item in report["checks"]) else "passed"
        return 0 if report["status"] == "passed" else 1
    except Exception as exc:
        report["status"] = "failed"
        report["fatal_error"] = type(exc).__name__ + ": " + str(exc)[:3000]
        return 1
    finally:
        if authenticated:
            check("own_user_sandbox_recycle", lambda: req(first, "POST", "/sandbox/recycle").json())
            report["cleanup_status"] = check("own_user_sandbox_after_recycle", lambda: req(first, "GET", "/sandbox").json())
        report["finished_at"] = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
        report["counts"] = {state: sum(item["status"] == state for item in report["checks"])
                            for state in ("passed", "failed", "blocked")}
        if report["counts"]["failed"]:
            report["status"] = "failed"
        save()
        lines = ["# 统一评测：真实沙箱与确定性编译", "", f"开始：{report['started_at']}",
                 f"结束：{report['finished_at']}", "", "结果：" + report["status"], "",
                 "本轮为真实 HTTP/PostgreSQL/Redis/OpenSandbox/TeX，无模型调用或接口替身。",
                 "编译从首次授权入队到完成交付耗时：" + str(report.get("compilation_wall_ms", "未测")) + " ms。",
                 "下表耗时仅计检查动作自身，整链路编译耗时以上述 compilation_wall_ms 为准。", "",
                 "| 检查 | 结果 | 耗时 ms |", "|---|---|---:|"]
        for item in report["checks"]:
            lines.append(f"| {item['name']} | {item['status']} | {item.get('elapsed_ms', '')} |")
        lines += ["", "未测：真实15分钟空闲回收、破坏性故障、API重启、模型驱动写作编译及学校模板。",
                  "仅使用本次新注册用户、项目、独立卷；未接受正文、未修改普通应用数据。原始事件、回执和失败原因见 sandbox-results.json。", ""]
        (OUT / "sandbox.md").write_text("\n".join(lines), encoding="utf-8")
        first.close()
        second.close()
        print(json.dumps({"status": report["status"], "counts": report["counts"]}), flush=True)


if __name__ == "__main__":
    raise SystemExit(main())

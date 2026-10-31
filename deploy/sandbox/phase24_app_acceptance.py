"""Real HTTP acceptance against an explicitly isolated Phase-24 application.

Never mocks backend services or migrates/deletes application data. Test accounts,
projects and artifacts are retained in the isolated deployment as evidence.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path
import secrets
import time
import uuid
import zipfile

import httpx


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:18024")
    parser.add_argument("--output", required=True)
    parser.add_argument("--confirm-isolated", action="store_true", required=True)
    parser.add_argument("--compile-timeout", type=int, default=240)
    parser.add_argument("--skip-compile", action="store_true")
    parser.add_argument("--metadata-only", action="store_true", help="Exercise metadata/file HTTP APIs without creating a real sandbox")
    parser.add_argument("--chat-only", action="store_true", help="Run exactly two real-model root Runs; no sandbox prepare or shell")
    args = parser.parse_args()
    report = {"status": "running", "url": args.url, "test_id": uuid.uuid4().hex,
              "checks": [], "scope": "Real HTTP, no mocks; dedicated isolated deployment only",
              "retained": "Only test accounts/projects/artifacts; no production data mutation"}
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)

    def save():
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    def check(name, action):
        try:
            detail = action()
            report["checks"].append({"name": name, "status": "passed", "detail": detail})
            print(f"PASS {name}", flush=True)
            return detail
        except Exception as exc:
            report["checks"].append({"name": name, "status": "failed", "error": str(exc)[:6000]})
            print(f"FAIL {name}: {exc}", flush=True)
            return None
        finally:
            save()

    clients = [httpx.Client(base_url=args.url.rstrip("/"), timeout=90, trust_env=False) for _ in range(2)]
    a, b = clients
    ready_deadline = time.monotonic() + 45
    while True:
        try:
            if a.get("/api/v2/health/live", timeout=2).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        if time.monotonic() >= ready_deadline:
            raise RuntimeError("Isolated application did not become live within 45 seconds")
        time.sleep(1)

    def req(client, method, path, expected=200, **kwargs):
        response = client.request(method, "/api/v2" + path, **kwargs)
        # A 423 confirms the mutation did not begin. Background note updates
        # share the user lease, so wait for them without replaying unknown RPCs.
        deadline = time.monotonic() + 45
        while response.status_code == 423 and expected != 423 and time.monotonic() < deadline:
            time.sleep(.5)
            response = client.request(method, "/api/v2" + path, **kwargs)
        assert response.status_code == expected, f"{method} {path}: {response.status_code} {response.text[:3000]}"
        return response

    def auth():
        users = []
        for index, client in enumerate(clients):
            username = f"phase24-acceptance-{report['test_id'][:12]}-{index}"
            password = secrets.token_urlsafe(24)
            user = req(client, "POST", "/auth/register", 201, json={"username": username, "password": password}).json()
            req(client, "POST", "/auth/logout")
            req(client, "GET", "/auth/me", 401)
            req(client, "POST", "/auth/login", json={"username": username, "password": password})
            assert req(client, "GET", "/auth/me").json()["id"] == user["id"]
            users.append(user)
        return users

    try:
        if check("register_login_session", auth) is None:
            raise RuntimeError("Authentication failed; dependent checks cannot run")
        project = req(a, "POST", "/workspaces", 201, json={"name": "phase24-acceptance-" + report["test_id"]}).json()
        pid = project["id"]
        report["project_id"] = pid
        if args.chat_only:
            thread = req(a, "POST", "/threads", 201, json={"title": "phase24-acceptance-chat", "project_id": pid}).json()
            tid = thread["id"]
            report["thread_id"] = tid

            def model_run(goal, mode, delegation=False):
                run = req(a, "POST", f"/threads/{tid}/runs", 202, json={"goal": goal, "mode": mode, "project_id": pid,
                    "kind": "async", "idempotency_key": "chat-" + uuid.uuid4().hex,
                    "research_options": {"allow_external_search": False}}).json()
                report.setdefault("model_runs", []).append(run)
                save()
                deadline = time.monotonic() + 240
                while time.monotonic() < deadline:
                    run = req(a, "GET", f"/runs/{run['id']}").json()
                    if run["status"] in {"completed", "failed", "cancelled", "interrupted", "waiting_approval", "waiting_information", "waiting_authorization"}:
                        break
                    time.sleep(1)
                report["model_runs"][-1] = run
                events = req(a, "GET", f"/runs/{run['id']}/events").json()
                report.setdefault("model_events", {})[run["id"]] = events
                save()
                assert run["status"] == "completed", f"Real model Run {run['status']}: {run.get('error')}"
                stream = req(a, "GET", f"/runs/{run['id']}/events/stream").text
                assert "event: run.terminal" in stream
                state = req(a, "GET", f"/threads/{tid}/state").json()
                history = req(a, "GET", f"/threads/{tid}/messages").json()
                report.setdefault("model_history", {})[run["id"]] = {"state": state, "history": history}
                assert history["checkpoint_id"] and len(history["messages"]) >= 2, history
                assert req(a, "GET", f"/threads/{tid}/messages").json()["checkpoint_id"] == history["checkpoint_id"]
                req(b, "GET", f"/threads/{tid}/messages", 404)
                if delegation:
                    subtasks = req(a, "GET", f"/sandbox/projects/{pid}/subtasks").json()
                    report["model_subtasks"] = subtasks
                    assert subtasks and any(row["status"] == "completed" for row in subtasks), f"No real successful subtask: {subtasks}"
                    assert any("subtask" in item["type"] for item in events), "No persisted subtask event"
                return {"run_id": run["id"], "checkpoint_id": history["checkpoint_id"], "messages": len(history["messages"]), "event_count": len(events)}

            check("real_model_chinese_sse_checkpoint_history", lambda: model_run(
                "这是隔离环境连接验收。请仅用中文回复：连接验收通过。不要调用工具，不要检索论文或互联网，不要访问工作区。", "simple"))
            check("real_model_durable_readonly_subtask_parent_review", lambda: model_run(
                "这是异步子任务验收。请必须调用一次 delegate_subagent，将任务委派为：仅根据常识用一句中文解释对照实验的作用，不调用工具、不检索互联网、不访问沙箱、不读写文件。allowed_tools传空列表。然后用 wait_subagents 等待该子任务真正完成，获取其结果并审阅，最终用一句中文总结结果。只能委派一个子任务，禁止Shell、沙箱、工作区授权及外部检索。", "complex", True))
            report["status"] = "failed" if any(item["status"] == "failed" for item in report["checks"]) else "passed"
            return 0 if report["status"] == "passed" else 1
        check("project_ownership", lambda: {"status": req(b, "GET", f"/workspaces/{pid}", 404).status_code})
        enabled = check("user_sandbox_enabled", lambda: req(a, "GET", "/sandbox").json())
        assert enabled and enabled.get("status") != "disabled", "User sandbox flags must be enabled in isolated environment"

        def shared():
            name = f"acceptance/{report['test_id']}.txt"
            data = b"phase24-real-shared-v1"
            first = req(a, "POST", "/sandbox/files/upload", data={"path": name}, files={"file": ("file.txt", data)}).json()
            assert first["version"] == hashlib.sha256(data).hexdigest()
            assert req(a, "GET", "/sandbox/files/download", params={"path": name}).content == data
            assert any(item["path"] == name for item in req(a, "GET", "/sandbox/files").json())
            req(b, "GET", "/sandbox/files/download", 404, params={"path": name})
            assert not any(item["path"] == name for item in req(b, "GET", "/sandbox/files").json())
            req(a, "POST", "/sandbox/files/upload", 409, data={"path": name, "version": "stale"}, files={"file": ("file.txt", b"bad")})
            second = req(a, "POST", "/sandbox/files/upload", data={"path": name, "version": first["version"]}, files={"file": ("file.txt", b"phase24-real-shared-v2")}).json()
            target = name.replace(".txt", "-renamed.txt")
            req(a, "POST", "/sandbox/files/rename", json={"path": name, "target": target, "version": second["version"]})
            req(a, "GET", "/sandbox/files/download", 404, params={"path": name})
            req(a, "DELETE", "/sandbox/files", 409, params={"path": target, "version": first["version"]})
            req(a, "DELETE", "/sandbox/files", params={"path": target, "version": second["version"]})
            req(a, "GET", "/sandbox/files/download", 404, params={"path": target})
            return {"path": name, "cas_conflict": 409, "other_user": 404, "deleted": True}
        check("shared_crud_cas_and_user_isolation", shared)

        def instructions():
            route = f"/sandbox/projects/{pid}/instructions"
            old = req(a, "GET", route).json()
            edited = req(a, "PUT", route, json={"content": "# Acceptance\nOnly use the current authorized project.\n", "revision": old["revision"]}).json()
            assert edited["published"] is None
            req(a, "POST", route + "/publish", 422, json={"revision": edited["revision"], "confirmed": False})
            req(a, "POST", route + "/publish", 409, json={"revision": "stale", "confirmed": True})
            published = req(a, "POST", route + "/publish", json={"revision": edited["revision"], "confirmed": True}).json()
            assert published["published"]["version"] == edited["revision"]
            req(b, "GET", route, 404)
            return {"revision": edited["revision"], "published": published["published"], "confirmation_required": True}
        check("instructions_explicit_immutable_publication", instructions)
        if args.metadata_only:
            report["checks"].append({"name": "sandbox_prepare_compile", "status": "not_run", "reason": "metadata-only; container image not ready"})
            report["status"] = "partial" if not any(item["status"] == "failed" for item in report["checks"]) else "failed"
            return 0 if report["status"] == "partial" else 1
        prepared = check("sandbox_prepare", lambda: req(a, "POST", f"/workspaces/{pid}/prepare").json())
        if prepared is None:
            raise RuntimeError("Sandbox prepare failed; no command replay attempted")

        if not args.skip_compile:
            def compilation():
                route = f"/workspaces/{pid}"
                draft = req(a, "GET", route + "/draft").json()
                source = "\\documentclass{ctexart}\n\\begin{document}\n用户持久沙箱真实验收。\\section{编译验证}Phase 24.\n\\end{document}\n"
                saved = req(a, "PUT", route + "/draft", json={"base_revision": draft["revision"], "files": {"main.tex": source}, "main_file": "main.tex"}).json()
                payload = {"draft_revision": saved["revision"], "main_file": "main.tex", "idempotency_key": "phase24-" + report["test_id"]}
                run = req(a, "POST", route + "/compilations", 202, json=payload).json()
                report["run_id"] = run["id"]
                save()
                duplicate = req(a, "POST", route + "/compilations", 202, json=payload).json()
                assert duplicate["id"] == run["id"], "Compilation idempotency created duplicate Run"
                deadline = time.monotonic() + args.compile_timeout
                while time.monotonic() < deadline:
                    run = req(a, "GET", route + "/compilations/" + run["id"]).json()
                    if run["status"] in {"completed", "failed", "cancelled", "interrupted"}:
                        break
                    time.sleep(1)
                report["compilation_run"] = run
                save()
                assert run["status"] == "completed", f"Compilation {run['status']}: {run.get('error')}"
                receipt = run["output"]
                assert receipt["compile"]["exit_code"] == 0, receipt["compile"]
                artifacts = receipt["artifacts"]
                pdf = next(item for item in artifacts if item["media_type"] == "application/pdf")
                pdf_data = req(a, "GET", "/artifacts/" + pdf["artifact_id"]).content
                assert pdf_data.startswith(b"%PDF-")
                output.with_suffix(".pdf").write_bytes(pdf_data)
                bundle = next(item for item in artifacts if item["media_type"] == "application/zip")
                bundle_data = req(a, "GET", "/artifacts/" + bundle["artifact_id"]).content
                with zipfile.ZipFile(io.BytesIO(bundle_data)) as archive:
                    assert archive.read("main.tex").decode() == source
                req(b, "GET", "/artifacts/" + pdf["artifact_id"], 404)
                req(b, "GET", "/runs/" + run["id"], 404)
                events = req(a, "GET", f"/runs/{run['id']}/events").json()
                assert any(item["type"] == "workspace.compile.completed" for item in events)
                stream = req(a, "GET", f"/runs/{run['id']}/events/stream").text
                assert "event: run.terminal" in stream and "workspace.compile.completed" in stream
                cursor = events[0]["seq"]
                resumed = req(a, "GET", f"/runs/{run['id']}/events/stream", headers={"Last-Event-ID": str(cursor)}).text
                resumed_ids = [int(line[4:]) for line in resumed.splitlines() if line.startswith("id: ")]
                assert all(item > cursor for item in resumed_ids)
                latest = req(a, "GET", route + "/compilations/latest").json()
                assert latest["last_successful"]["id"] == run["id"]
                assert req(a, "GET", f"/runs/{run['id']}").json()["id"] == run["id"]
                report["events"] = events
                return {"run_id": run["id"], "revision": saved["revision"], "pdf_sha256": hashlib.sha256(pdf_data).hexdigest(), "pdf_bytes": len(pdf_data), "source_bundle_exact": True, "sse_resume_ids": resumed_ids, "event_count": len(events)}
            check("deterministic_chinese_compile_artifacts_sse_restore", compilation)
        else:
            report["checks"].append({"name": "deterministic_compile", "status": "not_run"})

        check("user_sandbox_recycle", lambda: req(a, "POST", "/sandbox/recycle").json())
        report["status"] = "failed" if any(item["status"] == "failed" for item in report["checks"]) else "passed"
    except Exception as exc:
        report["status"] = "failed"
        report["fatal_error"] = str(exc)
        print(str(exc), flush=True)
    finally:
        for client in clients:
            client.close()
        save()
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())

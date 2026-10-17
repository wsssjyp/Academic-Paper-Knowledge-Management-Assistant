"""Execution references are scoped to a compilation, never paper evidence."""
from __future__ import annotations


def compilation_evidence(output: dict) -> list[dict]:
    execution = output.get("execution", {})
    run_id = execution.get("run_id")
    if not run_id:
        return []
    diagnostics = output.get("compile", {})
    return [{
        "id": f"workspace-compile:{run_id}:{artifact['artifact_id']}",
        "type": "workspace_execution", "source_type": "workspace_compile",
        "source_id": artifact["artifact_id"], "artifact_id": artifact["artifact_id"],
        "title": artifact.get("name", "Compilation artifact"),
        "snippet": f"Compilation of {diagnostics.get('main_file')}; exit code {diagnostics.get('exit_code')}; "
                   f"artifact {artifact.get('name')} ({artifact.get('size_bytes')} bytes).",
        "metadata": {**execution, "version_id": diagnostics.get("version_id"),
                     "draft_revision": diagnostics.get("draft_revision"),
                     "exit_code": diagnostics.get("exit_code")},
    } for artifact in output.get("artifacts", []) if artifact.get("artifact_id")]


def trusted_compilation_references(state: dict) -> tuple[dict, dict, dict]:
    """Rebuild references from this Run's server receipts, not model citations."""
    control, thread = state.get("control", {}), state.get("thread_data", {})
    identity = {"run_id": control.get("run_id"), "user_id": thread.get("user_id"),
                "project_id": control.get("project_id")}
    evidence, aliases, artifacts = {}, {}, {}
    if not all(identity.values()):
        return evidence, aliases, artifacts
    for receipt in state.get("receipts", []):
        if receipt.get("tool_name") != "workspace_compile" or receipt.get("status") != "ok":
            continue
        output = receipt.get("output", {})
        if output.get("execution") != identity:
            continue
        for item in compilation_evidence(output):
            evidence[item["id"]] = item
            aliases[item["artifact_id"]] = item["id"]
        for artifact in output.get("artifacts", []):
            if artifact.get("artifact_id") in aliases:
                artifacts[artifact["artifact_id"]] = dict(artifact)
    return evidence, aliases, artifacts

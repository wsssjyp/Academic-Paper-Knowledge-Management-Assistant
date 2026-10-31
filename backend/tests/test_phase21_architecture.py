"""Static boundaries preventing dispersed Phase 21 topology/status writers."""
import ast
from pathlib import Path

APP = Path(__file__).parents[1] / "app"


def tree(path):
    return ast.parse((APP / path).read_text(encoding="utf-8-sig"))


def test_runtime_and_history_do_not_declare_graph_edges():
    for path in ("agent/runtime/core.py", "agent/memory/history.py"):
        forbidden = [node.lineno for node in ast.walk(tree(path))
                     if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                     and node.func.attr in {"add_edge", "add_conditional_edges"}]
        assert not forbidden, (path, forbidden)


def test_metadata_update_cannot_change_status():
    repository = tree("repositories/conversation.py")
    method = next(node for node in ast.walk(repository)
                  if isinstance(node, ast.AsyncFunctionDef) and node.name == "update_run")
    parameters = method.args.args + method.args.kwonlyargs
    assert "status" not in {argument.arg for argument in parameters}
    assert not any(isinstance(node, ast.Attribute) and node.attr == "status"
                   and isinstance(node.ctx, ast.Store) for node in ast.walk(method))


def test_callers_do_not_use_metadata_status_escape_hatch():
    violations = []
    for path in APP.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "update_run"
                    and any(keyword.arg == "status" for keyword in node.keywords)):
                violations.append((str(path.relative_to(APP)), node.lineno))
    assert not violations


def test_run_state_assignments_only_in_transaction_entry():
    violations = []
    # These names identify Run rows in the audited lifecycle writers, rather
    # than unrelated approval, operation, candidate or delivery state machines.
    for path in ("repositories/conversation.py", "repositories/tool_operations.py",
                 "agent/runtime/run_manager.py", "mcp_tools/cutover.py", "maintenance/phase20_cutover.py",
                 "maintenance/phase21_cutover.py"):
        for node in ast.walk(tree(path)):
            if (isinstance(node, ast.Attribute) and node.attr == "status"
                    and isinstance(node.ctx, ast.Store) and isinstance(node.value, ast.Name)
                    and node.value.id in {"run", "current", "row"}):
                violations.append((path, node.lineno))
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "setattr" and len(node.args) >= 2
                    and isinstance(node.args[0], ast.Name)
                    and node.args[0].id in {"run", "current", "row"}
                    and isinstance(node.args[1], ast.Constant) and node.args[1].value == "status"):
                violations.append((path, node.lineno))
    assert not violations


def test_definitions_do_not_import_side_effect_services():
    forbidden = {"sqlalchemy", "app.db", "app.config", "app.repositories",
                 "app.agent.runtime", "app.agent.llm", "app.agent.mcp"}
    for node in ast.walk(tree("agent/state/definitions.py")):
        modules = ([node.module or ""] if isinstance(node, ast.ImportFrom)
                   else [alias.name for alias in node.names] if isinstance(node, ast.Import) else [])
        assert not any(module == prefix or module.startswith(prefix + ".")
                       for module in modules for prefix in forbidden)


def test_execution_versions_use_central_constant():
    for path in ("agent/runtime/core.py", "agent/runtime/run_manager.py",
                 "repositories/conversation.py", "models/orm.py",
                 "api/threads.py", "maintenance/phase21_cutover.py"):
        literals = {node.value for node in ast.walk(tree(path))
                    if isinstance(node, ast.Constant) and isinstance(node.value, str)}
        assert "agent-state-v1" not in literals, path
        if path != "maintenance/phase21_cutover.py":
            assert "phase20-v1" not in literals, path

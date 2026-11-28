"""Model admission and root budget guards do not infer undocumented capabilities."""
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from app.config import settings
from app.agent.budget.capabilities import resolve, snapshot
from app.agent.budget.ledger import Ledger
from app.agent.state.definitions import RunEvent, RunTransitionFacts, resolve_run_transition, RunTransitionConflict
from app.reliability.errors import BudgetExceeded

@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(settings, "chat_base_url", "https://provider.test/v1")
    monkeypatch.setattr(settings, "chat_model", "exact")
    monkeypatch.setattr(settings, "intent_router_model", None)
    monkeypatch.setattr(settings, "model_capabilities_json", json.dumps({"https://provider.test/v1": {"exact": {"context_window": 100000, "max_output_tokens": 16000}}}))

@pytest.mark.asyncio
async def test_window_includes_output_and_safety(configured):
    cap = await resolve("exact")
    assert cap["input_budget"] == 100000-settings.context_output_reserve-5000
    assert cap["source"] == "server_configuration"

@pytest.mark.asyncio
async def test_money_cap_requires_verified_prices(configured):
    with pytest.raises(ValueError, match="verified pricing"):
        await snapshot({"max_cost": 1})

@pytest.mark.asyncio
async def test_invalid_window_is_rejected(configured, monkeypatch):
    monkeypatch.setattr(settings, "model_capabilities_json", json.dumps({"https://provider.test/v1": {"exact": {"context_window": True, "max_output_tokens": 20}}}))
    with pytest.raises(ValueError, match="model_capabilities_required"):
        await resolve("exact")

@pytest.mark.asyncio
async def test_shared_root_counts_child_reservations(monkeypatch):
    from app.agent.budget import ledger
    row = SimpleNamespace(payload={"kind": "model", "reserved_tokens": 90, "started_at": "2026-11-02T00:00:00+00:00", "finished_at": "2026-11-02T00:00:01+00:00"})
    db = SimpleNamespace(scalar=AsyncMock(return_value=SimpleNamespace(input_json={})), get=AsyncMock(return_value=None), scalars=AsyncMock(return_value=[row]))
    @asynccontextmanager
    async def sessions():
        yield db
    monkeypatch.setattr(ledger, "session_scope", sessions)
    policy = {"models": {"answer": {}}, "limits": {"max_tokens":100, "max_time_ms":600000, "max_iterations":32}}
    with pytest.raises(BudgetExceeded) as error:
        await Ledger("root",policy).reserve("other-child", estimated_tokens=11)
    assert error.value.detail.budget["dimension"] == "tokens"


@pytest.mark.asyncio
async def test_auxiliary_reservation_leaves_persisted_model_slot_for_handoff(monkeypatch):
    from app.agent.budget import ledger

    row = SimpleNamespace(payload={"kind": "model", "reserved_tokens": 10,
        "started_at": "2026-11-02T00:00:00+00:00", "finished_at": "2026-11-02T00:00:01+00:00"})
    db = SimpleNamespace(scalar=AsyncMock(return_value=SimpleNamespace(input_json={})),
        get=AsyncMock(return_value=None), scalars=AsyncMock(return_value=[row]))

    @asynccontextmanager
    async def sessions():
        yield db

    monkeypatch.setattr(ledger, "session_scope", sessions)
    policy = {"models": {"answer": {}}, "limits": {"max_time_ms": 600000, "max_iterations": 2}}
    with pytest.raises(BudgetExceeded) as error:
        await Ledger("root", policy).reserve("assessment", keep_model_calls=1)
    assert error.value.detail.budget["dimension"] == "iterations"

@pytest.mark.parametrize("field,value", [("budget_adjustment_valid",False),("checkpoint_matches",False),("unknown_operations",True),("owner_matches",False),("active_available",False)])
def test_budget_continuation_guard(field,value):
    facts=RunTransitionFacts(True,True,active_available=True,queue_unblocked=True,checkpoint_matches=True,budget_adjustment_valid=True)
    assert resolve_run_transition("failed",RunEvent.BUDGET_CONTINUE,facts).target == "queued"
    with pytest.raises(RunTransitionConflict):
        resolve_run_transition("failed",RunEvent.BUDGET_CONTINUE,replace(facts,**{field:value}))


@pytest.mark.asyncio
@pytest.mark.parametrize("expected,newcap,valid", [("cp",201,True),("stale",201,False),("cp",100,False),(None,201,False)])
async def test_budget_retry_keeps_same_run_and_requires_raised_cap(monkeypatch, expected,newcap,valid):
    from app.agent.runtime import run_manager as module
    run=SimpleNamespace(id="root",status="failed",thread_id="thread",input_json={"goal":"task",
        "execution_policy":{"version":"model-budget-v1","root_run_id":"root","limits":{"max_tokens":100}}},
        state_json={"error_detail":{"budget":{"dimension":"tokens","limit":100,"used":150}}},done_at=None,error="stop")
    session=SimpleNamespace(flush=AsyncMock())
    @asynccontextmanager
    async def sessions():
        yield session
    monkeypatch.setattr(module,"session_scope",sessions)
    monkeypatch.setattr(module,"has_uncertain_writes",AsyncMock(return_value=False))
    monkeypatch.setattr(module,"publish",AsyncMock())
    monkeypatch.setattr(module.conversation_repository,"get_run",AsyncMock(return_value=run))
    transition=AsyncMock()
    monkeypatch.setattr(module.conversation_repository,"transition_run",transition)
    create=AsyncMock()
    monkeypatch.setattr(module.conversation_repository,"create_run",create)
    manager=module.RunManager.__new__(module.RunManager)
    manager._observe_checkpoint=AsyncMock()
    manager._run_dict=lambda value:{"id":value.id}
    manager._runtime_for=lambda _:SimpleNamespace(graph=SimpleNamespace(aget_state=AsyncMock(return_value=SimpleNamespace(config={"configurable":{"checkpoint_id":"cp"}},next=("model",)))),_config=lambda _: {})
    request={"checkpoint_id":expected,"budget":{"max_tokens":newcap}}
    if valid:
        result=await manager.retry("root",budget_update=request)
        assert result["id"] == "root" and run.input_json["execution_policy"]["root_run_id"] == "root"
        transition.assert_awaited_once()
        assert transition.await_args.args[2] == RunEvent.BUDGET_CONTINUE
    else:
        with pytest.raises(ValueError):
            await manager.retry("root",budget_update=request)
        transition.assert_not_awaited()
    create.assert_not_awaited()


from datetime import datetime, timezone
import asyncio
from app.agent.governance import Governance, RunBudget
from app.agent.context.integration import BudgetedContextModel


def short_root(monkeypatch):
    ledger=Ledger("root",{"models":{"summary":{"input_budget":100000,"output_reserve":8192}},"limits":{}})
    monkeypatch.setattr(ledger,"remaining_time",AsyncMock(return_value=(600000,15)))
    monkeypatch.setattr(ledger,"reserve",AsyncMock(return_value="reservation"))
    monkeypatch.setattr(ledger,"settle",AsyncMock())
    monkeypatch.setattr(ledger,"mark_unknown",AsyncMock())
    return ledger


def test_active_time_merges_parallel_intervals_and_excludes_idle_gaps():
    def row(start,end):
        return SimpleNamespace(payload={"started_at":f"2026-11-02T00:00:{start:02}+00:00","finished_at":f"2026-11-02T00:00:{end:02}+00:00"})
    assert Ledger.elapsed_ms([row(0,10),row(5,15),row(20,25)]) == 20000


@pytest.mark.asyncio
async def test_auxiliary_model_is_cancelled_at_shared_root_remainder(monkeypatch):
    cancelled=[]
    class Slow:
        async def ainvoke(self,messages):
            try:
                await asyncio.sleep(3)
            finally:
                cancelled.append(True)
    ledger=short_root(monkeypatch)
    governance=Governance(budget=RunBudget(max_time_ms=600000))
    governance.ledger=ledger
    from langchain_core.messages import HumanMessage
    with pytest.raises(BudgetExceeded) as error:
        await BudgetedContextModel(Slow(),governance).ainvoke([HumanMessage(content="hello")])
    assert error.value.detail.budget["dimension"] == "time_ms"
    assert cancelled
    ledger.mark_unknown.assert_awaited_once_with("reservation")
    ledger.settle.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("read_only",[True,False])
async def test_tool_is_cancelled_at_shared_root_remainder(monkeypatch,read_only):
    from pydantic import BaseModel
    from app.agent.tools.capabilities import ToolSpec,ToolContext
    cancelled=[]
    class Args(BaseModel):
        pass
    async def slow(args,context):
        try:
            await asyncio.sleep(3)
        finally:
            cancelled.append(True)
    ledger=short_root(monkeypatch)
    governance=Governance(budget=RunBudget(max_time_ms=600000))
    governance.ledger=ledger
    result=await governance.execute(ToolSpec(name="slow",description="slow",args_schema=Args,handler=slow,read_only=read_only),{},ToolContext(run_id="child",tool_call_id="call"))
    assert cancelled
    assert result.error_detail.code == ("time_ms_budget_exhausted" if read_only else "unknown_result")
    ledger.settle.assert_not_awaited()
    assert ledger.mark_unknown.await_count >= 1


@pytest.mark.asyncio
async def test_cached_tool_closes_new_reservation(monkeypatch):
    from pydantic import BaseModel
    from app.agent.tools.capabilities import ToolSpec,ToolContext
    class Args(BaseModel):
        pass
    ledger=short_root(monkeypatch)
    monkeypatch.setattr(ledger,"remaining_time",AsyncMock(return_value=(600000,600000)))
    handler=AsyncMock(return_value={"value":1})
    governance=Governance()
    governance.ledger=ledger
    spec=ToolSpec(name="cached",description="cached",args_schema=Args,handler=handler,idempotent=True)
    await governance.execute(spec,{},ToolContext(run_id="root",tool_call_id="first"))
    await governance.execute(spec,{},ToolContext(run_id="root",tool_call_id="second"))
    assert handler.await_count == 1
    assert ledger.settle.await_count == 2


@pytest.mark.asyncio
async def test_main_model_is_cancelled_at_shared_root_remainder(monkeypatch):
    from app.agent.runtime.core import AgentRuntime
    from app.agent.tools.capabilities import ToolRegistry
    from langgraph.checkpoint.memory import InMemorySaver
    monkeypatch.setattr(settings,"context_management_enabled",False)
    cancelled=[]
    class Slow:
        async def ainvoke(self,messages):
            try:
                await asyncio.sleep(3)
            finally:
                cancelled.append(True)
    ledger=short_root(monkeypatch)
    governance=Governance(budget=RunBudget(max_time_ms=600000))
    governance.ledger=ledger
    runtime=AgentRuntime(model=Slow(),tools=ToolRegistry(),middleware=[],checkpointer=InMemorySaver())
    monkeypatch.setattr(runtime,"_governance",lambda state:governance)
    policy={"models":{"answer":{"input_budget":100000,"output_reserve":8192}}}
    with pytest.raises(BudgetExceeded):
        await runtime.invoke(run_id="root",thread_id="thread",user_id="user",goal="hello",execution_policy=policy)
    assert cancelled
    ledger.settle.assert_not_awaited()


@pytest.mark.asyncio
async def test_resume_budget_stop_does_not_cancel_pending_checkpoint(monkeypatch):
    from app.agent.runtime import run_manager as module
    from app.agent.state.definitions import GRAPH_VERSION
    run=SimpleNamespace(id="root",user_id="user",status="waiting_for_input",thread_id="thread",input_json={"execution_policy":{"version":"model-budget-v1"}},state_json={"interrupt":{"type":"information_request","interrupt_id":"interrupt"}})
    session=SimpleNamespace()
    @asynccontextmanager
    async def sessions():
        yield session
    monkeypatch.setattr(module,"session_scope",sessions)
    monkeypatch.setattr(module.conversation_repository,"get_run",AsyncMock(return_value=run))
    monkeypatch.setattr(module.conversation_repository,"get_run_for_update",AsyncMock(return_value=run))
    monkeypatch.setattr(module.conversation_repository,"get_thread",AsyncMock(return_value=SimpleNamespace(active_run_id="root",graph_version=GRAPH_VERSION)))
    async def transition(session,id,event,**kwargs):
        run.status="failed" if event == RunEvent.FAIL else "running"
    monkeypatch.setattr(module.conversation_repository,"transition_run",transition)
    monkeypatch.setattr(module.conversation_repository,"update_run",AsyncMock())
    monkeypatch.setattr(module.conversation_repository,"release_run",AsyncMock())
    sink=SimpleNamespace(emit=AsyncMock())
    monkeypatch.setattr(module,"DatabaseEventSink",lambda _:sink)
    snapshot=SimpleNamespace(values={"control":{"run_id":"root"}},interrupts=(object(),),config={"configurable":{"checkpoint_id":"cp"}})
    runtime=SimpleNamespace(graph=SimpleNamespace(aget_state=AsyncMock(return_value=snapshot)),_config=lambda _: {},resume=AsyncMock(side_effect=BudgetExceeded("tokens",limit=100,used=101)),request_cancel=AsyncMock())
    manager=module.RunManager.__new__(module.RunManager)
    manager._runtime_for=lambda _:runtime
    manager._observe_checkpoint=AsyncMock()
    manager._runtimes={}
    manager._active_tasks={}
    async def invoke(id,coroutine):
        return await coroutine
    manager._invoke_task=invoke
    with pytest.raises(BudgetExceeded):
        await manager._resume_locked("root",{"type":"information_request","information":"value","interrupt_id":"interrupt","checkpoint_id":"cp"},user_id="user")
    assert run.status == "failed"
    runtime.request_cancel.assert_not_awaited()
    module.conversation_repository.release_run.assert_awaited_once()

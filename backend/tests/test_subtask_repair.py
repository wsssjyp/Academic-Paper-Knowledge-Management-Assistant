"""Regression tests for live observations, task capabilities and bounded recovery."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from app.agent.governance import Governance
from app.agent.subagents.durable import DurableSubtaskScheduler
from app.agent.subagents.executor import SubagentArgs, SubagentExecutor, register_subagent_tool
from app.agent.tools.capabilities import ToolContext, ToolRegistry
from app.reliability.errors import classify


class Repository:
    def __init__(self):
        self.rows = {}

    async def list(self, parent):
        return [deepcopy(row) for row in self.rows.values() if row['parent_run_id'] == parent]

    async def create(self, record):
        self.rows.setdefault(record['id'], deepcopy(record))
        return deepcopy(self.rows[record['id']])


def setup():
    repository = Repository()
    registry = ToolRegistry()
    scheduler = DurableSubtaskScheduler(None, repository)
    executor = SubagentExecutor(SimpleNamespace(tools=registry), scheduler)
    register_subagent_tool(registry, executor)
    return repository, registry, scheduler, executor


def task(identifier='a', **changes):
    row = dict(id=identifier, parent_run_id='parent', user_id='user', project_id='project',
               thread_id='thread', tool_call_id=f'{identifier}-dispatch', attempts=0,
               status='running', checkpoint_ns=f'subagent:{identifier}', output_dir=f'/tasks/{identifier}/output',
               result={}, payload={'role': 'writer', 'intent_revision': 1, 'intent_task_ids': ['t1']})
    row.update(changes)
    return row


def context(**changes):
    values = dict(run_id='parent', root_run_id='parent', user_id='user', project_id='project',
                  thread_id='thread', tool_call_id='delegate', intent_revision=1,
                  collaboration_policy='specialists-v1',
                  delegable_tools=['paper_search', 'search_chunks', 'paper_read', 'context_search'])
    values.update(changes)
    return ToolContext(**values)


def args(**changes):
    values = dict(goal='检索论文', role='researcher', context='内部论文库查询',
                  acceptance_criteria=['返回原文证据'], skill_names=['paper-evidence'])
    values.update(changes)
    return SubagentArgs(**values)


@pytest.mark.asyncio
async def test_registered_wait_reads_latest_terminal_state_instead_of_cached_running():
    repository, registry, _, _ = setup()
    repository.rows['a'] = task()
    governance = Governance()
    spec = registry.get('wait_subagents')
    first = await governance.execute(spec, {'timeout_seconds': 0}, context(tool_call_id='wait-1'))
    assert first.output['subtasks'][0]['status'] == 'running'
    repository.rows['a']['status'] = 'completed'
    second = await governance.execute(spec, {'timeout_seconds': 0}, context(tool_call_id='wait-2'))
    assert second.output['subtasks'][0]['status'] == 'completed'
    assert second.output['pending_review_ids'] == ['a']
    third = await governance.execute(spec, {'timeout_seconds': 0}, context(tool_call_id='wait-3'))
    assert third.error_detail.next_action == 'correct_arguments'


@pytest.mark.asyncio
async def test_retrieval_requires_actual_library_tools_before_dispatch():
    repository, _, _, executor = setup()
    decision = {'tasks': [{'id': 't1', 'intent': 'retrieve_sources', 'slots': {}, 'depends_on': []}]}
    with pytest.raises(Exception) as caught:
        await executor.run(args(allowed_tools=['context_search', 'paper_read']), context(intent_decision=decision))
    assert classify(caught.value).next_action == 'correct_arguments'
    assert not repository.rows


@pytest.mark.asyncio
async def test_specialist_receives_validated_count_and_only_its_assigned_intent(monkeypatch):
    from app.agent.subagents import executor as executor_module
    from langgraph.checkpoint.memory import InMemorySaver

    repository, registry, _, executor = setup()
    count_task = {"id": "t1", "intent": "retrieve_sources", "slots": {
        "query": "GraphRAG", "output_requirements": {"count": 3}}, "depends_on": []}
    other = {"id": "t2", "intent": "draft_text", "slots": {}, "depends_on": ["t1"]}
    await executor.run(args(), context(intent_decision={"tasks": [count_task, other]}))
    record = next(iter(repository.rows.values()))
    assert record["payload"]["intent_tasks"] == [count_task]

    observed = []
    async def invoke(**kwargs):
        observed.append(json.loads(kwargs["goal"]))
        return {"final_answer": {"handoff": {}}, "evidence": []}

    monkeypatch.setattr(executor_module, "AgentRuntime", lambda **kwargs: SimpleNamespace(invoke=invoke))
    monkeypatch.setattr(executor_module, "validate_handoff", lambda *args, **kwargs: {"evidence_ids": []})
    executor.parent = SimpleNamespace(model=None, tools=registry, checkpointer=InMemorySaver(), store=None, events=None)
    await executor.execute_persisted({**record, "lease_token": "lease"})
    assert observed[0]["intent_tasks"] == [count_task]


@pytest.mark.asyncio
async def test_ambiguous_role_tasks_need_explicit_task_ids():
    repository, _, _, executor = setup()
    decision = {'tasks': [{'id': 't1', 'intent': 'read_sources'}, {'id': 't2', 'intent': 'analyze_sources'}]}
    with pytest.raises(Exception) as caught:
        await executor.run(args(), context(intent_decision=decision))
    assert classify(caught.value).next_action == 'correct_arguments'
    assert not repository.rows


@pytest.mark.asyncio
async def test_replacement_requires_closed_failure_and_preserves_lineage():
    repository, _, _, executor = setup()
    previous = task('old', status='failed', result={'error': 'bad shape', 'review': {'status': 'pending'}},
                    payload={'role': 'researcher', 'intent_revision': 1, 'intent_task_ids': ['t1'],
                             'recovery_count': 0, 'lineage_id': 'old'})
    repository.rows['old'] = previous
    decision = {'tasks': [{'id': 't1', 'intent': 'retrieve_sources', 'slots': {}, 'depends_on': []}]}
    with pytest.raises(Exception):
        await executor.run(args(replaces_subtask_id='old'), context(intent_decision=decision))
    previous['result']['review']['status'] = 'blocked'
    result = await executor.run(args(replaces_subtask_id='old'), context(intent_decision=decision))
    assert result['subagent']['lineage_id'] == 'old'
    assert result['subagent']['recovery_count'] == 1
    assert result['subagent']['intent_task_ids'] == ['t1']


def test_blocked_attempt_is_not_a_successful_business_goal():
    from app.agent.subagents.roles import collaboration_outcome
    child = {'id': 'old', 'role': 'writer', 'status': 'failed', 'review': {'status': 'blocked'}}
    plan = {'goal': '写作', 'task_kind': 'writing', 'required_roles': ['writer']}
    outcome = collaboration_outcome(plan, [child])
    assert outcome['goal_completed'] is False
    assert outcome['blocked_roles'] == ['writer']


@pytest.mark.parametrize('case', ['pending', 'unknown', 'mutating', 'limit', 'new-name', 'wrong-project', 'needs-input'])
def test_recovery_rules_reject_unsafe_or_unbounded_replacements(case):
    from app.agent.state.definitions import subtask_recovery_metadata
    previous = task('old', status='failed', result={'review': {'status': 'blocked'}},
                    payload={'role': 'writer', 'intent_revision': 1, 'intent_task_ids': ['t1'],
                             'lineage_id': 'old', 'recovery_count': 0})
    replacement = task('new', payload={**previous['payload'], 'replaces_subtask_id': 'old', 'goal': 'renamed'})
    if case == 'pending': previous['result']['review']['status'] = 'pending'
    elif case == 'unknown': previous['status'] = 'unknown'
    elif case == 'mutating': previous['payload']['may_mutate'] = True
    elif case == 'limit': previous['payload']['recovery_count'] = 2
    elif case == 'new-name': replacement['payload'].pop('replaces_subtask_id')
    elif case == 'wrong-project': replacement['project_id'] = 'other'
    elif case == 'needs-input': previous['result']['handoff'] = {'status': 'needs_input'}
    with pytest.raises(ValueError):
        subtask_recovery_metadata(replacement, [previous])


def test_recovery_budget_includes_quality_revision_and_rejects_second_replacement_branch():
    from app.agent.state.definitions import subtask_recovery_metadata
    first = task('old', status='completed', result={'review': {'status': 'blocked'}},
                 payload={'role': 'writer', 'intent_revision': 1, 'intent_task_ids': ['t1'],
                          'lineage_id': 'root', 'revision_round': 1})
    record = task('new', payload={**first['payload'], 'replaces_subtask_id': 'old'})
    metadata = subtask_recovery_metadata(record, [first])
    assert metadata == {'lineage_id': 'root', 'recovery_count': 2}
    existing = {**record, 'payload': {**record['payload'], **metadata}}
    with pytest.raises(ValueError, match='already been replaced'):
        subtask_recovery_metadata({**record, 'id': 'third'}, [first, existing])


def test_independent_governed_tasks_of_same_role_do_not_share_success():
    from app.agent.subagents.roles import collaboration_outcome, finalization_gaps
    plan = {'goal': '分别阅读和比较', 'task_kind': 'research', 'required_roles': ['researcher']}
    decision = {'tasks': [{'id': 't1', 'intent': 'read_sources'}, {'id': 't2', 'intent': 'analyze_sources'}]}
    child = {'id': 'done', 'role': 'researcher', 'status': 'completed', 'review': {'status': 'accepted'},
             'intent_task_ids': ['t1']}
    outcome = collaboration_outcome(plan, [child], decision)
    assert outcome['goal_completed'] is False
    assert outcome['unresolved_task_ids'] == ['t2']
    assert any('t2' in gap for gap in finalization_gaps(plan, [child], decision))
    blocked = {'id': 'blocked', 'role': 'researcher', 'status': 'failed', 'review': {'status': 'blocked'},
               'intent_task_ids': ['t2']}
    assert not finalization_gaps(plan, [child, blocked], decision)
    assert not collaboration_outcome(plan, [child, blocked], decision)['goal_completed']


def test_old_skill_pin_is_read_from_immutable_snapshot_after_new_release(monkeypatch):
    import app.agent.skills.managed as managed
    pins = managed.pin_skills('writer', ['academic-writing'])
    old = deepcopy(pins[0])
    old['version'] = '1.0.0'
    old['sha256'] = managed._hash(old)
    monkeypatch.setattr(managed, '_read_release', lambda path: (_ for _ in ()).throw(AssertionError('must not reread release')))
    managed.validate_skill_pins('writer', [old])
    assert managed.read_pinned_skill([old], old['name'])['version'] == '1.0.0'
    assert pins[0]['version'] == '1.1.0'


@pytest.mark.asyncio
async def test_capability_check_does_not_grant_search_forbidden_by_user():
    repository, _, _, executor = setup()
    decision = {'tasks': [{'id': 't1', 'intent': 'retrieve_sources', 'slots': {}, 'depends_on': []}]}
    with pytest.raises(Exception) as caught:
        await executor.run(args(allowed_tools=['paper_search', 'search_chunks']),
                           context(intent_decision=decision, intent_constraints={'forbidden_actions': ['search']}))
    assert classify(caught.value).next_action == 'correct_arguments'
    assert not repository.rows


@pytest.mark.asyncio
async def test_unique_task_mapping_preserves_search_capabilities():
    repository, _, _, executor = setup()
    decision = {'tasks': [{'id': 't1', 'intent': 'retrieve_sources', 'slots': {}, 'depends_on': []}]}
    result = await executor.run(args(allowed_tools=['paper_search', 'search_chunks']), context(intent_decision=decision))
    saved = repository.rows[result['subagent']['id']]
    assert saved['payload']['intent_task_ids'] == ['t1']
    assert set(saved['payload']['allowed_tools']) == {'paper_search', 'search_chunks', 'read_subagent_skill', 'read_subagent_output'}


@pytest.mark.asyncio
async def test_authoritative_admission_rechecks_lineage_under_parent_lock(monkeypatch):
    """SQL repository logic with an explicit transaction/row-lock test double.

    Real PostgreSQL isolation is evaluated separately; this checks both concurrent
    callers cannot pass a stale executor precheck and consume one replacement twice.
    """
    import asyncio
    from contextlib import asynccontextmanager
    from datetime import timedelta
    from app.agent.subagents import durable
    from app.models.orm import Run
    from app.models.subtask import AgentSubtask
    parent = SimpleNamespace(id='parent', user_id='user', status='running')
    old = AgentSubtask(**task('old', status='failed', result={'review': {'status': 'blocked'}},
                       payload={'role': 'writer', 'intent_revision': 1, 'intent_task_ids': ['t1'],
                                'lineage_id': 'old', 'recovery_count': 0}),
                       deadline=durable.now() + timedelta(seconds=300))
    rows = [old]
    lock = asyncio.Lock()
    seen_parent_locks = []

    class Session:
        async def scalar(self, query):
            if query.column_descriptions[0]['entity'] is Run:
                seen_parent_locks.append(query._for_update_arg is not None)
                return parent
            params = query.compile().params
            if 'tool_call_id_1' in params:
                return next((row for row in rows if row.tool_call_id == params['tool_call_id_1']), None)
            return rows[0] if rows else None

        async def scalars(self, query):
            return SimpleNamespace(all=lambda: rows[:])

        def add(self, row):
            rows.append(row)

        async def flush(self):
            await asyncio.sleep(0)

    @asynccontextmanager
    async def scope():
        async with lock:
            yield Session()

    monkeypatch.setattr(durable, 'session_scope', scope)
    repository = durable.SQLSubtaskRepository()
    payload = {**old.payload, 'replaces_subtask_id': 'old'}
    results = await asyncio.gather(repository.create(task('a', payload=payload)),
                                   repository.create(task('b', payload=payload)), return_exceptions=True)
    assert sum(isinstance(item, dict) for item in results) == 1
    failure = next(item for item in results if isinstance(item, Exception))
    assert classify(failure).next_action == 'correct_arguments'
    assert len(rows) == 2 and seen_parent_locks == [True, True]
    winner = next(item for item in results if isinstance(item, dict))
    replay = await repository.create(task(winner['id'], payload=payload))
    assert replay['payload']['recovery_count'] == 1
    assert replay['id'] == winner['id'] and len(rows) == 2


def test_model_observation_does_not_repeat_large_deliverables():
    from app.agent.subagents.executor import model_subtask
    row = dict(id="child", status="completed", role="writer", result={"handoff": {
        "status": "ready", "summary": "ready", "deliverables": [{"title": "draft",
        "kind": "candidate", "content": "x" * 200000}]}})
    view = model_subtask(row)
    assert "content" not in view["deliverables"][0]
    assert view["deliverables"][0]["total_chars"] == 200000
    assert "accepted" in view["allowed_review_actions"]
    row["result"]["handoff"]["status"] = "needs_input"
    assert model_subtask(row)["allowed_review_actions"] == ["blocked"]
    assert len(row["result"]["handoff"]["deliverables"][0]["content"]) == 200000


@pytest.mark.asyncio
async def test_failed_child_read_returns_correctable_error():
    repository, registry, _, _ = setup()
    repository.rows["a"] = task(status="failed", result={"error": "bad evidence"})
    receipt = await Governance().execute(registry.get("read_subagent_output"),
        {"subtask_id": "a"}, context(tool_call_id="read"))
    assert receipt.error_detail.next_action == "correct_arguments"
    assert receipt.error_detail.field_issues[0]["path"] == ["subtask_id"]

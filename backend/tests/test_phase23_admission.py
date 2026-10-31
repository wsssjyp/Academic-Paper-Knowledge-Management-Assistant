from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from app.workspaces.admission import skill_snapshot


@pytest.mark.asyncio
async def test_skill_pins_are_release_ids_and_manifests_not_mutable_binding(monkeypatch, tmp_path):
    from app.agent.skills import workspace
    builtin = tmp_path / 'skills' / 'writing'
    builtin.mkdir(parents=True)
    (builtin / 'SKILL.md').write_text('instructions')
    monkeypatch.setattr(workspace, 'BUILTIN_ROOT', builtin.parent)
    binding = SimpleNamespace(pending_operation_id=None, skill_id='first', name='custom')
    skill = SimpleNamespace(id='first', user_id='owner', status='active', manifest={'sha256': 'a' * 64})
    session = SimpleNamespace(scalars=AsyncMock(return_value=[binding]), get=AsyncMock(return_value=skill))
    pins = await skill_snapshot(session, 'owner', 'project')
    binding.skill_id = 'second'
    assert pins[0]['skill_id'] == 'first'
    assert pins[1]['namespace'] == 'builtin'
    assert pins[1]['manifest']['files'][0]['path'] == 'SKILL.md'
    binding.pending_operation_id = 'sync'
    with pytest.raises(ValueError, match='synchronization'):
        await skill_snapshot(session, 'owner', 'project')

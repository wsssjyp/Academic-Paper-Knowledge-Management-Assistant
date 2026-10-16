"""Read immutable skill identities during Run admission, without execution locks."""
import hashlib
import json
from sqlalchemy import select
from app.models.workspace_skills import ProjectSkillBinding, WorkspaceSkill


async def skill_snapshot(session, user_id: str, project_id: str) -> list[dict]:
    from app.agent.skills.workspace import BUILTIN_ROOT
    pins = []
    bindings = await session.scalars(select(ProjectSkillBinding).where(
        ProjectSkillBinding.project_id == project_id, ProjectSkillBinding.user_id == user_id))
    for binding in bindings:
        if binding.pending_operation_id:
            raise ValueError("Skill synchronization is incomplete; retry admission after reconciliation")
        if not binding.skill_id:
            continue
        skill = await session.get(WorkspaceSkill, binding.skill_id)
        if skill is None or skill.user_id != user_id or skill.status == 'draft':
            raise ValueError("Project skill release is unavailable")
        pins.append({'namespace': 'user', 'name': binding.name, 'skill_id': skill.id,
                     'sha256': skill.manifest['sha256'], 'manifest': skill.manifest})
    for directory in sorted(BUILTIN_ROOT.iterdir()):
        if not directory.is_dir():
            continue
        files = [{'path': p.relative_to(directory).as_posix(),
                  'sha256': hashlib.sha256(p.read_bytes()).hexdigest(), 'size_bytes': p.stat().st_size}
                 for p in sorted(directory.rglob('*')) if p.is_file()]
        digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
        pins.append({'namespace': 'builtin', 'name': directory.name,
                     'skill_id': f'builtin:{directory.name}:{digest}', 'sha256': digest,
                     'manifest': {'files': files, 'entry': 'SKILL.md', 'requires': []}})
    return pins

"""Legacy cutover preserves remote outcomes and rejects incomplete page ranges."""
import json

import pytest

from app.config import settings
from app.maintenance.parser_pipeline import read_manifest
from app.services.mineru import _save


def test_inventory_preserves_unknown_and_known_task_facts(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, 'upload_dir', str(tmp_path))
    identity = 'a' * 64
    root = tmp_path/'parsed'/identity
    root.mkdir(parents=True)
    state = {'version':1, 'original_hash':identity, 'strategy':'split_only', 'batches':[
        {'ordinal':0, 'filename':'batch-0000.pdf', 'start_page':1, 'end_page':20,
         'state':'uploaded', 'task_id':'known'},
        {'ordinal':1, 'filename':'batch-0001.pdf', 'start_page':21, 'end_page':30,
         'state':'submission_unknown'}]}
    _save(root/'manifest.json', state)
    before = (root/'manifest.json').read_bytes()
    _, recovered = read_manifest(identity, identity)
    assert recovered == state
    assert (root/'manifest.json').read_bytes() == before
    state['batches'][1]['start_page'] = 22
    _save(root/'manifest.json', state)
    with pytest.raises(ValueError, match='contiguous'):
        read_manifest(identity, identity)


def test_manifest_overflow_preserves_previous_recovery_evidence(tmp_path):
    path = tmp_path/'manifest.json'
    _save(path, {'task_id':'known', 'state':'submission_unknown'})
    with pytest.raises(ValueError, match='quota'):
        _save(path, {'oversized':'x'*(4*1024**2)})
    assert json.loads(path.read_text())['task_id'] == 'known'
    assert not list(tmp_path.glob('*.tmp'))

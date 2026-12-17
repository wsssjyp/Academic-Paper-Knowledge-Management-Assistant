"""Deterministic concurrency, artifact integrity and bounded streaming probes."""
import asyncio
import hashlib
import json
from collections import Counter
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import fitz
import httpx
import pytest

from app.services import mineru, pdf_process
from app.services.parser_resources import ParserLimits


class Resources:
    def __init__(self):
        self.slots = {'document': asyncio.Semaphore(2), 'remote': asyncio.Semaphore(4)}
        self.active = Counter()
        self.peak = Counter()

    @asynccontextmanager
    async def capacity(self, kind, owner, limits):
        async with self.slots[kind]:
            key = owner.rsplit(':', 2)[0] if kind == 'remote' else kind
            self.active[kind] += 1
            self.active[key] += 1
            self.peak[kind] = max(self.peak[kind], self.active[kind])
            self.peak[key] = max(self.peak[key], self.active[key])
            try:
                yield SimpleNamespace(token='offline', retain=lambda: None)
            finally:
                self.active[kind] -= 1
                self.active[key] -= 1

    async def rate_limit(self, *args):
        pass


class Store:
    def __init__(self):
        self.saved = {}

    async def load(self, batch):
        return batch

    async def save(self, batch, token=None):
        self.saved[batch['ordinal']] = dict(batch)


def document(path, label, pages=43):
    with fitz.open() as doc:
        for index in range(pages):
            doc.new_page().insert_text((40, 40), f'{label} page {index}')
        doc.save(path)
    return path


@pytest.mark.asyncio
async def test_two_documents_have_four_overlapping_batches_and_ordered_output(tmp_path, monkeypatch):
    resources = Resources()
    limits = ParserLimits(preprocess_strategy='split_only', poll_interval=0)
    monkeypatch.setattr(mineru, 'settings', SimpleNamespace(upload_path=tmp_path,
        pdf_preprocess_strategy='split_only', mineru_poll_interval=0, mineru_batch_timeout=30,
        mineru_base_url='https://mineru.net'))

    async def local(operation, path, *, root=None, state=None, **kwargs):
        # Explicit offline native-operation injection; production uses spawn.
        if operation == 'inspect':
            return mineru.inspect_pdf(path)
        mineru.prepare_batches(path, root, state, root/'manifest.json', limits)
        return state

    monkeypatch.setattr(pdf_process, 'run_pdf', local)
    sequence = 0

    async def handle(request):
        nonlocal sequence
        if request.method == 'POST':
            sequence += 1
            task = str(sequence)
            await asyncio.sleep(.04)
            return httpx.Response(200, json={'code': 0, 'data': {'task_id': task,
                'file_url': 'https://mineru.net/input'}})
        if '/parse/' in request.url.path:
            return httpx.Response(200, json={'code': 0, 'data': {'state': 'done',
                'markdown_url': 'https://mineru.net/output.md'}})
        return httpx.Response(200, text='# Section\n\nOriginal paragraph')

    original = httpx.AsyncClient
    monkeypatch.setattr(mineru.httpx, 'AsyncClient', lambda **kwargs: original(
        transport=httpx.MockTransport(handle), **kwargs))
    sources = [document(tmp_path/'a.pdf', 'A'), document(tmp_path/'b.pdf', 'B')]
    artifacts = await asyncio.gather(*(mineru.parse_document(source, resources=resources,
        batch_store=Store(), limits=limits) for source in sources))
    assert resources.peak['remote'] == 4
    for source in sources:
        assert resources.peak[str(source.resolve())] == 2
    for artifact in artifacts:
        paper = artifact.load_paper(upload_root=tmp_path)
        texts = [Path(ref).read_text(encoding='utf-8') for ref in artifact.batch_refs]
        assert paper.full_text == mineru._merge_markdown_batches(texts)
        assert len(artifact.batch_refs) == 3
        assert paper.full_text.count('# Section') == 1
        assert paper.full_text.count('Original paragraph') == 3
        artifact.cleanup_intermediates(upload_root=tmp_path)
        assert all(Path(ref).exists() for ref in artifact.batch_refs)
        assert not list(Path(artifact.manifest_ref).parent.glob('batch-*.pdf'))


@pytest.mark.asyncio
async def test_streaming_quota_removes_partial_file(tmp_path):
    class ResponseStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(5):
                yield b'a' * 1024
    def handle(request):
        return httpx.Response(200, stream=ResponseStream(), headers={'Content-Type':'text/plain'})
    target = tmp_path/'output.md'
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(ValueError, match='quota'):
            await mineru._download(client, 'https://mineru.net/output.md', target,
                mineru.time.time()+30, 2048, markdown=True)
    assert not target.exists()
    assert not list(tmp_path.glob('*.part'))


def test_artifact_rejects_forged_root_and_content_changes(tmp_path):
    from app.services.parse_artifact import ParseArtifact
    root = tmp_path/'parsed'/'id'
    root.mkdir(parents=True)
    text = root/'merged.md'
    text.write_bytes(b'body')
    artifact = ParseArtifact(paper={'paper_id':'id', 'file_hash':'id', 'filename':'x.pdf', 'title':'Title'},
        revision='r', manifest_ref=str(root/'manifest.json'), batch_refs=[], merged_ref=str(text),
        merged_sha256=hashlib.sha256(b'body').hexdigest(), markdown_bytes=4)
    assert artifact.load_paper(upload_root=tmp_path).full_text == 'body'
    text.write_bytes(b'evil')
    with pytest.raises(ValueError, match='hash'):
        artifact.load_paper(upload_root=tmp_path)
    with pytest.raises(ValueError, match='reference'):
        artifact.model_copy(update={'manifest_ref':str(tmp_path/'other'/'manifest.json')}).load_paper(upload_root=tmp_path)


def test_merge_rejects_changed_batch_and_total_quota(tmp_path):
    text = tmp_path/'batch-0000.md'
    text.write_bytes(b'12345')
    batch = {'ordinal':0,'markdown_hash':hashlib.sha256(b'12345').hexdigest()}
    with pytest.raises(ValueError, match='quota'):
        mineru._merge_artifact(tmp_path,[batch],4,10)
    assert not (tmp_path/'merged.md').exists()
    assert not (tmp_path/'merged.md.part').exists()
    text.write_bytes(b'xxxxx')
    with pytest.raises(ValueError, match='changed'):
        mineru._merge_artifact(tmp_path,[batch],10,10)


@pytest.mark.asyncio
async def test_unknown_sibling_preserves_evidence_when_first_error_is_rejection(tmp_path, monkeypatch):
    limits = ParserLimits(preprocess_strategy='split_only', poll_interval=0)
    monkeypatch.setattr(mineru, 'settings', SimpleNamespace(upload_path=tmp_path,
        mineru_base_url='https://mineru.net'))
    async def local(operation, path, *, root=None, state=None, **kwargs):
        if operation == 'inspect':
            return mineru.inspect_pdf(path)
        mineru.prepare_batches(path, root, state, root/'manifest.json', limits)
        return state
    monkeypatch.setattr(pdf_process, 'run_pdf', local)
    submissions, store = [], Store()
    async def handle(request):
        assert len(store.saved) == 3
        name = json.loads(request.content)['file_name']
        submissions.append(name)
        if name == 'batch-0000.pdf':
            await asyncio.sleep(.02)
            return httpx.Response(403)
        await asyncio.sleep(.04)
        raise httpx.ReadTimeout('unknown task creation', request=request)
    original = httpx.AsyncClient
    monkeypatch.setattr(mineru.httpx, 'AsyncClient', lambda **kwargs: original(
        transport=httpx.MockTransport(handle), **kwargs))
    path = document(tmp_path/'a.pdf', 'A')
    with pytest.raises(httpx.HTTPStatusError) as failure:
        await mineru.parse_document(path, resources=Resources(), batch_store=store, limits=limits)
    assert failure.value.keep_evidence is True
    assert failure.value.parser_error_code == 'mineru_submission_unknown'
    assert set(submissions) == {'batch-0000.pdf', 'batch-0001.pdf'}


@pytest.mark.asyncio
@pytest.mark.parametrize('missing', [True, False])
async def test_asset_repair_reuses_its_allocation_at_total_quota(tmp_path, missing):
    limits = ParserLimits(image_bytes=4, images_bytes=4)
    state, calls = {}, []
    def handle(request):
        calls.append(request.url)
        return httpx.Response(200, content=b'png!', headers={'Content-Type':'image/png'})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        async def render():
            return await mineru._assets('![a](image.png)', 'https://mineru.net/result.md',
                tmp_path, 'paper', client, mineru.time.time()+30, state,
                tmp_path/'manifest.json', limits=limits)
        original = await render()
        asset = tmp_path/'assets'/next(iter(state['assets'].values()))['filename']
        if missing:
            asset.unlink()
        else:
            asset.write_bytes(b'bad!')
        assert await render() == original
    assert asset.read_bytes() == b'png!'
    assert len(calls) == 2
    assert sum(item['bytes'] for item in state['assets'].values()) == 4


@pytest.mark.asyncio
async def test_api_response_is_bounded_before_json_decode():
    class ResponseStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(20):
                yield b'a' * 65536
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request:
        httpx.Response(200, stream=ResponseStream()))) as client:
        with pytest.raises(ValueError, match='response quota'):
            await mineru._request(client, 'GET', 'https://mineru.net/task',
                deadline=mineru.time.time()+30)


@pytest.mark.asyncio
async def test_safe_query_retries_reacquire_rate_and_persist_delay():
    calls, rates, deferred = [], [], []
    def handle(request):
        calls.append(request)
        return httpx.Response(429, headers={'Retry-After':'0'}) if len(calls) == 1 else httpx.Response(200)
    async def before():
        rates.append(True)
    async def defer(delay):
        deferred.append(delay)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        response = await mineru._request(client, 'GET', 'https://mineru.net/task',
            deadline=mineru.time.time()+30, retry=True, before_attempt=before, on_retry=defer)
    assert response.status_code == 200
    assert len(rates) == 2
    assert deferred == [0]


@pytest.mark.asyncio
async def test_oversized_legacy_manifest_is_rejected_before_loading(tmp_path, monkeypatch):
    path = document(tmp_path/'a.pdf', 'A', pages=1)
    paper = mineru.inspect_pdf(path)
    root = tmp_path/'parsed'/paper.paper_id
    root.mkdir(parents=True)
    (root/'manifest.json').write_bytes(b' '*(4*1024*1024+1))
    monkeypatch.setattr(mineru, 'settings', SimpleNamespace(upload_path=tmp_path))
    async def local(operation, *args, **kwargs):
        assert operation == 'inspect'
        return paper
    monkeypatch.setattr(pdf_process, 'run_pdf', local)
    with pytest.raises(ValueError, match='manifest quota'):
        await mineru.parse_document(path, resources=Resources(), batch_store=Store(),
            limits=ParserLimits())


@pytest.mark.asyncio
async def test_legacy_windows_completed_batches_import_without_remote_calls(tmp_path, monkeypatch):
    path = document(tmp_path/'old.pdf', 'Old', pages=1)
    paper = mineru.inspect_pdf(path)
    limits = ParserLimits(preprocess_strategy='split_only')
    root = tmp_path/'parsed'/paper.paper_id
    root.mkdir(parents=True)
    state = {'version':1, 'original_hash':paper.file_hash, 'strategy':'split_only'}
    mineru.prepare_batches(path, root, state, root/'manifest.json', limits)
    body = '# Section\n\nKnown completed content\n'
    (root/'batch-0000.md').write_bytes(body.replace('\n', '\r\n').encode())
    state['batches'][0].update(state='done', task_id='preserved',
        markdown_hash=hashlib.sha256(body.encode()).hexdigest())
    mineru._save(root/'manifest.json', state)
    monkeypatch.setattr(mineru, 'settings', SimpleNamespace(upload_path=tmp_path,
        mineru_base_url='https://mineru.net'))
    async def local(operation, source, **kwargs):
        if operation == 'inspect':
            return paper
        return json.loads((root/'manifest.json').read_text(encoding='utf-8'))
    monkeypatch.setattr(pdf_process, 'run_pdf', local)
    original = httpx.AsyncClient
    monkeypatch.setattr(mineru.httpx, 'AsyncClient', lambda **kwargs: original(
        transport=httpx.MockTransport(lambda request: pytest.fail('Completed legacy batch resubmitted')), **kwargs))
    artifact = await mineru.parse_document(path, resources=Resources(), batch_store=Store(), limits=limits)
    assert artifact.load_paper(upload_root=tmp_path).full_text == body
    assert (root/'batch-0000.md').read_bytes() == body.encode()
    assert json.loads((root/'manifest.json').read_text(encoding='utf-8'))['batches'][0]['task_id'] == 'preserved'


@pytest.mark.parametrize('changed', ['manifest', 'batch', 'image'])
def test_artifact_checks_all_formal_assets_before_reuse(tmp_path, changed):
    from app.services.parse_artifact import ParseArtifact
    root = tmp_path/'parsed'/'id'
    root.mkdir(parents=True)
    files = {name:root/(name+'.dat') for name in ['manifest', 'batch', 'image', 'merged']}
    for path in files.values():
        path.write_bytes(b'body')
    digest = hashlib.sha256(b'body').hexdigest()
    artifact = ParseArtifact(paper={'paper_id':'id', 'file_hash':'id', 'filename':'x.pdf', 'title':'T'},
        revision='r', manifest_ref=str(files['manifest']), manifest_sha256=digest,
        batch_refs=[str(files['batch'])], batch_sha256=[digest],
        assets=[{'ref':str(files['image']), 'bytes':4, 'sha256':digest}],
        merged_ref=str(files['merged']), merged_sha256=digest, markdown_bytes=4)
    assert artifact.load_paper(upload_root=tmp_path).full_text == 'body'
    files[changed].write_bytes(b'evil')
    with pytest.raises(ValueError, match='hash mismatch'):
        artifact.load_paper(upload_root=tmp_path)


@pytest.mark.parametrize('broken', ['gap', 'missing_tail'])
def test_resumed_batch_inventory_cannot_silently_drop_pages(tmp_path, broken):
    path = document(tmp_path/'input.pdf', 'Input', pages=3)
    root = tmp_path/'batches'
    root.mkdir()
    limits = ParserLimits(batch_pdf_pages=2, preprocess_strategy='split_only')
    state = {'strategy':'split_only'}
    mineru.prepare_batches(path, root, state, root/'manifest.json', limits)
    if broken == 'gap':
        state['batches'][1]['start_page'] = 4
    else:
        state['batches'].pop()
    with pytest.raises(ValueError, match='page'):
        mineru.prepare_batches(path, root, state, root/'manifest.json', limits)


@pytest.mark.asyncio
async def test_batch_wall_clock_timeout_retains_ambiguous_submission(tmp_path, monkeypatch):
    path = document(tmp_path/'slow.pdf', 'Slow', pages=1)
    limits = ParserLimits(preprocess_strategy='split_only', batch_timeout=.02)
    monkeypatch.setattr(mineru, 'settings', SimpleNamespace(upload_path=tmp_path,
        mineru_base_url='https://mineru.net'))
    async def local(operation, source, *, root=None, state=None, **kwargs):
        if operation == 'inspect':
            return mineru.inspect_pdf(source)
        mineru.prepare_batches(source, root, state, root/'manifest.json', limits)
        return state
    monkeypatch.setattr(pdf_process, 'run_pdf', local)
    async def slow(request):
        await asyncio.sleep(1)
        pytest.fail('Batch deadline did not cancel the slow network operation')
    original = httpx.AsyncClient
    monkeypatch.setattr(mineru.httpx, 'AsyncClient', lambda **kwargs: original(
        transport=httpx.MockTransport(slow), **kwargs))
    store = Store()
    with pytest.raises(TimeoutError) as caught:
        await mineru.parse_document(path, limits=limits, resources=Resources(), batch_store=store)
    assert caught.value.keep_evidence is True
    assert store.saved[0]['state'] == 'submission_unknown'


@pytest.mark.asyncio
async def test_recovery_adopts_all_existing_remote_facts_before_first_submission(tmp_path, monkeypatch):
    limits = ParserLimits(preprocess_strategy='split_only', poll_interval=0)
    path = document(tmp_path/'legacy.pdf', 'Legacy')
    paper = mineru.inspect_pdf(path)
    root = tmp_path/'parsed'/paper.paper_id
    root.mkdir(parents=True)
    state = {'version':1, 'original_hash':paper.file_hash, 'strategy':'split_only', 'revision':'legacy'}
    mineru.prepare_batches(path, root, state, root/'manifest.json', limits)
    state['batches'][1].update(state='pending', task_id='known-task')
    state['batches'][2]['state'] = 'submission_unknown'
    mineru._save(root/'manifest.json', state)
    monkeypatch.setattr(mineru, 'settings', SimpleNamespace(upload_path=tmp_path,
        mineru_base_url='https://mineru.net'))

    class RecoveryResources(Resources):
        def __init__(self):
            super().__init__()
            self.adopted = []

        async def adopt_remote_batch(self, owner):
            self.adopted.append(owner)

    resources, submissions, queries = RecoveryResources(), [], []
    async def local(operation, source, **kwargs):
        if operation == 'inspect':
            return paper
        return json.loads((root/'manifest.json').read_text(encoding='utf-8'))
    monkeypatch.setattr(pdf_process, 'run_pdf', local)

    async def handle(request):
        if request.method == 'POST':
            assert resources.adopted == ['upload:legacy:1', 'upload:legacy:2']
            submissions.append(json.loads(request.content)['file_name'])
            return httpx.Response(403)
        if '/parse/' in request.url.path:
            assert resources.adopted == ['upload:legacy:1', 'upload:legacy:2']
            assert request.url.path.endswith('/known-task')
            queries.append(request.url.path)
            return httpx.Response(200, json={'code':0, 'data':{'state':'done',
                'markdown_url':'https://mineru.net/out.md'}})
        return httpx.Response(200, text='Known result')
    original = httpx.AsyncClient
    monkeypatch.setattr(mineru.httpx, 'AsyncClient', lambda **kwargs: original(
        transport=httpx.MockTransport(handle), **kwargs))
    store = Store()
    with pytest.raises(ValueError, match='outcome unknown'):
        await mineru.parse_document(path, upload_id='upload', resources=resources,
            batch_store=store, limits=limits)
    assert resources.adopted == ['upload:legacy:1', 'upload:legacy:2']
    assert submissions == []
    assert len(queries) == 1
    assert store.saved[1]['state'] == 'done'

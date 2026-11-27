"""Shared deterministic PDFs and HTTP fixtures for ingestion before/after tests."""
import asyncio
import hashlib
import json
import os
import random
import time
from pathlib import Path

import fitz
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse

app = FastAPI()
root = Path('/ab')
tasks, events = {}, []
delay = float(os.environ.get('AB_REMOTE_DELAY', '30'))
origin = time.monotonic()
peak = 0


def prepare():
    folder = root / 'samples'
    folder.mkdir(exist_ok=True)
    manifest = folder / 'manifest.json'
    if manifest.exists():
        for item in json.loads(manifest.read_text()):
            assert hashlib.sha256((folder/item['name']).read_bytes()).hexdigest() == item['sha256']
        return
    values = []
    for number in range(2):
        path = folder / f'source-{number}.pdf'
        generator = random.Random(20261105 + number)
        with fitz.open() as document:
            for page_number in range(80):
                page = document.new_page()
                page.insert_text((40, 40), f'AB source {number} page {page_number + 1:03d}')
                pixmap = fitz.Pixmap(fitz.csRGB, 256, 256, generator.randbytes(256*256*3), False)
                page.insert_image(fitz.Rect(40, 80, 296, 336), pixmap=pixmap)
            document.set_metadata({'title':f'AB retrieval source {number}'})
            document.save(path, garbage=4, deflate=True)
        values.append({'name':path.name, 'pages':80, 'bytes':path.stat().st_size,
            'sha256':hashlib.sha256(path.read_bytes()).hexdigest()})
    manifest.write_text(json.dumps(values, indent=2))


def event(kind, task):
    global peak
    active = sum(value.get('state') != 'done' for value in tasks.values())
    peak = max(peak, active)
    events.append({'kind':kind, 'task_id':task, 'at_seconds':round(time.monotonic()-origin, 3),
        'active_remote':active})


@app.post('/api/v1/agent/parse/file')
async def submit(request: Request):
    params = await request.json()
    task = f'task-{len(tasks):04d}'
    tasks[task] = {'state':'waiting-file', 'parameters':params}
    event('submit', task)
    return {'code':0, 'data':{'task_id':task, 'file_url':f'https://mineru.net/input/{task}'}}


@app.put('/input/{task}')
async def upload(task: str, request: Request):
    content = await request.body()
    assert len(content) <= 10_000_000
    with fitz.open(stream=content, filetype='pdf') as document:
        assert 0 < len(document) <= 20
        labels = [page.get_text().strip() for page in document]
    tasks[task].update(state='running', ready_at=time.monotonic()+delay, labels=labels,
        uploaded_bytes=len(content))
    event('upload', task)
    return {}


@app.get('/api/v1/agent/parse/{task}')
async def poll(task: str):
    value = tasks[task]
    if value['state'] == 'running' and time.monotonic() >= value['ready_at']:
        value['state'] = 'done'
        event('done', task)
    result = {'state':value['state']}
    if value['state'] == 'done':
        result['markdown_url'] = f'https://mineru.net/output/{task}.md'
    return {'code':0, 'data':result}


@app.get('/output/{task}.md', response_class=PlainTextResponse)
async def markdown(task: str):
    value = tasks[task]
    assert value['state'] == 'done'
    source = '\n\n'.join(value['labels'])
    return '# Method\n\nNeural retrieval combines dense and sparse evidence.\n\n' + source + (
        '\n\n# Results\n\nThe controlled fixture preserves all source page labels.\n')


@app.post('/v1/chat/completions')
async def chat(body: dict):
    await asyncio.sleep(.02)
    content = {'context_prefix':'This section describes the synthetic retrieval concurrency fixture.',
        'directions':['information retrieval'], 'method_candidates':[],
        'proposed_methods':[], 'compared_methods':[]}
    return {'id':'fixture', 'object':'chat.completion', 'created':int(time.time()),
        'model':body['model'], 'choices':[{'index':0, 'finish_reason':'stop',
            'message':{'role':'assistant', 'content':json.dumps(content)}}],
        'usage':{'prompt_tokens':1, 'completion_tokens':1, 'total_tokens':2}}


@app.get('/fixture/evidence')
async def evidence():
    return {'delay_seconds':delay, 'peak_remote':peak, 'events':events,
        'tasks':tasks, 'samples':json.loads((root/'samples/manifest.json').read_text())}


if __name__ == '__main__':
    prepare()
    uvicorn.run(app, host='0.0.0.0', port=9000, access_log=False)

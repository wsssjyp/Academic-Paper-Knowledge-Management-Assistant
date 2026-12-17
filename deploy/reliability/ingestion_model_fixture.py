"""Deterministic OpenAI-compatible chat fixture; never calls an external model."""
import asyncio
import json
import time

import uvicorn
from fastapi import FastAPI

app = FastAPI()


@app.post('/v1/chat/completions')
async def completion(body: dict):
    await asyncio.sleep(.02)
    content = {'context_prefix':'This section describes the synthetic retrieval concurrency fixture.',
        'directions':['information retrieval'], 'method_candidates':[],
        'proposed_methods':[], 'compared_methods':[]}
    return {'id':'fixture-completion', 'object':'chat.completion', 'created':int(time.time()),
        'model':body['model'], 'choices':[{'index':0, 'finish_reason':'stop',
            'message':{'role':'assistant', 'content':json.dumps(content)}}],
        'usage':{'prompt_tokens':1, 'completion_tokens':1, 'total_tokens':2}}


if __name__ == '__main__':
    uvicorn.run(app, host='0.0.0.0', port=9000, access_log=False)

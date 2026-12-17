"""Local OpenAI-compatible embedding fixture; no external requests."""

import asyncio

import uvicorn
from fastapi import FastAPI

app = FastAPI()


@app.post("/v1/embeddings")
async def embeddings(body: dict):
    await asyncio.sleep(0.02)
    return {
        "object": "list",
        "model": body["model"],
        "data": [
            {"object": "embedding", "index": index, "embedding": [1.0, 0.5, 0.25]}
            for index, _ in enumerate(body["input"])
        ],
        "usage": {"prompt_tokens": 1, "total_tokens": 1},
    }


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=9000, access_log=False)

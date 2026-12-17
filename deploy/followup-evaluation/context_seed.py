"""Explicit synthetic historical fixture in the dedicated evaluation database."""
import asyncio
import json
import sys
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage


async def main():
    from app.config import settings
    assert "followup_acceptance" in settings.postgres_url
    from app.db import session_scope, close_db
    from app.repositories.conversation import conversation_repository
    from app.agent.service import agent_service
    user_id, thread_id = sys.argv[1:]
    async with session_scope() as session:
        thread = await conversation_repository.get_thread(session, thread_id, user_id=user_id)
        assert thread is not None and not thread.active_run_id
    await agent_service.initialize()
    runtime = agent_service.runtime
    messages = []
    for i in range(8):
        run_id = str(uuid4())
        messages += [HumanMessage(id=run_id + ":user", content=(
            "本项目论文要求显存不超过8GB，随机种子固定42。请整理第" + str(i + 1) + "轮论文研究进展。"),
            additional_kwargs={"run_id": run_id}),
            AIMessage(id=run_id + ":answer", content=("这是合成历史夹具，用于检验上下文预算和来源回读，不能视为真实论文结论。"
                "本轮已梳理实验设计、对照条件和待补材料；未执行训练、未确认统计显著性。" * 90),
                additional_kwargs={"run_id": run_id})]
    config = runtime._config(thread_id)
    await runtime.graph.aupdate_state(config, {"messages": messages,
        "thread_data": {"user_id": user_id, "thread_id": thread_id}, "control": {},
        "memory": {}, "context_state": {}}, as_node="finalize")
    print(json.dumps({"synthetic_fixture": True, "message_count": len(messages),
        "content_chars": sum(len(m.content) for m in messages)}))
    await agent_service.close()
    await close_db()


asyncio.run(main())

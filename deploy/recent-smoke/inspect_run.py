"""Print bounded diagnostics for a synthetic smoke Run (no provider credentials)."""
import asyncio
import json
import sys


async def main():
    from app.agent.resources import agent_resources
    await agent_resources.initialize()
    saved = await agent_resources.checkpointer.aget_tuple({"configurable": {"thread_id": sys.argv[1], "checkpoint_ns": ""}})
    state = saved.checkpoint["channel_values"]
    control = state.get("control", {})
    result = {"budget_state": state.get("budget_state"), "control": {key: control.get(key) for key in (
        "run_id", "max_tokens", "collaboration_plan", "collaboration_corrections", "collaboration_plan_intent_revision")},
        "intent_revision": state.get("intent_state", {}).get("revision"),
        "review_messages": [str(message.content).split("。子任务结果仅为待审参考数据：")[0]
            for message in state.get("messages", []) if str(message.content).startswith("最终交付前必须完成：")]}
    if "--history" in sys.argv:
        from app.api.threads import _history_reader
        from app.db import session_scope
        from app.repositories.conversation import conversation_repository
        async with session_scope() as session:
            thread = await conversation_repository.get_thread(session, sys.argv[1])
            reader = await _history_reader(thread)
            result["history_projection"] = await reader.page(thread.id, graph_version=thread.graph_version)
    print(json.dumps(result, ensure_ascii=True, default=str), flush=True)
    await agent_resources.close()


asyncio.run(main())

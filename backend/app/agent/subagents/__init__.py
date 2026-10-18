"""Subagent execution and delegation."""

__all__ = ["SubagentExecutor", "register_subagent_tool"]


def __getattr__(name):
    # Runtime consumes role contracts without eagerly importing its executor.
    if name in __all__:
        from app.agent.subagents import executor
        return getattr(executor, name)
    raise AttributeError(name)

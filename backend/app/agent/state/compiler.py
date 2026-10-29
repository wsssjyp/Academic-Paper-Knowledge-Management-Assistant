"""Validate declarative graphs and bind implementations without routing policy."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from functools import partial
from typing import Any

from langgraph.graph import StateGraph

from . import definitions
from .types import AgentState, GraphDefinition, RouteFacts


def validate_definition(definition: GraphDefinition, handlers: Mapping[str, Callable]) -> None:
    nodes = definition.nodes
    if len(nodes) != len(set(nodes)) or not all(isinstance(node, str) and node for node in nodes):
        raise ValueError("Missing or duplicate node identifiers")
    if {definitions.START_NODE, definitions.END_NODE} & set(nodes):
        raise ValueError("Reserved node identifier")
    if set(handlers) != set(nodes) or not all(callable(handler) for handler in handlers.values()):
        raise ValueError("Missing handler or illegal handler binding")
    known = {*nodes, definitions.START_NODE, definitions.END_NODE}
    edges = definition.edges
    if len(set(edges)) != len(edges):
        raise ValueError("Duplicate graph edge")
    adjacency: dict[str, set[str]] = {node: set() for node in known}
    conditional_sources: set[str] = set()
    for conditional in definition.conditional_edges:
        if conditional.source not in nodes:
            raise ValueError("Conditional source must be a declared node")
        if conditional.source in conditional_sources or not conditional.targets:
            raise ValueError("Duplicate or empty conditional definition")
        if len(set(conditional.targets)) != len(conditional.targets):
            raise ValueError("Duplicate conditional target")
        conditional_sources.add(conditional.source)
        edges = (*edges, *((conditional.source, target) for target in conditional.targets))
    for source, target in edges:
        if source not in known or target not in known:
            raise ValueError("Undeclared graph target or source")
        if source == definitions.END_NODE or target == definitions.START_NODE:
            raise ValueError("Illegal START/END binding")
        adjacency[source].add(target)
    if any(source in conditional_sources for source, _ in definition.edges):
        raise ValueError("Node cannot bind fixed and conditional outgoing edges")
    reached, pending = set(), [definitions.START_NODE]
    while pending:
        node = pending.pop()
        if node not in reached:
            reached.add(node)
            pending.extend(adjacency[node] - reached)
    if known - reached:
        raise ValueError("Unreachable graph nodes")
    reverse: dict[str, set[str]] = {node: set() for node in known}
    for source, targets in adjacency.items():
        for target in targets:
            reverse[target].add(source)
    reached, pending = set(), [definitions.END_NODE]
    while pending:
        node = pending.pop()
        if node not in reached:
            reached.add(node)
            pending.extend(reverse[node] - reached)
    if known - reached:
        raise ValueError("Graph nodes cannot reach END")


def bind_middleware(definition: GraphDefinition, middleware: Mapping[str, Any] | Sequence[Any]) -> dict[str, Any]:
    if isinstance(middleware, Mapping):
        bindings = dict(middleware)
    else:
        names = tuple(item.name for item in middleware)
        if names != definition.middleware:
            raise ValueError("Middleware order must match centralized graph definition")
        bindings = {item.name: item for item in middleware}
    if set(bindings) != set(definition.middleware):
        raise ValueError("Missing or undeclared Middleware binding")
    for name, item in bindings.items():
        if item.name != name or not callable(item.before_agent) or not callable(item.after_agent):
            raise ValueError("Illegal Middleware handler binding")
    return bindings


def compile_agent_graph(*, kind: str, handlers: Mapping[str, Callable], middleware: Mapping[str, Any] | Sequence[Any],
                        facts: Callable[[AgentState], RouteFacts], before: Callable, after: Callable,
                        checkpointer: Any = None, store: Any = None):
    if kind not in definitions.GRAPH_DEFINITIONS:
        raise ValueError("Unknown graph configuration")
    definition = definitions.GRAPH_DEFINITIONS[kind]
    bindings = bind_middleware(definition, middleware)
    all_handlers = dict(handlers)
    for name in definition.middleware:
        all_handlers[f"before_{name}"] = partial(before, bindings[name])
        all_handlers[f"after_{name}"] = partial(after, bindings[name])
    validate_definition(definition, all_handlers)
    builder = StateGraph(AgentState)
    for name in definition.nodes:
        builder.add_node(name, all_handlers[name])
    for source, target in definition.edges:
        builder.add_edge(source, target)
    def route(state: AgentState) -> str:
        return definitions.route_after_agent(facts(state))
    for edge in definition.conditional_edges:
        builder.add_conditional_edges(edge.source, definitions.route_context if edge.source == "agent" else route,
            {target: target for target in edge.targets})
    return builder.compile(checkpointer=checkpointer, store=store, name=f"paper-assistant-{kind}")


def compile_history_graph(*, schema: Any, names: Sequence[str], handler: Callable, checkpointer: Any):
    definition = definitions.history_definition(tuple(names))
    handlers = {name: handler for name in names}
    validate_definition(definition, handlers)
    builder = StateGraph(schema)
    for name in definition.nodes:
        builder.add_node(name, handlers[name])
    for source, target in definition.edges:
        builder.add_edge(source, target)
    return builder.compile(checkpointer=checkpointer)

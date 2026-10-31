import type { Message, RunEvent } from "./types";

const runId = (message: Message) => typeof message.metadata?.run_id === "string" ? message.metadata.run_id : "";
const isHuman = (message: Message) => ["human", "user"].includes(message.role);

/** Reconcile checkpoint messages and event history before choosing a render location. */
export function researchProcessGroups(messages: Message[], events: RunEvent[], history: Record<string, RunEvent[]>) {
  const groups = new Map<string, { events: RunEvent[]; messages: Message[] }>();
  const messageRuns = new Map<string, string>();
  const callRuns = new Map<string, Set<string>>();
  const rememberCall = (id: string, run: string) => {
    if (!id || !run) return;
    if (!callRuns.has(id)) callRuns.set(id, new Set());
    callRuns.get(id)!.add(run);
  };
  for (const event of [...Object.values(history).flat(), ...events]) {
    if (typeof event.payload.tool_call_id === "string") rememberCall(event.payload.tool_call_id, event.run_id);
    if (Array.isArray(event.payload.tool_calls)) {
      for (const call of event.payload.tool_calls) if (call && typeof call.id === "string") rememberCall(call.id, event.run_id);
    }
  }
  for (const message of messages) {
    const id = runId(message);
    if (id) messageRuns.set(message.id, id);
    for (const call of message.tool_calls ?? []) rememberCall(call.id, id);
    if (message.tool_call_id) rememberCall(message.tool_call_id, id);
  }
  // Missing metadata is common on intermediate checkpoint messages. Call IDs
  // are stronger evidence than adjacency; never guess when an ID is ambiguous.
  for (const message of messages) {
    if (messageRuns.has(message.id)) continue;
    const ids = message.tool_call_id ? [message.tool_call_id] : (message.tool_calls ?? []).map((call) => call.id);
    const candidates = new Set(ids.flatMap((id) => [...(callRuns.get(id) ?? [])]));
    if (candidates.size === 1) messageRuns.set(message.id, [...candidates][0]);
  }
  const group = (id: string) => {
    if (!groups.has(id)) groups.set(id, { events: [...(history[id] ?? [])], messages: [] });
    return groups.get(id)!;
  };
  // Scope legacy history to its user turn, rather than creating one extra
  // process card for all unidentified tool messages at the end of the chat.
  let turn: Message[] = [];
  const flush = () => {
    if (!turn.length) return;
    const candidates = new Set(turn.filter((message) => !isHuman(message)).map((message) => messageRuns.get(message.id)).filter((id): id is string => !!id));
    const fallback = candidates.size === 1 ? [...candidates][0] : `legacy:${turn[0].id}`;
    for (const message of turn) {
      if (isHuman(message)) continue;
      const id = messageRuns.get(message.id) || fallback;
      messageRuns.set(message.id, id);
      if (message.role === "tool" || message.tool_calls?.length) group(id).messages.push(message);
      else if (runId(message)) group(id);
    }
    turn = [];
  };
  for (const message of messages) {
    if (isHuman(message)) flush();
    turn.push(message);
  }
  flush();
  for (const event of events) group(event.run_id).events.push(event);
  const anchors = new Map<string, string>();
  for (const message of messages) {
    const id = messageRuns.get(message.id);
    if (id && !isHuman(message) && ["assistant", "ai"].includes(message.role) && !message.tool_calls?.length && (message.answer || message.content?.length) && !anchors.has(id)) anchors.set(id, message.id);
  }
  return { groups, anchors, messageRuns };
}

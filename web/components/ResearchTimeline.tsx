"use client";

import Link from "next/link";
import type { Message, RunEvent } from "@/lib/types";

type Resource = { id?: string; title?: string; path?: string; kind?: string };
type Entry = { key: string; tool: string; action: string; status: string; resources: Resource[]; count?: number; duration?: number; args: Record<string, unknown>; environment?: string };
const object = (value: unknown): Record<string, unknown> => value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
const str = (value: unknown) => typeof value === "string" ? value : "";

function businessAction(tool: string): string {
  if (/search|retriev/.test(tool)) return "retrieve";
  if (/compile/.test(tool)) return "compile";
  if (/candidate|write/.test(tool)) return "candidate";
  if (/read|paper_detail/.test(tool)) return "read";
  return "tool";
}

export function timelineEntries(events: RunEvent[], messages: Message[] = []): Entry[] {
  const calls = new Map<string, Entry>();
  const seen = new Set<string>();
  for (const event of [...events].sort((a, b) => a.seq - b.seq)) {
    const eventId = `${event.run_id}:${event.seq}`;
    if (seen.has(eventId) || !(event.type.startsWith("tool.") || event.type.startsWith("workspace.compile") || event.type.startsWith("sandbox.") || event.type.startsWith("subtask.") || event.type === "workspace.candidate.created")) continue;
    seen.add(eventId);
    const payload = event.payload;
    const tool = str(payload.tool_name) || str(payload.tool) || str(payload.name) || (event.type.startsWith("sandbox.") ? "执行环境" : event.type.startsWith("subtask.") ? "异步子任务" : "研究工具");
    // Old events without IDs remain separate: matching names alone would merge distinct calls.
    const key = `${event.run_id}:${str(payload.tool_call_id) || str(payload.compilation_id) || str(payload.subtask_id) || (event.type.startsWith("workspace.compile") ? "workspace.compile" : `event:${event.seq}`)}`;
    const previous = calls.get(key);
    const output = object(payload.output);
    const rawResources = payload.resources ?? output.resources;
    const resources = (Array.isArray(rawResources) && rawResources.length) ? rawResources.map(object).map((resource) => ({ id: str(resource.id) || str(resource.paper_id), title: str(resource.title), path: str(resource.path), kind: str(resource.kind) })) : previous?.resources ?? [];
    const status = str(payload.status) || event.status || event.type.split(".").at(-1) || "started";
    const count = payload.result_count ?? output.result_count;
    const environment = [payload.logical_sandbox_id ?? payload.logical_id, typeof payload.generation === "number" ? `generation ${payload.generation}` : undefined, payload.task_group_id, payload.subtask_id].filter((value) => typeof value === "string").join(" · ");
    calls.set(key, { key, tool, action: str(payload.action) || str(payload.business_action) || previous?.action || (event.type.startsWith("workspace.compile") ? "compile" : businessAction(tool)), status, resources, count: typeof count === "number" ? count : previous?.count, duration: typeof payload.duration_ms === "number" ? payload.duration_ms : previous?.duration, args: object(payload.arguments ?? previous?.args), environment: environment || previous?.environment });
  }
  // Checkpoint-only legacy history can identify a call, but does not expose its full result.
  for (const message of messages) {
    for (const call of message.tool_calls ?? []) {
      if ([...calls.keys()].some((key) => key.endsWith(`:${call.id}`))) continue;
      const result = messages.find((item) => item.tool_call_id === call.id);
      calls.set(`history:${call.id}`, { key: `history:${call.id}`, tool: call.name, action: businessAction(call.name), status: result ? (result.status === "error" ? "error" : "finished") : "started", resources: [], args: call.args });
    }
  }
  return [...calls.values()];
}

function label(entry: Entry): string {
  if (/unknown|indeterminate/.test(entry.status)) return `${entry.tool} · 结果未知，等待协调恢复`;
  if (/queued|waiting/.test(entry.status)) return `${entry.tool} · 排队中`;
  if (/recovering/.test(entry.status)) return `${entry.tool} · 正在恢复`;
  const failed = /error|failed/.test(entry.status);
  const cancelled = /cancel/.test(entry.status);
  const complete = /ok|success|finished|completed|cache_hit|cached/.test(entry.status);
  const title = entry.resources.find((resource) => resource.title)?.title;
  const path = entry.resources.find((resource) => resource.path)?.path;
  if (cancelled) return `${entry.action === "compile" ? "编译" : "研究操作"}已取消`;
  if (failed) return entry.action === "compile" ? "编译失败" : "研究操作失败";
  if (["retrieve", "search"].includes(entry.action)) return complete ? typeof entry.count === "number" ? `找到 ${entry.count} 篇相关论文` : "论文库检索完成" : "正在检索论文库";
  if (entry.action === "read") return `${complete ? "已阅读" : "正在阅读"}${title ? `《${title}》` : "研究资料"}`;
  if (entry.action === "candidate") return complete ? `候选修改已生成${path ? `：${path}` : ""}` : "正在生成候选修改";
  if (entry.action === "compile") return complete ? "PDF 已生成" : "正在编译论文";
  return `${entry.tool} · ${complete ? "已完成" : "处理中"}`;
}

export default function ResearchTimeline({ events, messages = [] }: { events: RunEvent[]; messages?: Message[] }) {
  const entries = timelineEntries(events, messages);
  if (!entries.length) return null;
  return <section aria-label="研究时间线" className="my-3 rounded-xl border border-slate-100 bg-slate-50 p-3 text-xs text-slate-600"><h3 className="mb-2 font-medium text-slate-700">研究过程</h3><ol className="space-y-2 border-l border-teal-200 pl-3">{entries.map((entry) => <li key={entry.key}>
    <p>{label(entry)}{/cache_hit|cached/.test(entry.status) ? " · 缓存命中" : ""}{entry.duration !== undefined ? ` · ${(entry.duration / 1000).toFixed(1)} 秒` : ""}</p>
    <details className="mt-1"><summary className="cursor-pointer text-slate-400">工具详情</summary><p className="mt-1 break-all">{entry.tool}</p>
      {entry.environment && <p className="break-all">{entry.environment}</p>}
      {Object.entries(entry.args).filter(([name, value]) => ["query", "paper_id", "target_path", "path", "main_file", "top_k"].includes(name) && ["string", "number"].includes(typeof value)).map(([name, value]) => <p key={name} className="break-all">{name}: {String(value).slice(0, 240)}</p>)}
      {!!entry.resources.length && <ul className="mt-1 space-y-1">{entry.resources.map((resource, index) => <li key={`${resource.id}:${index}`}>{resource.id && resource.title && (!resource.kind || resource.kind === "paper") ? <Link className="text-teal-800 underline" href={`/library/${encodeURIComponent(resource.id)}`}>{resource.title}</Link> : resource.title || resource.path || resource.id || "研究资源"}</li>)}</ul>}
    </details>
  </li>)}</ol></section>;
}

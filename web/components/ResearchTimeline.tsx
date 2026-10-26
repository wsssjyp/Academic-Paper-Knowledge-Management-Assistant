"use client";

import Link from "next/link";
import { api } from "@/lib/api";
import Markdown from "./Markdown";
import type { Message, RunEvent } from "@/lib/types";

type Resource = { id?: string; title?: string; path?: string; kind?: string };
type Entry = { key: string; tool: string; action: string; status: string; resources: Resource[]; count?: number; duration?: number; args: Record<string, unknown>; environment?: string; summary?: string; log?: string; error?: string; time?: string; role?: string; subtaskId?: string; goal?: string; review?: { status: string; reason: string; round: number }; skills?: string[] };
const object = (value: unknown): Record<string, unknown> => value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
const str = (value: unknown) => typeof value === "string" ? value : "";
const roleNames: Record<string, string> = { researcher: "资料 Agent", writer: "写作 Agent", experimenter: "实验 Agent" };
const roleName = (role?: string) => roleNames[role ?? ""] || "子 Agent";
const reviewNames: Record<string, string> = { pending: "待审核", accepted: "审核通过", revision_requested: "退回修改", blocked: "审核阻塞" };
const reviewName = (status: string) => reviewNames[status] || status;

function businessAction(tool: string): string {
  if (tool === "plan_research_task") return "planning";
  if (tool === "request_additional_info") return "clarify";
  if (tool === "request_workspace_task") return "authorize";
  if (tool === "sandbox_execute") return "execute";
  if (/(^|_)(search|retrieve|retrieval)(_|$)/.test(tool)) return "retrieve";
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
    if (seen.has(eventId)) continue;
    seen.add(eventId);
    const payload = event.payload;
    const subtaskId = str(payload.subtask_id);
    const childEvent = Boolean(subtaskId || roleNames[str(payload.role)]);
    // Child messages and tool output can contain unreviewed draft text. Only
    // expose their attribution and structured task metadata in the timeline.
    if (event.type === "model.message" && childEvent) continue;
    if (event.type.startsWith("subtask.")) {
      const id = subtaskId || str(payload.id);
      const key = `${event.run_id}:subtask:${id || `event:${event.seq}`}`;
      const previous = calls.get(key);
      const handoff = object(object(payload.result).handoff);
      const review = object(payload.review);
      const deliverables = Array.isArray(handoff.deliverables) ? handoff.deliverables.map(object).map((item) => ({ title: str(item.title), path: str(item.path), kind: str(item.kind) })) : previous?.resources ?? [];
      calls.set(key, { key, tool: "异步子任务", action: "subtask", status: str(payload.status) || event.status || previous?.status || "queued", resources: deliverables, args: {}, role: str(payload.role) || previous?.role, subtaskId: id, goal: str(payload.goal) || previous?.goal,
        review: Object.keys(review).length ? { status: str(review.status), reason: str(review.reason).slice(0, 1000), round: typeof review.round === "number" ? review.round : 0 } : previous?.review,
        skills: Array.isArray(payload.skill_versions) ? payload.skill_versions.map(object).map((skill) => `${str(skill.name)}@${str(skill.version)}`) : previous?.skills, time: previous?.time || event.created_at });
      continue;
    }
    // Content accompanying calls is a public action summary. Never read provider
    // reasoning fields, and never put final answers into the process timeline.
    if (event.type === "model.message" && Array.isArray(payload.tool_calls) && payload.tool_calls.length) {
      let summary = str(payload.content).trim();
      if (summary.startsWith("{")) { try { summary = str(object(JSON.parse(summary)).summary); } catch { summary = ""; } }
      if (summary && !summary.startsWith("{") && !summary.startsWith("```json")) calls.set(eventId, { key: eventId, tool: "行动说明", action: "plan", status: "completed", args: {}, resources: [], summary: summary.slice(0, 2000), time: event.created_at });
      continue;
    }
    if (!(event.type.startsWith("tool.") || event.type.startsWith("workspace.compile") || event.type.startsWith("sandbox.") || event.type.startsWith("subtask.") || event.type === "workspace.candidate.created")) continue;
    const tool = str(payload.tool_name) || str(payload.tool) || str(payload.name) || (event.type.startsWith("sandbox.") ? "执行环境" : event.type.startsWith("subtask.") ? "异步子任务" : "研究工具");
    // Old events without IDs remain separate: matching names alone would merge distinct calls.
    const preparation = /^sandbox\.(preparing|queued|ready)$/.test(event.type);
    const key = `${event.run_id}:${str(payload.subtask_id)}:${str(payload.tool_call_id) || str(payload.compilation_id) || (preparation ? "environment:prepare" : event.type.startsWith("workspace.compile") ? "workspace.compile" : `event:${event.seq}`)}`;
    const previous = calls.get(key);
    const output = object(payload.output);
    const rawResources = payload.resources ?? output.resources;
    const resources = (Array.isArray(rawResources) && rawResources.length) ? rawResources.map(object).map((resource) => ({ id: str(resource.id) || str(resource.paper_id), title: str(resource.title), path: str(resource.path), kind: str(resource.kind) })) : previous?.resources ?? [];
    const compile = object(output.compile);
    const status = "exit_code" in compile ? compile.exit_code === 0 ? "completed" : compile.exit_code === null ? "unknown" : "failed" : str(payload.status) || event.status || event.type.split(".").at(-1) || "started";
    const count = payload.result_count ?? output.result_count;
    const environment = [payload.logical_sandbox_id ?? payload.logical_id, typeof payload.generation === "number" ? `generation ${payload.generation}` : undefined, payload.task_group_id, payload.subtask_id].filter((value) => typeof value === "string").join(" · ");
    const artifacts: Resource[] = Array.isArray(output.artifacts) ? output.artifacts.map(object).map((item) => ({ id: str(item.artifact_id) || str(item.id), title: str(item.name), kind: "artifact" })) : [];
    calls.set(key, { key, tool, action: str(payload.action) || str(payload.business_action) || previous?.action || (preparation ? "environment" : event.type.startsWith("workspace.compile") ? "compile" : businessAction(tool)), status, resources: [...new Map([...resources, ...artifacts].map((item) => [`${item.kind}:${item.id}:${item.path}`, item])).values()], count: typeof count === "number" ? count : previous?.count, duration: typeof payload.duration_ms === "number" ? payload.duration_ms : previous?.duration, args: { ...previous?.args, ...object(payload.arguments) }, environment: environment || previous?.environment,
      summary: childEvent || previous?.subtaskId ? undefined : str(output.summary) || previous?.summary, log: childEvent || previous?.subtaskId ? undefined : str(compile.output) || str(output.output) || previous?.log, error: childEvent || previous?.subtaskId ? undefined : str(payload.error) || previous?.error, time: previous?.time || event.created_at, role: str(payload.role) || previous?.role, subtaskId: subtaskId || previous?.subtaskId });
  }
  // Checkpoint-only legacy history can identify a call, but does not expose its full result.
  for (const message of messages) {
    for (const call of message.tool_calls ?? []) {
      const runId = str(message.metadata?.run_id);
      if ([...calls.keys()].some((key) => (!runId || key.startsWith(`${runId}:`)) && key.endsWith(`:${call.id}`))) continue;
      const result = messages.find((item) => item.tool_call_id === call.id);
      const key = `history:${runId}:${call.id}`;
      calls.set(key, { key, tool: call.name, action: businessAction(call.name), status: result ? (result.status === "error" ? "error" : "finished") : "started", resources: [], args: call.args });
    }
  }
  return [...calls.values()];
}

function label(entry: Entry): string {
  if (entry.action === "subtask") {
    const status = /timed_out|timeout/.test(entry.status) ? "已超时" : /unknown|indeterminate/.test(entry.status) ? "结果未知，等待核对" : /cancel/.test(entry.status) ? "已取消" : /error|failed/.test(entry.status) ? "失败" : /succeeded|completed|finished|success/.test(entry.status) ? "已完成" : /queued|waiting/.test(entry.status) ? "排队中" : "正在执行";
    return `${roleName(entry.role)} · ${status}`;
  }
  if (entry.action === "plan") return "行动说明";
  if (/unknown|indeterminate/.test(entry.status)) return `${entry.tool} · 结果未知，等待协调恢复`;
  if (/queued|waiting/.test(entry.status)) return `${entry.tool} · 排队中`;
  if (/recovering/.test(entry.status)) return `${entry.tool} · 正在恢复`;
  const failed = /error|failed/.test(entry.status);
  const cancelled = /cancel/.test(entry.status);
  const complete = /ok|success|finished|completed|cache_hit|cached|ready/.test(entry.status);
  if (entry.tool === "plan_research_task" || entry.action === "planning") return cancelled ? "研究任务规划已取消" : failed ? "研究任务规划失败" : complete ? "研究任务规划完成" : "正在规划研究任务";
  const title = entry.resources.find((resource) => resource.title)?.title;
  const path = entry.resources.find((resource) => resource.path)?.path;
  if (cancelled) return `${entry.action === "compile" ? "编译" : "研究操作"}已取消`;
  if (failed) return entry.action === "compile" ? "编译失败" : "研究操作失败";
  if (["retrieve", "search"].includes(entry.action)) return complete ? typeof entry.count === "number" ? `找到 ${entry.count} 篇相关论文` : "论文库检索完成" : "正在检索论文库";
  if (entry.action === "read") return `${complete ? "已阅读" : "正在阅读"}${title ? `《${title}》` : "研究资料"}`;
  if (entry.action === "candidate") return complete ? `候选修改已生成${path ? `：${path}` : ""}` : "正在生成候选修改";
  if (entry.action === "compile") return complete ? "PDF 已生成" : "正在编译论文";
  if (entry.action === "clarify") return complete ? "补充信息已收到" : "正在确认任务信息";
  if (entry.action === "authorize") return complete ? "任务范围已确认" : "正在申请任务授权";
  if (entry.action === "environment") return complete ? "执行环境已就绪" : "正在准备执行环境";
  if (entry.action === "execute") return complete ? "离线命令执行完成" : "正在执行离线命令";
  return `${entry.tool} · ${complete ? "已完成" : "处理中"}`;
}

export default function ResearchTimeline({ events, messages = [], projectId }: { events: RunEvent[]; messages?: Message[]; projectId?: string | null }) {
  const entries = timelineEntries(events, messages);
  if (!entries.length) return null;
  const planningOnly = entries.every((entry) => entry.tool === "plan_research_task");
  return <section aria-label="研究时间线" className={planningOnly ? "my-3 border-l border-slate-200 py-1 pl-3 text-xs text-slate-600" : "my-3 rounded-xl border border-slate-200 bg-slate-50 p-4 text-xs text-slate-600"}><h3 className="font-medium text-slate-700">研究过程</h3>{!planningOnly && <p className="mb-3 mt-1 text-xs text-slate-400">行动说明、工具调用与执行结果</p>}<ol className="space-y-4 border-l border-teal-200 pl-3">{entries.map((entry) => <li key={entry.key} data-subtask-id={entry.action === "subtask" ? entry.subtaskId : undefined}>
    <p>{label(entry)}{/cache_hit|cached/.test(entry.status) ? " · 缓存命中" : ""}{entry.duration !== undefined ? ` · ${(entry.duration / 1000).toFixed(1)} 秒` : ""}</p>
    {entry.action !== "subtask" && (entry.subtaskId || roleNames[entry.role ?? ""]) && <p className="text-slate-500">归属：{roleName(entry.role)}{entry.subtaskId ? ` · ${entry.subtaskId}` : ""}</p>}
    {entry.goal && <p className="mt-1 whitespace-pre-wrap">目标：{entry.goal}</p>}
    {entry.review && <p className="mt-1" aria-label="子任务审核">{reviewName(entry.review.status)} · 第 {entry.review.round} 轮{entry.review.reason ? `：${entry.review.reason}` : ""}</p>}
    {entry.action === "subtask" && !!entry.resources.length && <ul aria-label="子任务交付物" className="mt-1 space-y-1">{entry.resources.map((item, index) => <li className="break-all" key={index}>交付物：{item.title || item.kind || "任务产物"}{item.path ? ` · ${item.path}` : ""}</li>)}</ul>}
    {!!entry.skills?.length && <p className="mt-1 text-slate-500">使用技能：{entry.skills.join("、")}</p>}
    {entry.time && <time dateTime={entry.time} className="text-xs text-slate-400">{new Date(entry.time).toLocaleTimeString("zh-CN", { hour12: false })}</time>}
    {entry.summary && <div className="mt-1 text-sm"><Markdown>{entry.summary}</Markdown></div>}
    {entry.error && <p className="mt-1 text-rose-800">{entry.error}</p>}
    {entry.action === "compile" && entry.resources.some((item) => item.kind === "artifact") && <div className="mt-2 flex flex-wrap gap-3">{entry.resources.filter((item) => item.kind === "artifact" && item.id).map((item) => <a className="text-teal-800 underline" key={item.id} href={api.artifactDownloadUrl(item.id!)}>{item.title || "下载产物"}</a>)}{projectId && <Link className="text-teal-800 underline" href={`/draft?project_id=${encodeURIComponent(projectId)}`}>在论文草稿中预览 PDF →</Link>}</div>}
    {entry.action !== "plan" && entry.action !== "subtask" && <details className="mt-1"><summary className="cursor-pointer text-slate-500">工具详情</summary><p className="mt-1 break-all">{entry.tool}</p>
      {entry.environment && <p className="break-all">{entry.environment}</p>}
      {Object.entries(entry.args).filter(([name, value]) => ["query", "paper_id", "target_path", "path", "main_file", "main_path", "command", "task_type", "top_k"].includes(name) && ["string", "number"].includes(typeof value)).map(([name, value]) => <p key={name} className="whitespace-pre-wrap break-all">{name}: {String(value).slice(0, 2000)}</p>)}
      {!!entry.resources.length && <ul className="mt-1 space-y-1">{entry.resources.map((resource, index) => <li key={`${resource.id}:${index}`}>{resource.id && resource.title && (!resource.kind || resource.kind === "paper") ? <Link className="text-teal-800 underline" href={`/library/${encodeURIComponent(resource.id)}`}>{resource.title}</Link> : resource.title || resource.path || resource.id || "研究资源"}</li>)}</ul>}
      {entry.log && <details className="mt-2"><summary className="cursor-pointer">执行日志</summary><pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-slate-900 p-3 text-slate-100">{entry.log.slice(0, 12000)}{entry.log.length > 12000 ? "\n…更多内容见下载日志" : ""}</pre></details>}
    </details>}
  </li>)}</ol></section>;
}

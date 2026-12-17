"use client";

import Link from "next/link";
import { api } from "@/lib/api";
import Markdown from "./Markdown";
import GraphEvidence from "./GraphEvidence";
import type { Message, RunEvent } from "@/lib/types";

type Resource = { id?: string; title?: string; path?: string; kind?: string };
type Entry = { key: string; tool: string; action: string; status: string; recovery?: string; retryAttempt?: number; resources: Resource[]; count?: number; duration?: number; args: Record<string, unknown>; output?: unknown; environment?: string; summary?: string; log?: string; error?: string; time?: string; role?: string; subtaskId?: string; goal?: string; review?: { status: string; reason: string; round: number }; skills?: string[]; intent?: { taskKind: string; actions: string[]; roles: string[]; missingSlots: string[]; questions: string[] } };
const object = (value: unknown): Record<string, unknown> => value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
const str = (value: unknown) => typeof value === "string" ? value : "";
const graphTool = (name: string) => name === "search_chunks" || name === "postgres_graph_query";
const roleNames: Record<string, string> = { researcher: "资料 Agent", writer: "写作 Agent", experimenter: "实验 Agent" };
const roleName = (role?: string) => roleNames[role ?? ""] || "子 Agent";
const reviewNames: Record<string, string> = { pending: "待审核", accepted: "审核通过", revision_requested: "退回修改", blocked: "审核阻塞" };
const reviewName = (status: string) => reviewNames[status] || status;
const taskNames: Record<string, string> = { conversation: "交流答疑", research: "资料研究", writing: "论文写作", experiment: "实验设计", mixed: "综合研究", execution: "工作区操作" };
const intentNames: Record<string, string> = { answer_question: "交流答疑", retrieve_sources: "资料检索", read_sources: "阅读资料", analyze_sources: "资料分析", draft_text: "论文写作", revise_text: "正文修改", design_experiment: "实验设计", interpret_results: "结果解读", workspace_analyze: "离线分析", compile_document: "论文编译", unsupported: "暂不支持" };
const slotNames: Record<string, string> = { source: "来源", sources: "来源", source_refs: "来源", target_path: "目标文件", target_range: "修改范围", query: "检索主题", main_file: "编译目标", main_path: "编译目标", topic: "研究主题" };
const argumentNames: Record<string, string> = { goal: "任务目标", task_kind: "任务类型", required_roles: "协作角色", query: "检索内容", top_k: "检索数量", paper_id: "论文标识", target_path: "目标文件", path: "文件路径", main_file: "入口文件", main_path: "入口文件", command: "执行命令", task_type: "任务类型", steps: "执行步骤", constraints: "任务约束" };

// Only public tool data belongs here, including when it comes from legacy
// checkpoint JSON. Do not expose provider reasoning or credential fields.
function publicData(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(publicData);
  if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).filter(([key]) => !/reasoning|thinking|chain_of_thought|(^|_)(api_key|password|secret|token|authorization|cookie|credentials)(_|$)/i.test(key) && !key.startsWith("__")).map(([key, item]) => [key, publicData(item)]));
  return value;
}
function checkpointOutput(message?: Message): unknown {
  if (!message || typeof message.content !== "string") return undefined;
  try {
    const value = publicData(JSON.parse(message.content));
    const receipt = object(value);
    return "output" in receipt && ("tool_name" in receipt || "status" in receipt) ? receipt.output : value;
  } catch { return message.content; }
}
function hasData(value: unknown): boolean {
  return value !== undefined && value !== null && value !== "" && (typeof value !== "object" || Object.keys(value).length > 0);
}
function durationLabel(duration: number): string {
  if (duration === 0) return "小于 1 毫秒";
  return duration < 1000 ? `${Math.round(duration)} 毫秒` : `${(duration / 1000).toFixed(1)} 秒`;
}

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
  const recoveredActions = new Map<string, Entry>();
  const actionMessages = new Set<string>();
  const declaredArgs = new Map<string, Record<string, unknown>>();
  for (const event of events) {
    if (event.type !== "model.message" || !Array.isArray(event.payload.tool_calls)) continue;
    for (const call of event.payload.tool_calls) {
      const item = object(call);
      if (str(item.id)) declaredArgs.set(`${event.run_id}:${str(item.id)}`, object(publicData(item.args)));
    }
  }
  for (const event of [...events].sort((a, b) => a.seq - b.seq)) {
    if (event.type === "tool.attempt") continue;
    const eventId = `${event.run_id}:${event.seq}`;
    if (seen.has(eventId)) continue;
    seen.add(eventId);
    const payload = event.payload;
    if (["intent.recognized", "intent.clarification_required", "intent.failed"].includes(event.type)) {
      const labels: Record<string, string> = { "intent.recognized": "任务意图已识别", "intent.clarification_required": "任务信息待补充", "intent.failed": "意图识别暂时失败" };
      const revision = typeof payload.revision === "number" ? payload.revision : undefined;
      // Live and historical copies may have different transport sequence IDs.
      const key = revision !== undefined ? `${event.run_id}:intent:${revision}:${event.type}` : `${event.run_id}:intent:${str(payload.event_key) || event.event_key || event.seq}`;
      const actions = Array.isArray(payload.tasks) ? payload.tasks.map(object).map((task) => intentNames[str(task.intent)]).filter(Boolean) : [];
      const roles = Array.isArray(payload.required_roles) ? payload.required_roles.map(str).filter((role) => role in roleNames) : [];
      const missingSlots = Array.isArray(payload.missing_slots) ? payload.missing_slots.map(str).filter(Boolean).map((slot) => slotNames[slot] || "必要任务信息") : [];
      const questions = Array.isArray(payload.questions) ? payload.questions.map(object).map((question) => str(question.question)).filter(Boolean) : [];
      calls.set(key, { key, tool: labels[event.type], action: "intent", status: event.type === "intent.failed" ? "failed" : event.type === "intent.clarification_required" ? "waiting_for_input" : "completed", resources: [], args: {}, summary: event.type === "intent.failed" ? "意图识别服务暂时失败，请重试识别。" : str(payload.message), time: event.created_at, intent: { taskKind: taskNames[str(payload.task_kind)] || "", actions, roles, missingSlots: [...new Set(missingSlots)], questions } });
      continue;
    }
    const subtaskId = str(payload.subtask_id);
    const childEvent = Boolean(subtaskId || roleNames[str(payload.role)]);
    if (["context.loaded", "context.usage", "context.prepared"].includes(event.type)) continue;
    if (event.type.startsWith("context.")) {
      const labels: Record<string, string> = {
        "context.compressed": "上下文已整理", "context.committed": "上下文摘要已保存",
        "context.skipped": "本次无需整理上下文", "context.paused": "上下文整理已暂停",
        "context.recovery": "正在重试上下文整理", "context.read": "已回读历史原文",
        "context.search": "已查找会话历史", "context.branch.excluded": "临时支线已移出主任务输入",
        "context.branch.restored": "支线已重新纳入主任务上下文",
      };
      const reasons: Record<string, string> = { below_threshold: "尚未达到整理水位", below_trigger: "尚未达到整理水位", cooldown: "仍在整理间隔内", insufficient_reduction: "预计减量不足", insufficient_estimated_reduction: "预计减量不足", insufficient_actual_reduction: "摘要减量不足，已保留原文", no_candidates: "没有适合整理的完整历史轮次", no_complete_old_turns: "没有适合整理的完整历史轮次", "无需整理": "无需整理", summary_model_unavailable: "摘要服务暂不可用" };
      const reason = str(payload.reason);
      calls.set(eventId, { key: eventId, tool: labels[event.type] ?? "上下文更新", action: "context", status: str(payload.status) || event.status || "completed", resources: [], args: {}, summary: str(payload.message) || (reasons[reason] ?? (reason ? "本次整理未完成，原始历史已保留" : "")), output: publicData(payload), time: event.created_at });
      continue;
    }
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
      if (summary && !summary.startsWith("{") && !summary.startsWith("```json")) calls.set(eventId, { key: eventId, tool: "行动说明", action: "plan", status: "completed", args: {}, resources: [], summary, time: event.created_at });
      continue;
    }
    if (!(event.type.startsWith("tool.") || event.type.startsWith("workspace.compile") || event.type.startsWith("sandbox.") || event.type.startsWith("subtask.") || event.type === "workspace.candidate.created")) continue;
    // Old events without IDs remain separate: matching names alone would merge distinct calls.
    const preparation = /^sandbox\.(preparing|queued|ready)$/.test(event.type);
    const key = `${event.run_id}:${str(payload.subtask_id)}:${str(payload.tool_call_id) || str(payload.compilation_id) || (preparation ? "environment:prepare" : event.type.startsWith("workspace.compile") ? "workspace.compile" : `event:${event.seq}`)}`;
    const previous = calls.get(key);
    const tool = str(payload.tool_name) || str(payload.tool) || str(payload.name) || previous?.tool || (event.type.startsWith("sandbox.") ? "执行环境" : "研究工具");
    const rawOutput = publicData(payload.output);
    const output = object(rawOutput);
    const rawResources = payload.resources ?? output.resources;
    const resources = (Array.isArray(rawResources) && rawResources.length) ? rawResources.map(object).map((resource) => ({ id: str(resource.id) || str(resource.paper_id), title: str(resource.title), path: str(resource.path), kind: str(resource.kind) })) : previous?.resources ?? [];
    const compile = object(output.compile);
    const status = "exit_code" in compile ? compile.exit_code === 0 ? "completed" : compile.exit_code === null ? "unknown" : "failed" : str(payload.status) || event.status || event.type.split(".").at(-1) || "started";
    const recovery = /ok|success|finished|completed/.test(status) ? undefined : str(object(payload.error_detail).next_action) || previous?.recovery;
    const count = payload.result_count ?? output.result_count;
    const environment = [payload.logical_sandbox_id ?? payload.logical_id, typeof payload.generation === "number" ? `generation ${payload.generation}` : undefined, payload.task_group_id, payload.subtask_id].filter((value) => typeof value === "string").join(" · ");
    const artifacts: Resource[] = Array.isArray(output.artifacts) ? output.artifacts.map(object).map((item) => ({ id: str(item.artifact_id) || str(item.id), title: str(item.name), kind: "artifact" })) : [];
    calls.set(key, { key, tool, action: str(payload.action) || str(payload.business_action) || previous?.action || (preparation ? "environment" : event.type.startsWith("workspace.compile") ? "compile" : businessAction(tool)), status, recovery, retryAttempt: typeof payload.attempt === "number" ? payload.attempt : previous?.retryAttempt, resources: [...new Map([...resources, ...artifacts].map((item) => [`${item.kind}:${item.id}:${item.path}:${item.title}`, item])).values()], count: typeof count === "number" ? count : previous?.count, duration: typeof payload.duration_ms === "number" ? payload.duration_ms : previous?.duration, args: childEvent || previous?.subtaskId ? {} : object(publicData({ ...declaredArgs.get(`${event.run_id}:${str(payload.tool_call_id)}`), ...previous?.args, ...object(payload.arguments) })), output: childEvent || previous?.subtaskId ? undefined : hasData(rawOutput) ? rawOutput : previous?.output, environment: environment || previous?.environment,
      summary: childEvent || previous?.subtaskId ? undefined : str(output.summary) || previous?.summary, log: childEvent || previous?.subtaskId ? undefined : str(compile.output) || str(output.output) || previous?.log, error: childEvent || previous?.subtaskId ? undefined : str(payload.error) || previous?.error, time: previous?.time || event.created_at, role: str(payload.role) || previous?.role, subtaskId: subtaskId || previous?.subtaskId });
  }
  // Reconcile checkpoint data into the same call, filling gaps in older events.
  for (const message of messages) {
    for (const call of message.tool_calls ?? []) {
      const runId = str(message.metadata?.run_id);
      const existing = [...calls.values()].find((entry) => (!runId || entry.key.startsWith(`${runId}:`)) && entry.key.endsWith(`:${call.id}`));
      // A public action can be recovered even if the old event stream is gone.
      const content = str(message.content).trim();
      if (!actionMessages.has(message.id) && content && !content.startsWith("{") && !content.startsWith("```json") && !events.some((event) => event.type === "model.message" && Array.isArray(event.payload.tool_calls) && event.payload.tool_calls.some((item) => object(item).id === call.id))) {
        const key = `history:action:${message.id}`;
        const action = { key, tool: "行动说明", action: "plan", status: "completed", resources: [], args: {}, summary: content, time: message.created_at ?? undefined };
        if (existing) recoveredActions.set(existing.key, action);
        else calls.set(key, action);
        actionMessages.add(message.id);
      }
      const result = messages.find((item) => item.tool_call_id === call.id && (!runId || !str(item.metadata?.run_id) || item.metadata.run_id === runId));
      const output = checkpointOutput(result);
      if (existing) {
        if (!existing.subtaskId && !roleNames[existing.role ?? ""]) {
          existing.args = object(publicData({ ...call.args, ...existing.args }));
          const graphResult = object(output);
          if (!hasData(existing.output) || (graphTool(call.name) && (
            hasData(graphResult.graph_retrieval) || hasData(object(graphResult.graph).method_lineage)
            || hasData(object(graphResult.graph).experiment_comparison)
          ))) existing.output = output;
          existing.summary ||= str(object(output).summary);
          existing.log ||= str(object(object(output).compile).output) || str(object(output).output);
        }
        continue;
      }
      const key = `history:${runId}:${call.id}`;
      calls.set(key, { key, tool: call.name, action: businessAction(call.name), status: result ? (result.status === "error" ? "error" : "finished") : "started", resources: [], args: object(publicData(call.args)), output, summary: str(object(output).summary) || undefined, time: message.created_at ?? undefined });
    }
  }
  return [...calls.values()].flatMap((entry) => recoveredActions.has(entry.key) ? [recoveredActions.get(entry.key)!, entry] : [entry]);
}

function label(entry: Entry): string {
  if (entry.action === "intent") return entry.tool;
  if (/retry/.test(entry.status)) return `正在重试${entry.retryAttempt ? ` · 第 ${entry.retryAttempt} 次尝试` : ""}`;
  if (entry.recovery === "reconcile") return "执行结果待核对";
  if (entry.recovery === "correct_arguments") return "参数待修正";
  if (entry.recovery === "wait") return "服务暂不可用";
  if (entry.action === "context") return entry.tool;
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

function DataValue({ value }: { value: unknown }) {
  if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") return <span className="whitespace-pre-wrap break-words [overflow-wrap:anywhere]">{String(value)}</span>;
  return <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-md bg-neutral-100 p-3 text-xs [overflow-wrap:anywhere]">{JSON.stringify(value, null, 2)}</pre>;
}

function TaskPlan({ entry }: { entry: Entry }) {
  if (entry.tool !== "plan_research_task") return null;
  const plan = { ...entry.args, ...object(object(entry.output).plan) };
  if (!Object.keys(plan).length) return null;
  return <dl aria-label="研究任务规划" className="mt-2 space-y-1.5 text-sm leading-6">
    {str(plan.goal) && <div><dt className="inline text-slate-500">任务目标：</dt><dd className="inline whitespace-pre-wrap break-words [overflow-wrap:anywhere]">{str(plan.goal)}</dd></div>}
    {str(plan.task_kind) && <div><dt className="inline text-slate-500">任务类型：</dt><dd className="inline">{taskNames[str(plan.task_kind)] || str(plan.task_kind)}</dd></div>}
    {Array.isArray(plan.required_roles) && <div><dt className="inline text-slate-500">协作角色：</dt><dd className="inline">{plan.required_roles.length ? plan.required_roles.map((role) => roleName(str(role))).join("、") : "主 Agent 处理"}</dd></div>}
  </dl>;
}

export default function ResearchTimeline({ events, messages = [], projectId }: { events: RunEvent[]; messages?: Message[]; projectId?: string | null }) {
  const entries = timelineEntries(events, messages);
  if (!entries.length) return null;
  const operations = entries.filter((entry) => entry.action !== "plan");
  return <section aria-label="研究时间线" className="my-3 min-w-0 rounded-lg border border-slate-200 bg-neutral-50 px-4 py-3 text-sm text-slate-600">
    <div className="mb-3 flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1"><h3 className="font-medium text-slate-800">研究过程</h3><span className="text-xs text-slate-500">{operations.length ? `${operations.length} 项操作` : "行动说明"}</span></div>
    <ol className="space-y-4 border-l border-slate-200 pl-3">{entries.map((entry) => <li className="min-w-0" key={entry.key} data-subtask-id={entry.action === "subtask" ? entry.subtaskId : undefined}>
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1"><p className="font-medium text-slate-700">{label(entry)}{/cache_hit|cached/.test(entry.status) ? " · 缓存命中" : ""}</p><div className="flex flex-wrap gap-x-3 text-xs tabular-nums text-slate-500">{entry.duration !== undefined && <span>{durationLabel(entry.duration)}</span>}{entry.time && <time dateTime={entry.time}>{new Date(entry.time).toLocaleTimeString("zh-CN", { hour12: false })}</time>}</div></div>
      {entry.action !== "subtask" && (entry.subtaskId || roleNames[entry.role ?? ""]) && <p className="mt-1 break-words text-xs text-slate-500">归属：{roleName(entry.role)}{entry.subtaskId ? ` · ${entry.subtaskId}` : ""}</p>}
      {entry.goal && <p className="mt-1 whitespace-pre-wrap break-words">目标：{entry.goal}</p>}
      {entry.review && <p className="mt-1" aria-label="子任务审核">{reviewName(entry.review.status)} · 第 {entry.review.round} 轮{entry.review.reason ? `：${entry.review.reason}` : ""}</p>}
      {entry.action === "subtask" && !!entry.resources.length && <ul aria-label="子任务交付物" className="mt-1 space-y-1">{entry.resources.map((item, index) => <li className="break-all" key={index}>交付物：{item.title || item.kind || "任务产物"}{item.path ? ` · ${item.path}` : ""}</li>)}</ul>}
      {!!entry.skills?.length && <p className="mt-1 text-slate-500">使用技能：{entry.skills.join("、")}</p>}
      <TaskPlan entry={entry} />
      {entry.intent && <dl aria-label="任务意图" className="mt-2 space-y-1.5 text-sm leading-6">
        {entry.intent.taskKind && <div><dt className="inline text-slate-500">任务类型：</dt><dd className="inline">{entry.intent.taskKind}</dd></div>}
        {!!entry.intent.actions.length && <div><dt className="inline text-slate-500">任务动作：</dt><dd className="inline break-words">{entry.intent.actions.join(" → ")}</dd></div>}
        {!!entry.intent.roles.length && <div><dt className="inline text-slate-500">协作角色：</dt><dd className="inline">{entry.intent.roles.map(roleName).join("、")}</dd></div>}
        {!!entry.intent.missingSlots.length && <div><dt className="inline text-slate-500">待补信息：</dt><dd className="inline">{entry.intent.missingSlots.join("、")}</dd></div>}
        {!!entry.intent.questions.length && <div><dt className="text-slate-500">需要确认：</dt><dd><ul className="space-y-1">{entry.intent.questions.map((question, index) => <li className="break-words [overflow-wrap:anywhere]" key={index}>{question}</li>)}</ul></dd></div>}
      </dl>}
      {entry.summary && <div className="mt-2 text-sm"><Markdown>{entry.summary}</Markdown></div>}
      {entry.error && <p className="mt-2 whitespace-pre-wrap break-words text-rose-800">{entry.error}</p>}
      {graphTool(entry.tool) && <GraphEvidence output={entry.output} />}
      {entry.action === "compile" && entry.resources.some((item) => item.kind === "artifact") && <div className="mt-2 flex flex-wrap gap-3">{entry.resources.filter((item) => item.kind === "artifact" && item.id).map((item) => <a className="text-teal-800 underline" key={item.id} href={api.artifactDownloadUrl(item.id!)}>{item.title || "下载产物"}</a>)}{projectId && <Link className="text-teal-800 underline" href={`/draft?project_id=${encodeURIComponent(projectId)}`}>在论文草稿中预览 PDF →</Link>}</div>}
      {entry.action !== "plan" && entry.action !== "subtask" && entry.action !== "context" && entry.action !== "intent" && <details className="mt-2 text-xs"><summary className="w-fit cursor-pointer rounded py-1 text-slate-600 hover:text-slate-900 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2">工具详情</summary>
        <div className="mt-2 min-w-0 space-y-3 border-l border-slate-200 pl-3">
          <p className="break-all">工具：<code>{entry.tool}</code></p>
          {entry.environment && <p className="break-all">执行环境：{entry.environment}</p>}
          {!!Object.keys(entry.args).length && <div><h4 className="mb-2 font-medium text-slate-700">调用参数</h4><dl className="space-y-2">{Object.entries(entry.args).map(([name, value]) => <div key={name} className="min-w-0"><dt className="mb-1 text-slate-500">{argumentNames[name] || name}</dt><dd><DataValue value={value} /></dd></div>)}</dl></div>}
          {!!entry.resources.length && <div><h4 className="mb-1 font-medium text-slate-700">关联资料与产物</h4><ul className="space-y-1">{entry.resources.map((resource, index) => <li className="break-words" key={`${resource.id}:${index}`}>{resource.id && resource.title && (!resource.kind || resource.kind === "paper") ? <Link className="text-teal-800 underline" href={`/library/${encodeURIComponent(resource.id)}`}>{resource.title}</Link> : resource.title || resource.path || resource.id || "研究资源"}</li>)}</ul></div>}
          {hasData(entry.output) ? <details><summary className="cursor-pointer py-1 font-medium text-slate-700">执行结果</summary><div className="mt-1"><DataValue value={entry.output} /></div></details> : !entry.subtaskId && <p className="text-slate-500">{/started|running|queued|waiting|retry/.test(entry.status) ? "等待工具返回执行结果。" : "此条历史未记录详细执行结果。"}</p>}
          {entry.log && <details><summary className="cursor-pointer py-1 font-medium text-slate-700">执行日志</summary><pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-md bg-neutral-900 p-3 text-neutral-100 [overflow-wrap:anywhere]">{entry.log}</pre></details>}
        </div>
      </details>}
    </li>)}</ol>
  </section>;
}

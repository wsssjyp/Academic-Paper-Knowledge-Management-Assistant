"use client";

import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "@/lib/api";
import type { ContextRead, ContextReference, ContextStatus, Run } from "@/lib/types";
import ResearchTimeline from "@/components/ResearchTimeline";

const referenceId = (reference: ContextReference) => typeof reference === "string" ? reference : reference.reference ?? reference.ref ?? "";
const number = (value: unknown) => typeof value === "number" && Number.isFinite(value) ? value.toLocaleString("zh-CN") : "未知";
const reasons: Record<string, string> = {
  below_threshold: "尚未达到整理水位", below_trigger: "尚未达到整理水位", cooldown: "仍在整理间隔内",
  insufficient_reduction: "预计减量不足，无需整理", insufficient_estimated_reduction: "预计减量不足，无需整理",
  insufficient_actual_reduction: "整理后的减量不足，已保留原有上下文",
  no_candidates: "没有可整理的完整历史轮次", no_complete_old_turns: "没有可整理的较早完整轮次",
  no_content: "无需整理", no_need: "无需整理", quality_failed: "摘要未通过质量检查",
  summary_failed: "摘要生成失败", summary_model_unavailable: "摘要服务暂不可用",
  budget_exceeded: "输入超过预算，请重试上下文整理", compressed: "已保存上下文摘要",
  summary_source_turn_exceeds_budget: "待整理的单轮历史超出摘要预算",
  current_source_not_authorized: "部分上下文来源已失效或当前无权使用，需要重新整理",
};

/** Persisted context projection: raw historical messages remain in the chat. */
export default function ContextPanel({ threadId, refreshKey, disabled, paused, onQueued }: { threadId: string; refreshKey: string; disabled?: boolean; paused?: boolean; onQueued: (run: Run) => void }) {
  const [status, setStatus] = useState<ContextStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [source, setSource] = useState<ContextRead | null>(null);
  const request = useRef(0);
  const sourceRequest = useRef(0);
  const sourceView = useRef<HTMLElement | null>(null);
  const scope = useRef(threadId);
  scope.current = threadId;
  const compactKey = useRef<string | null>(null);
  const restoreKeys = useRef(new Map<string, string>());

  useEffect(() => {
    const token = ++request.current;
    let active = true;
    api.contextStatus(threadId).then((result) => {
      if (active && token === request.current) { setStatus(result?.enabled ? result : null); setError(null); }
    }).catch((cause) => {
      // A deployment without this optional capability keeps the existing chat.
      if (!active || token !== request.current) return;
      if (cause instanceof ApiError && [404, 503].includes(cause.status)) setStatus(null);
      else setError(cause instanceof Error ? cause.message : "上下文状态加载失败");
    });
    return () => { active = false; };
  }, [threadId, refreshKey]);

  useEffect(() => {
    setStatus(null); setSource(null); setNotice(null); setError(null); setBusy(false);
    compactKey.current = null; restoreKeys.current.clear(); sourceRequest.current++;
  }, [threadId]);

  useEffect(() => { if (source) sourceView.current?.scrollIntoView({ block: "nearest" }); }, [source]);

  async function compact() {
    if (busy || disabled || paused) return;
    const thread = threadId;
    compactKey.current ??= crypto.randomUUID();
    setBusy(true); setError(null);
    try {
      const run = await api.compactContext(thread, compactKey.current);
      if (scope.current !== thread) return;
      compactKey.current = null;
      setNotice(run.status === "queued" ? "上下文整理已加入队列" : "上下文整理已提交");
      onQueued(run);
    } catch (cause) {
      if (scope.current === thread) setError(cause instanceof Error ? cause.message : "上下文整理提交失败");
    } finally { if (scope.current === thread) setBusy(false); }
  }

  async function restore(branch: string) {
    if (busy || disabled || paused) return;
    const thread = threadId;
    const key = restoreKeys.current.get(branch) ?? crypto.randomUUID();
    restoreKeys.current.set(branch, key); setBusy(true); setError(null);
    try {
      const result = await api.restoreContextBranch(thread, branch, key);
      if (scope.current !== thread) return;
      setStatus(result); restoreKeys.current.delete(branch); setNotice("已重新纳入主任务上下文");
    } catch (cause) {
      if (scope.current === thread) setError(cause instanceof Error ? cause.message : "重新纳入失败");
    } finally { if (scope.current === thread) setBusy(false); }
  }

  async function read(reference: string, cursor?: string | null) {
    const thread = threadId, token = ++sourceRequest.current;
    setError(null);
    if (!cursor) setSource(null);
    try {
      const result = await api.readContext(thread, reference, cursor);
      if (scope.current !== thread || token !== sourceRequest.current) return;
      setSource((previous) => cursor && previous?.reference === reference ? { ...result, content: previous.content + result.content } : result);
    } catch (cause) {
      if (scope.current === thread && token === sourceRequest.current) setError(cause instanceof Error ? cause.message : "原文读取失败");
    }
  }

  if (!status?.enabled) return null;
  const budget = status.budget, coverage = status.coverage;
  const limit = budget?.budget_tokens ?? budget?.effective_budget;
  const result = status.last_result;
  const failure = typeof status.recoverable_error === "string" ? status.recoverable_error : status.recoverable_error?.reason ?? status.recoverable_error?.message;
  const projected = coverage?.projected ?? coverage?.indexed, eligible = coverage?.eligible ?? coverage?.total;
  const references = [...(status.summary?.references ?? status.summary?.sources ?? []), ...(status.branches ?? []).flatMap((branch) => branch.references ?? [])].filter((item, index, all) => referenceId(item) && all.findIndex((other) => referenceId(other) === referenceId(item)) === index);

  return <details aria-label="会话上下文" className="shrink-0 border-b border-slate-100 px-4 py-2 text-xs text-slate-600">
    <summary className="flex cursor-pointer flex-wrap items-center gap-x-4 gap-y-1 py-1 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2">
      <span className="font-medium text-slate-800">上下文</span>
      <span className="tabular-nums">{number(budget?.input_tokens)} / {number(limit)} tokens{budget?.estimated === true ? " · 估算" : budget?.estimated === false ? "" : " · 计量待确认"}</span>
      {failure && <span className="text-amber-800">等待上下文整理</span>}
    </summary>
    <div className="max-h-72 space-y-3 overflow-y-auto py-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p>{result?.reason ? reasons[result.reason] ?? "上下文整理状态已更新" : result?.status === "committed" || result?.status === "compressed" ? "已保存上下文摘要" : "尚未整理上下文"}{typeof result?.after_tokens === "number" ? ` · 整理后 ${number(result.after_tokens)} tokens` : ""}</p>
        <button type="button" onClick={() => void compact()} disabled={busy || disabled || paused} className="rounded border border-slate-300 px-3 py-1.5 text-slate-800 disabled:opacity-50">{busy ? "正在提交…" : "整理上下文"}</button>
      </div>
      <p className="text-slate-500">{projected !== undefined && eligible !== undefined ? `历史索引覆盖 ${number(projected)} / ${number(eligible)} 条` : coverage?.complete === true ? "关键词历史索引已覆盖当前会话" : "历史索引覆盖尚未确认"}{coverage?.complete === false ? " · 覆盖不足" : ""}{typeof coverage?.semantic_pending === "number" && coverage.semantic_pending > 0 ? " · 语义索引更新中" : ""}{coverage?.degraded ? " · 语义检索降级" : ""}{typeof coverage?.stale === "number" && coverage.stale > 0 ? " · 部分来源待更新" : ""}</p>
      {failure && <p className="text-amber-800">{reasons[failure] ?? "上下文整理暂未完成，当前任务已保留"}。使用下方“重试上下文整理”继续当前任务。</p>}
      {paused && <p>当前任务已暂停，请先恢复当前任务，再提交整理。</p>}
      {!!status.branches?.length && <section aria-label="临时支线"><h2 className="mb-2 font-medium text-slate-800">临时支线</h2><ul className="space-y-2">{status.branches.map((branch) => <li key={branch.id} className="flex flex-wrap items-center justify-between gap-2"><span className="min-w-0 break-words">{branch.title || "临时话题"}{["restored", "included", "active"].includes(branch.status ?? "") ? " · 已纳入" : " · 已移出主任务输入"}</span>{!["restored", "included", "active"].includes(branch.status ?? "") && <button type="button" className="text-teal-800 underline disabled:opacity-50" disabled={busy || disabled || paused} onClick={() => void restore(branch.id)}>重新纳入主任务上下文</button>}</li>)}</ul></section>}
      {!!references.length && <section aria-label="上下文来源"><h2 className="mb-2 font-medium text-slate-800">摘要与支线来源</h2><ul className="space-y-1">{references.map((reference, index) => <li key={referenceId(reference)}><button type="button" className="max-w-full break-all text-left text-teal-800 underline" onClick={() => void read(referenceId(reference))}>{typeof reference === "object" && reference.title ? reference.title : `查看原文 ${index + 1}`}</button></li>)}</ul></section>}
      {source && <section ref={sourceView} aria-label="上下文原文" className="border-t border-slate-200 pt-3"><div className="mb-2 flex justify-between"><h2 className="font-medium">来源原文</h2><button type="button" onClick={() => { sourceRequest.current++; setSource(null); }} className="underline">收起原文</button></div><p className="mb-2 break-all text-slate-500">{source.reference}{source.source_time ? ` · ${new Date(source.source_time).toLocaleString("zh-CN")}` : ""}</p><pre className="whitespace-pre-wrap break-words font-sans leading-6 [overflow-wrap:anywhere]">{source.content}</pre>{source.next_cursor && <button type="button" className="mt-2 text-teal-800 underline" onClick={() => void read(source.reference, source.next_cursor)}>读取下一页原文</button>}</section>}
      {!!status.events?.length && <section aria-label="上下文处理历史"><ResearchTimeline events={status.events} /></section>}
      {notice && <p role="status">{notice}</p>}
      {error && <p role="alert" className="text-rose-700">{error}</p>}
    </div>
  </details>;
}

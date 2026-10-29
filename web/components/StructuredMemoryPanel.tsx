"use client";

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { api, ApiError } from "@/lib/api";
import type { MemoryEntry, MemoryEntryAction, MemoryEntryKind, MemorySources, MemorySyncStatus } from "@/lib/types";

type View = "active" | "pending" | "inactive" | "notes";
type Editor = { id?: string; revision: number; content: string; kind: MemoryEntryKind; fact_key: string; global: boolean; valid_until: string; key: string };
const statuses = { active: "active", pending: "pending", inactive: "superseded,expired,archived,forgotten,rejected", notes: "" };
const statusNames: Record<string, string> = { active: "有效", pending: "待确认", superseded: "已替代", expired: "已过期", archived: "已归档", forgotten: "已遗忘", rejected: "已拒绝" };
const kindNames: Record<MemoryEntryKind, string> = { fact: "事实", preference: "偏好", decision: "决定", todo: "待办", suggestion: "建议", legacy_candidate: "旧笔记候选" };
const button = "min-h-11 rounded border border-slate-300 px-3 py-1.5 text-sm text-slate-800 hover:border-slate-500 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 disabled:opacity-50 sm:min-h-9";
const field = "mt-2 min-h-10 w-full rounded border border-slate-300 bg-white px-3 py-2 text-sm";
const key = () => crypto.randomUUID();
const displayTime = (value?: string | null) => value ? new Date(value).toLocaleString("zh-CN", { hour12: false }) : "—";
const message = (cause: unknown) => cause instanceof Error ? cause.message : "记忆操作失败，请稍后重试。";

export default function StructuredMemoryPanel({ projectId, refreshKey, onDirtyChange, freeNotes }: {
  projectId: string; refreshKey?: string; onDirtyChange?: (dirty: boolean) => void; freeNotes: ReactNode;
}) {
  const [view, setView] = useState<View>("notes");
  const [kind, setKind] = useState("");
  const [items, setItems] = useState<MemoryEntry[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [sync, setSync] = useState<MemorySyncStatus | null>(null);
  const [editor, setEditor] = useState<Editor | null>(null);
  const [sources, setSources] = useState<{ id: string; value: MemorySources; previous?: MemoryEntry } | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const projectRef = useRef(projectId);
  const requestRef = useRef(0);
  const detailRef = useRef(0);
  const touchedView = useRef(false);
  const actionKeys = useRef(new Map<string, string>());
  projectRef.current = projectId;

  const refresh = useCallback(async (next?: string) => {
    const requestId = ++requestRef.current;
    setLoading(true);
    const current = () => projectRef.current === projectId && requestId === requestRef.current;
    const results = await Promise.allSettled([
      api.memorySyncStatus(projectId),
      view !== "notes" ? api.listMemoryEntries(projectId, { status: statuses[view], kind, cursor: next }) : Promise.resolve(null),
    ]);
    if (!current()) return;
    const [syncResult, entriesResult] = results;
    if (syncResult.status === "fulfilled") {
      const value = syncResult.value;
      if (value && ["off", "shadow", "on"].includes(value.mode)) {
        setSync(value);
        if (!touchedView.current && value.mode !== "off") { touchedView.current = true; setView("active"); }
      }
    }
    if (entriesResult.status === "fulfilled" && entriesResult.value && Array.isArray(entriesResult.value.items)) {
      const loaded = entriesResult.value;
      // Status is rechecked here for display; the server remains the authority.
      const visible = loaded.items.filter(item => statuses[view].split(",").includes(item.status));
      setItems(previous => next ? [...previous, ...visible.filter(item => !previous.some(old => old.id === item.id))] : visible);
      setCursor(loaded.next_cursor);
      setError("");
    } else if (entriesResult.status === "rejected") setError(message(entriesResult.reason));
    else if (syncResult.status === "rejected") setError(message(syncResult.reason));
    setLoading(false);
  }, [projectId, view, kind]);

  useEffect(() => {
    touchedView.current = false; actionKeys.current.clear(); detailRef.current++;
    setView("notes"); setKind(""); setItems([]); setCursor(null); setSync(null);
    setEditor(null); setSources(null); setBusy(false); setError(""); setNotice("");
    return () => { requestRef.current++; detailRef.current++; };
  }, [projectId]);
  useEffect(() => {
    setItems([]); setCursor(null); void refresh();
    const timer = window.setInterval(() => void refresh(), 10000);
    return () => { window.clearInterval(timer); requestRef.current++; };
  }, [refresh]);
  useEffect(() => { if (refreshKey) void refresh(); }, [refreshKey, refresh]);
  useEffect(() => { onDirtyChange?.(!!editor); }, [editor, onDirtyChange]);
  useEffect(() => {
    const warn = (event: BeforeUnloadEvent) => { if (editor) event.preventDefault(); };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [editor]);

  function begin(entry?: MemoryEntry) {
    if (editor && !window.confirm("放弃尚未保存的记忆编辑？")) return;
    setEditor({ id: entry?.id, revision: entry?.revision ?? 0, content: entry?.content ?? "", kind: entry?.kind ?? "fact", fact_key: entry?.fact_key ?? "", global: entry?.scope === "global", valid_until: entry?.valid_until ?? "", key: key() });
    setError(""); setNotice("");
  }
  function change(patch: Partial<Editor>) { setEditor(current => current ? { ...current, ...patch, key: key() } : null); }
  async function save() {
    if (!editor || busy) return;
    const currentEditor = editor, savingProject = projectId;
    setBusy(true); setError("");
    try {
      const payload = { ...(editor.id ? {} : { project_id: projectId, scope: editor.global ? "global" as const : "project" as const, global_explicit: editor.global }),
        content: editor.content.trim(), kind: editor.kind, fact_key: editor.fact_key.trim(), source: { kind: "manual" as const, excerpt: editor.content.trim() },
        base_revision: editor.revision, idempotency_key: editor.key, valid_until: editor.valid_until || null };
      const saved = editor.id ? await api.editMemoryEntry(editor.id, payload) : await api.createMemoryEntry(payload);
      if (projectRef.current !== savingProject) return;
      setEditor(null); setSources(null);
      setNotice(saved.status === "pending" ? "已保存为待确认条目；确认前不会作为事实召回。" : "记忆已保存，向量索引将在后台同步。");
      await refresh();
    } catch (cause) {
      if (projectRef.current !== savingProject) return;
      const conflict = cause instanceof ApiError && cause.status === 409;
      setError(`${conflict ? "记忆版本冲突，编辑内容已保留。请查看最新来源与修订后再合并。 " : ""}${message(cause)}`);
      setEditor(currentEditor);
    } finally { if (projectRef.current === savingProject) setBusy(false); }
  }
  async function act(entry: MemoryEntry, action: MemoryEntryAction) {
    if (busy) return;
    if (action === "forget" && !window.confirm("遗忘后停止长期召回并阻止旧来源重新建立记忆；原会话和审计记录仍保留。确认遗忘？")) return;
    const savingProject = projectId;
    const actionId = `${entry.id}:${entry.revision}:${action}`;
    if (!actionKeys.current.has(actionId)) actionKeys.current.set(actionId, key());
    setBusy(true); setError(""); setNotice("");
    try {
      await api.memoryEntryAction(entry.id, action, entry.revision, actionKeys.current.get(actionId)!);
      if (projectRef.current !== savingProject) return;
      setSources(null);
      setNotice(action === "forget" ? "已停止长期召回，旧来源将受到抑制。原会话仍保留。" : action === "restore" ? "已提交显式恢复，按当前状态参与后续同步。" : "记忆状态已更新。");
      await refresh();
    } catch (cause) { if (projectRef.current === savingProject) setError(cause instanceof ApiError && cause.status === 409 ? `记忆版本冲突，请刷新并重新核对后操作。 ${message(cause)}` : message(cause)); }
    finally { if (projectRef.current === savingProject) setBusy(false); }
  }
  async function showSources(entry: MemoryEntry) {
    const request = ++detailRef.current, sourceProject = projectId;
    try {
      const [value, previous] = await Promise.all([api.memoryEntrySources(entry.id), entry.supersedes_id ? api.getMemoryEntry(entry.supersedes_id) : Promise.resolve(undefined)]);
      if (projectRef.current === sourceProject && request === detailRef.current) setSources({ id: entry.id, value, previous });
    } catch (cause) { if (projectRef.current === sourceProject && request === detailRef.current) setError(message(cause)); }
  }
  async function retrySource(job: NonNullable<MemorySyncStatus["source_jobs"]>[number]) {
    if (busy) return;
    const savingProject = projectId, actionId = `retry:${job.id}:${job.attempts}`;
    if (!actionKeys.current.has(actionId)) actionKeys.current.set(actionId, key());
    setBusy(true); setError("");
    try {
      await api.retryMemorySourceJob(job.id, job.attempts, actionKeys.current.get(actionId)!);
      if (projectRef.current !== savingProject) return;
      actionKeys.current.delete(actionId);
      setNotice("已重新排队整理记忆。"); await refresh();
    } catch (cause) { if (projectRef.current === savingProject) setError(message(cause)); }
    finally { if (projectRef.current === savingProject) setBusy(false); }
  }
  const syncText = sync ? sync.extraction.failed + sync.index.failed > 0 ? "记忆同步失败，详见诊断" : sync.extraction.pending ? "提取待同步" : sync.index.pending ? "索引待同步" : "记忆已同步" : "记忆同步状态待查询";

  return <div className="mt-4 min-w-0" aria-label="长期记忆管理" data-ui>
    <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-600">
      <span role="status">{syncText}{sync?.degraded ? " · 召回已降级" : ""}</span>
      <button type="button" className="min-h-9 underline underline-offset-4" disabled={loading} onClick={() => void refresh()}>刷新记忆</button>
    </div>
    {sync?.mode === "off" && <p className="mb-2 text-xs text-slate-600">结构化记忆尚未启用；现有笔记继续保留。</p>}
    {sync?.mode === "shadow" && <p className="mb-2 text-xs text-slate-600">影子模式：后台整理记忆，暂不改变对话使用的内容。</p>}
    {sync?.coverage_incomplete && <p role="status" className="my-2 text-sm text-amber-900">记忆覆盖不完整，部分用户输入尚未整理。</p>}
    {sync?.constraints_overflow && <p role="status" className="my-2 text-sm text-amber-900">固定约束超出上下文预算，需要整理后才能完整装入。</p>}
    <div role="tablist" aria-label="记忆视图" className="flex flex-wrap gap-x-4 border-b border-slate-200">
      {([["active", "有效记忆"], ["pending", "待确认"], ["inactive", "已失效／遗忘"], ["notes", "自由笔记与历史"]] as const).map(([id, title]) => <button key={id} type="button" role="tab" id={`memory-tab-${projectId}-${id}`} aria-controls={`memory-view-${projectId}-${id}`} aria-selected={view === id} className={`min-h-11 border-b-2 py-2 text-sm ${view === id ? "border-slate-800 font-medium text-slate-900" : "border-transparent text-slate-600 hover:text-slate-900"}`} onClick={() => { touchedView.current = true; detailRef.current++; setView(id); setSources(null); }}>{title}</button>)}
    </div>
    {view !== "notes" && <div role="tabpanel" id={`memory-view-${projectId}-${view}`} aria-labelledby={`memory-tab-${projectId}-${view}`}>
      <p className="my-3 text-xs leading-5 text-slate-600">{view === "active" ? "仅有效且在有效期内的记忆可用于默认召回。项目事实仅在本项目使用。" : view === "pending" ? "以下内容需要逐项决定，确认前不作为事实使用。" : "这些条目已停止默认召回；遗忘还会阻止旧来源重新建立记忆。"}</p>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <label className="text-sm">类型 <select aria-label="记忆类型筛选" value={kind} className="ml-1 min-h-9 rounded border border-slate-300 bg-white px-2 text-sm" onChange={event => setKind(event.target.value)}><option value="">全部</option>{Object.entries(kindNames).map(([value, title]) => <option key={value} value={value}>{title}</option>)}</select></label>
        <button type="button" className={button} disabled={busy} onClick={() => begin()}>新增记忆</button>
      </div>
      {loading && !items.length && <p role="status" className="py-4 text-sm text-slate-600">正在读取记忆…</p>}
      {!loading && !items.length && !error && <p className="rounded border border-slate-200 p-3 text-sm text-slate-600">{view === "pending" ? "暂无待确认记忆。" : view === "active" ? "暂无有效记忆。可以新增明确的项目事实或偏好。" : "暂无已失效或遗忘的记忆。"}</p>}
      <div className="divide-y divide-slate-200">
        {items.map(entry => <article key={entry.id} aria-label={`记忆 ${entry.fact_key || entry.id}`} className="min-w-0 py-3" data-memory-id={entry.id}>
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-600"><span>{kindNames[entry.kind]} · {entry.scope === "global" ? "跨项目偏好" : "本项目"}{entry.pinned ? " · 人工固定" : ""}</span><span className={entry.status === "pending" ? "text-amber-900" : ""}>{statusNames[entry.status]} · <span className="tabular-nums">v{entry.revision}</span></span></div>
          {entry.fact_key && <p className="mt-2 break-all font-mono text-xs text-slate-600">{entry.fact_key}</p>}
          <p className="mt-2 whitespace-pre-wrap break-words text-sm leading-6 text-slate-900">{entry.content}</p>
          <p className="mt-2 text-xs leading-5 text-slate-600">来源时间：{displayTime(entry.source_time)}<br />有效时间：{displayTime(entry.valid_from)} 至 {entry.valid_until ? displayTime(entry.valid_until) : "未指定截止时间"}</p>
          {(entry.supersedes_id || entry.superseded_by_id) && <p className="mt-2 break-all text-xs text-slate-600">{entry.supersedes_id ? `替代目标：${entry.supersedes_id}` : `已被替代：${entry.superseded_by_id}`}</p>}
          {entry.status === "pending" && entry.metadata?.correction_quote && <blockquote className="mt-2 border-l-2 border-slate-300 pl-3 text-xs leading-5 text-slate-600">更正依据：{entry.metadata.correction_quote}</blockquote>}
          <div className="mt-3 flex flex-wrap gap-2">
            <button type="button" className={button} onClick={() => void showSources(entry)}>来源与修订</button>
            {entry.status === "pending" && <><button type="button" className={`${button} border-slate-800`} disabled={busy || !!editor} onClick={() => void act(entry, "confirm")}>确认记忆</button><button type="button" className={button} disabled={busy || !!editor} onClick={() => void act(entry, "reject")}>拒绝</button></>}
            {entry.status === "active" && <><button type="button" className={button} disabled={busy} onClick={() => begin(entry)}>编辑记忆</button><button type="button" className={button} disabled={busy || !!editor} onClick={() => void act(entry, entry.pinned ? "unpin" : "pin")}>{entry.pinned ? "取消固定" : "固定"}</button><button type="button" className={button} disabled={busy || !!editor} onClick={() => void act(entry, "archive")}>归档</button></>}
            {entry.status !== "forgotten" && <button type="button" className={button} disabled={busy || !!editor} onClick={() => void act(entry, "forget")}>遗忘</button>}
            {["forgotten", "archived", "rejected", "expired"].includes(entry.status) && <button type="button" className={button} disabled={busy || !!editor} onClick={() => void act(entry, "restore")}>显式恢复</button>}
          </div>
          {sources?.id === entry.id && <div className="mt-3 rounded border border-slate-200 bg-slate-50 p-3" aria-label="记忆来源详情">
            <div className="flex justify-between gap-2"><h3 className="text-sm font-medium">来源与不可变修订</h3><button type="button" aria-label="收起记忆来源" onClick={() => { detailRef.current++; setSources(null); }} className="text-xs underline">收起</button></div>
            {sources.previous && <dl className="mt-3 text-sm leading-6"><dt className="text-xs text-slate-600">旧值 · v{sources.previous.revision}{sources.previous.pinned ? " · 人工固定" : ""}</dt><dd className="whitespace-pre-wrap break-words">{sources.previous.content}</dd><dt className="mt-2 text-xs text-slate-600">新值 · {statusNames[entry.status]}</dt><dd className="whitespace-pre-wrap break-words">{entry.content}</dd></dl>}
            {sources.value.items.map(source => <div key={source.id} className="mt-3 text-xs leading-5"><p className="break-all">{source.kind} · {source.source_id}{source.locator ? ` · ${typeof source.locator === "string" ? source.locator : JSON.stringify(source.locator)}` : ""}</p><blockquote className="mt-1 whitespace-pre-wrap break-words text-slate-700">{source.excerpt}</blockquote><p className="mt-1 break-all font-mono text-slate-600">SHA-256 {source.content_hash}</p></div>)}
            {!sources.value.items.length && <p className="mt-2 text-xs text-slate-600">未登记可展示的来源。</p>}
            {sources.value.revisions.map(revision => <details key={revision.revision} className="mt-2 text-xs"><summary>v{revision.revision} · {displayTime(revision.created_at)}</summary><p className="mt-2 whitespace-pre-wrap break-words">{revision.snapshot.content}</p></details>)}
          </div>}
        </article>)}
      </div>
      {cursor && <button type="button" className={`${button} mt-3`} disabled={loading} onClick={() => void refresh(cursor)}>加载更多记忆</button>}
    </div>}
    <div role="tabpanel" id={`memory-view-${projectId}-notes`} aria-labelledby={`memory-tab-${projectId}-notes`} hidden={view !== "notes"}>{freeNotes}</div>
    {editor && <form className="mt-4 rounded border border-slate-300 p-3" aria-label="记忆编辑器" onSubmit={event => { event.preventDefault(); void save(); }}>
      <h3 className="text-sm font-medium">{editor.id ? `编辑记忆 · 基础 v${editor.revision}` : "新增记忆"}</h3>
      <label className="mt-3 block text-sm">记忆内容<textarea aria-label="记忆内容" className={`${field} min-h-28`} value={editor.content} maxLength={8000} required disabled={busy} onChange={event => change({ content: event.target.value })} /></label>
      <label className="mt-3 block text-sm">记忆类型<select aria-label="记忆类型" className={field} value={editor.kind} disabled={busy || !!editor.id} onChange={event => change({ kind: event.target.value as MemoryEntryKind, global: false })}>{Object.entries(kindNames).filter(([value]) => !["legacy_candidate", "suggestion"].includes(value) || editor?.kind === value).map(([value, title]) => <option key={value} value={value}>{title}</option>)}</select></label>
      <label className="mt-3 block text-sm">事实键<input aria-label="记忆事实键" className={field} value={editor.fact_key} maxLength={200} disabled={busy} onChange={event => change({ fact_key: event.target.value })} /></label>
      <label className="mt-3 block text-sm">明确的有效截止时间（可留空）<input aria-label="记忆有效截止时间" type="text" placeholder="2026-12-31T23:59:59+08:00" className={field} value={editor.valid_until} disabled={busy} onChange={event => change({ valid_until: event.target.value })} /></label>
      {editor.kind === "preference" && !editor.id && <label className="mt-3 flex items-center gap-2 text-sm"><input type="checkbox" checked={editor.global} disabled={busy} onChange={event => change({ global: event.target.checked })} />明确作为跨项目偏好</label>}
      <p className="mt-3 text-xs leading-5 text-slate-600">人工输入将作为本次修订的来源。固定项或冲突修改会进入待确认；不会据此修改正文或章节确认状态。</p>
      <div className="mt-3 flex flex-wrap gap-2"><button type="submit" className={`${button} border-slate-800 bg-slate-800 text-white hover:bg-slate-700`} disabled={busy || !editor.content.trim()}>{busy ? "正在保存…" : "保存记忆"}</button><button type="button" className={button} disabled={busy} onClick={() => { if (window.confirm("放弃尚未保存的记忆编辑？")) setEditor(null); }}>放弃记忆编辑</button></div>
      <p role="status" className="mt-2 text-xs text-slate-600">有未保存的记忆编辑。后台刷新不会覆盖这里的内容。</p>
    </form>}
    {notice && <p role="status" className="mt-3 text-sm text-slate-700">{notice}</p>}
    {!!sync?.source_jobs?.length && <details className="mt-3 text-xs text-slate-600"><summary>后台更新任务诊断</summary>{sync.source_jobs.map(job => <div className="mt-2 rounded border border-slate-200 p-2" key={job.id}><p className="break-all">{job.source_event_id} · {job.status} · 尝试 {job.attempts} 次</p>{job.error && <p className="mt-1 whitespace-pre-wrap break-words text-amber-900">{job.error}</p>}{["failed", "retry_pending"].includes(job.status) && <button className={`${button} mt-2`} type="button" disabled={busy} onClick={() => void retrySource(job)}>重试记忆整理</button>}</div>)}</details>}
    {error && <p role={view === "notes" ? "status" : "alert"} className="mt-3 text-sm text-amber-900">{error}</p>}
    {sync && <details className="mt-3 text-xs text-slate-600"><summary>记忆同步诊断</summary><dl className="mt-2 grid grid-cols-[1fr_auto] gap-x-3 gap-y-2 tabular-nums"><dt>后台提取待处理 / 失败</dt><dd>{sync.extraction.pending} / {sync.extraction.failed}</dd><dt>向量索引待处理 / 失败</dt><dd>{sync.index.pending} / {sync.index.failed}</dd><dt>同步水位</dt><dd className="max-w-40 break-all">{typeof sync.watermark === "object" && sync.watermark !== null ? JSON.stringify(sync.watermark) : sync.watermark ?? "—"}</dd><dt>最近召回</dt><dd>{sync.degraded ? "已降级" : "未报告降级"}</dd></dl></details>}
  </div>;
}

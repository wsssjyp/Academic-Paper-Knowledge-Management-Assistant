"use client";

import { RefreshCw, Save } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { api, isUnauthorizedError } from "@/lib/api";
import type { ProfileSuggestion, Thread } from "@/lib/types";

type ProfileDraft = { directions: string; methods: string; datasets: string; constraints: string };
const emptyDraft: ProfileDraft = { directions: "", methods: "", datasets: "", constraints: "" };
const fieldNames: Record<string, string> = { directions: "研究方向", methods: "方法偏好", datasets: "数据集偏好", constraints: "约束条件" };
function toDraft(value: Record<string, unknown>): ProfileDraft {
  const text = (key: string) => Array.isArray(value[key]) ? (value[key] as string[]).join(", ") : "";
  return { directions: text("directions"), methods: text("methods"), datasets: text("datasets"), constraints: typeof value.constraints === "string" ? value.constraints : "" };
}
function message(cause: unknown, fallback: string) {
  if (isUnauthorizedError(cause)) return "请先登录后再继续。";
  return cause instanceof Error && !/^HTTP \d+$/.test(cause.message) ? `${fallback}：${cause.message}` : `${fallback}，请稍后重试。`;
}

export default function ProfilePage() {
  const [draft, setDraft] = useState<ProfileDraft>(emptyDraft), [saved, setSaved] = useState<ProfileDraft>(emptyDraft);
  const [scope, setScope] = useState<"global" | "thread">("global"), [threadId, setThreadId] = useState("");
  const [threads, setThreads] = useState<Thread[]>([]), [threadError, setThreadError] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null), [error, setError] = useState<string | null>(null);
  const [suggestions, setSuggestions] = useState<ProfileSuggestion[]>([]);
  const [loading, setLoading] = useState(true), [ready, setReady] = useState(false), [busy, setBusy] = useState(false);
  const requestId = useRef(0);
  const dirty = JSON.stringify(draft) !== JSON.stringify(saved);
  const selectedThread = scope === "thread" ? threadId || undefined : undefined;

  useEffect(() => {
    if (!dirty) return;
    const beforeUnload = (event: BeforeUnloadEvent) => event.preventDefault();
    const leave = (event: MouseEvent) => {
      const anchor = (event.target as HTMLElement).closest("a[href]");
      if (anchor && !window.confirm("画像尚未保存，是否离开？")) { event.preventDefault(); event.stopPropagation(); }
    };
    window.addEventListener("beforeunload", beforeUnload);
    document.addEventListener("click", leave, true);
    return () => { window.removeEventListener("beforeunload", beforeUnload); document.removeEventListener("click", leave, true); };
  }, [dirty]);

  useEffect(() => {
    const initial = new URLSearchParams(window.location.search).get("thread_id");
    if (initial) { setThreadId(initial); setScope("thread"); }
  }, []);

  const loadThreads = useCallback(async () => {
    try { setThreads(await api.listThreads()); setThreadError(null); }
    catch (cause) { setThreadError(message(cause, "会话列表加载失败")); }
  }, []);
  useEffect(() => { void loadThreads(); }, [loadThreads]);

  const load = useCallback(async () => {
    const id = ++requestId.current;
    setReady(false); setStatus(null); setSuggestions([]); setDraft(emptyDraft); setSaved(emptyDraft);
    if (scope === "thread" && !threadId) { setDraft(emptyDraft); setSaved(emptyDraft); setLoading(false); setError(null); return; }
    setLoading(true); setError(null);
    try {
      const [profile, proposed] = await Promise.all([api.getProfile(selectedThread), api.listProfileSuggestions(selectedThread)]);
      if (id !== requestId.current) return;
      const next = toDraft(scope === "global" ? profile.global_profile : profile.thread_profile);
      setDraft(next); setSaved(next); setSuggestions(proposed.suggestions); setReady(true);
    } catch (cause) { if (id === requestId.current) setError(message(cause, "画像加载失败")); }
    finally { if (id === requestId.current) setLoading(false); }
  }, [scope, threadId, selectedThread]);
  useEffect(() => { void load(); return () => { requestId.current++; }; }, [load]);

  const canLeave = () => !dirty || window.confirm("画像尚未保存，是否放弃修改并切换？");
  function changeScope(next: "global" | "thread") {
    if (scope !== next && canLeave()) { requestId.current++; setReady(false); setScope(next); }
  }
  function changeThread(next: string) {
    if (next !== threadId && canLeave()) { requestId.current++; setReady(false); setThreadId(next); }
  }
  async function save() {
    if (!ready || loading || busy || (scope === "thread" && !selectedThread)) return;
    setBusy(true); setStatus(null);
    const snapshot = draft;
    try {
      const split = (value: string) => value.split(/[,，]/).map((item) => item.trim()).filter(Boolean);
      const result = await api.saveProfile({ directions: split(snapshot.directions), methods: split(snapshot.methods), datasets: split(snapshot.datasets), constraints: snapshot.constraints.trim() }, scope, selectedThread);
      if (result.status !== "saved") throw new Error("画像存储暂不可用");
      setSaved(snapshot); setStatus("已保存"); setError(null);
    } catch (cause) { setError(message(cause, "画像保存失败")); }
    finally { setBusy(false); }
  }
  async function decideSuggestion(suggestionId: string, action: "apply" | "ignore") {
    if (busy || !ready || (scope === "thread" && !selectedThread)) return;
    if (action === "apply" && !canLeave()) return;
    setBusy(true);
    try {
      const result = action === "apply" ? await api.applyProfileSuggestion(suggestionId, selectedThread) : await api.ignoreProfileSuggestion(suggestionId, selectedThread);
      if (!["applied", "ignored"].includes(result.status)) throw new Error("该建议已失效，请刷新画像");
      if (action === "apply") await load();
      else { setSuggestions((current) => current.filter((item) => item.id !== suggestionId)); setError(null); }
    } catch (cause) { setError(message(cause, "画像建议处理失败")); }
    finally { setBusy(false); }
  }

  return <main className="workspace-page">
    <div className="page-heading"><div><h1>研究画像</h1><p className="page-description">记录研究方向与实际约束，让建议更贴近你的工作。</p></div><button type="button" className="button-secondary" disabled={loading || busy} onClick={() => { if (canLeave()) { void load(); void loadThreads(); } }}><RefreshCw size={16} />刷新画像</button></div>
    <div className="settings-sections">
      <section className="settings-section-info"><h2 className="section-heading">研究偏好</h2><p>全局画像用于你的各个项目；会话画像仅影响选定的研究对话。</p><p className="text-xs">多个方向、方法或数据集使用逗号分隔。切换范围前请保存修改。</p></section>
      <div className="workspace-panel p-6" aria-busy={loading}>
        <div className="mb-5 inline-flex rounded-md border border-slate-300 p-1">{(["global", "thread"] as const).map((item) => <button key={item} className={`rounded px-3 py-1.5 text-sm ${scope === item ? "bg-neutral-100 text-slate-900" : "text-slate-600"}`} disabled={busy} aria-pressed={scope === item} onClick={() => changeScope(item)} type="button">{item === "global" ? "全局" : "指定会话"}</button>)}</div>
        {scope === "thread" && <label className="mb-5 grid gap-2 text-sm"><span className="font-medium">研究会话</span><select aria-label="画像所属会话" className="rounded-md border border-slate-300 bg-white px-3 py-2" disabled={busy} value={threadId} onChange={(event) => changeThread(event.target.value)}><option value="">请选择研究会话</option>{threadId && !threads.some((item) => item.id === threadId) && <option value={threadId}>指定会话（{threadId.slice(0, 8)}）</option>}{threads.map((thread) => <option key={thread.id} value={thread.id}>{thread.title === "Untitled thread" ? "新研究对话" : thread.title}</option>)}</select>{threadError && <span role="alert" className="text-amber-800">{threadError}<button type="button" className="ml-2 underline" onClick={() => void loadThreads()}>重试</button></span>}</label>}
        {loading ? <p role="status" className="mb-5 text-slate-500">正在加载画像…</p> : scope === "thread" && !threadId ? <p className="mb-5 text-slate-500">选择一个会话后查看或编辑它的研究偏好。</p> : null}
        <fieldset disabled={!ready || loading || busy} className="grid gap-5 disabled:opacity-70">
          {(["directions", "methods", "datasets"] as const).map((field) => <label className="grid gap-2 text-sm" key={field}><span className="font-medium">{fieldNames[field]}</span><input className="rounded-md border border-slate-300 px-3 py-2 outline-none focus:border-teal-600" onChange={(event) => setDraft((current) => ({ ...current, [field]: event.target.value }))} value={draft[field]} /></label>)}
          <label className="grid gap-2 text-sm"><span className="font-medium">约束条件</span><textarea className="min-h-24 rounded-md border border-slate-300 px-3 py-2 outline-none focus:border-teal-600" onChange={(event) => setDraft((current) => ({ ...current, constraints: event.target.value }))} value={draft.constraints} /></label>
        </fieldset>
        {error && <div role="alert" className="mt-5 rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">{error}{!ready && <button type="button" className="ml-3 underline" disabled={loading} onClick={() => void load()}>重试加载</button>}</div>}
        {status && <p role="status" className="mt-5 text-sm text-teal-800">{status}</p>}
        <button className="mt-6 inline-flex items-center gap-2 rounded-md bg-neutral-900 px-4 py-2 text-sm font-medium text-white disabled:opacity-60" disabled={!ready || loading || busy || (scope === "thread" && !threadId)} onClick={() => void save()} type="button"><Save size={16} />{busy ? "正在保存…" : "保存画像"}</button>
      </div>
    </div>
    {!!suggestions.length && <section className="workspace-panel mt-5 p-6"><h2 className="section-heading">待确认画像建议</h2><div className="mt-4 space-y-3">{suggestions.map((suggestion) => <div className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-slate-200 px-3 py-2" key={suggestion.id}><div className="min-w-0 text-sm"><span className="font-medium">{fieldNames[suggestion.field] ?? suggestion.field}</span><span className="ml-2 text-slate-600">{Array.isArray(suggestion.value) ? suggestion.value.join("、") : String(suggestion.value ?? "")}</span>{suggestion.reason && <p className="mt-1 text-xs text-slate-500">{suggestion.reason}</p>}</div><div className="flex gap-2"><button className="rounded border border-slate-300 px-3 py-1.5 text-xs" disabled={busy} onClick={() => void decideSuggestion(suggestion.id, "apply")} type="button">应用</button><button className="rounded border border-slate-300 px-3 py-1.5 text-xs" disabled={busy} onClick={() => void decideSuggestion(suggestion.id, "ignore")} type="button">忽略</button></div></div>)}</div></section>}
  </main>;
}

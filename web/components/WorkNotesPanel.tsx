"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import type { WorkNote, WorkNoteRevision } from "@/lib/types";
import ChapterProgressEditor from "./ChapterProgressEditor";
import StructuredMemoryPanel from "./StructuredMemoryPanel";

const button = "rounded border border-slate-300 px-3 py-2 text-sm hover:bg-slate-50 disabled:opacity-50";

export default function WorkNotesPanel({ projectId, refreshKey, onDirtyChange }: { projectId: string; refreshKey?: string; onDirtyChange?: (dirty: boolean) => void }) {
  const [note, setNote] = useState<WorkNote | null>(null);
  const [content, setContent] = useState("");
  const [baseRevision, setBaseRevision] = useState(0);
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [revisions, setRevisions] = useState<WorkNoteRevision[]>([]);
  const [structuredDirty, setStructuredDirty] = useState(false);
  const [chapterEdits, setChapterEdits] = useState<Set<string>>(new Set());
  const chapterDirty = useCallback((id: string, changed: boolean) => setChapterEdits(current => {
    if (current.has(id) === changed) return current;
    const next = new Set(current); if (changed) next.add(id); else next.delete(id); return next;
  }), []);
  const dirtyRef = useRef(false);
  const projectRef = useRef(projectId);
  const refreshRequest = useRef(0);
  projectRef.current = projectId;

  const refresh = useCallback(async () => {
    const requestId = ++refreshRequest.current;
    try {
      const loaded = await api.getWorkNote(projectId);
      if (projectRef.current !== projectId || refreshRequest.current !== requestId) return;
      setNote(loaded);
      if (!dirtyRef.current) { setContent(loaded.content); setBaseRevision(loaded.revision); }
    } catch (cause) { if (projectRef.current === projectId) setError(cause instanceof Error ? cause.message : "工作笔记加载失败"); }
  }, [projectId]);

  useEffect(() => {
    dirtyRef.current = false; setDirty(false); setStructuredDirty(false); setChapterEdits(new Set()); setNote(null); setContent(""); setRevisions([]); setError("");
    void refresh();
    const timer = window.setInterval(() => void refresh(), 10000);
    return () => window.clearInterval(timer);
  }, [refresh]);
  useEffect(() => { if (refreshKey) void refresh(); }, [refreshKey, refresh]);
  useEffect(() => { onDirtyChange?.(dirty || structuredDirty || chapterEdits.size > 0); }, [dirty, structuredDirty, chapterEdits, onDirtyChange]);
  useEffect(() => {
    const warn = (event: BeforeUnloadEvent) => { if (dirty || structuredDirty || chapterEdits.size) event.preventDefault(); };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty, structuredDirty, chapterEdits]);

  async function save() {
    setBusy(true); setError("");
    try {
      const saved = await api.saveWorkNote(projectId, baseRevision, content);
      if (projectRef.current !== projectId) return;
      dirtyRef.current = false; setDirty(false); setBaseRevision(saved.revision); setContent(saved.content);
      await refresh();
    } catch (cause) { if (projectRef.current === projectId) setError(cause instanceof Error ? cause.message : "保存失败，编辑内容已保留"); }
    finally { if (projectRef.current === projectId) setBusy(false); }
  }

  return <section className="mb-5 rounded-lg border border-slate-200 bg-white p-4">
    <div className="flex flex-wrap items-center justify-between gap-2 pr-6"><h2 className="font-semibold">项目工作笔记</h2>
      <span className="text-xs text-slate-500">revision {note?.revision ?? "加载中"} · {note?.sync_status === "synced" ? "已同步" : "工作笔记尚未同步"}</span></div>
    <p className="mt-2 text-xs text-slate-500">保存研究思路与章节进展，正文以论文草稿为准。人工编辑优先保留；自动建议需要确认。</p>
    {note?.draft_reference?.main_file && <p className="mt-2 text-xs text-teal-800">正文长期记忆：{note.draft_reference.main_file} 及其引用文件 · 草稿修订 {note.current_draft_revision ?? "初始版本"}</p>}
    {note?.chapters_stale && <p role="status" className="mt-2 text-xs text-amber-800">章节笔记落后于当前草稿，正在等待同步。讨论正文以当前任务固定的草稿修订为准。</p>}
    {note?.draft_reference?.warnings?.map((warning, index) => <p className="mt-1 text-xs text-amber-800" key={index}>{warning}</p>)}
    {note?.chapters?.map(chapter => <ChapterProgressEditor key={`${projectId}:${chapter.id}`} chapter={chapter} noteRevision={note.revision} draftRevision={note.current_draft_revision ?? null} disabled={busy || dirty || !!note.chapters_stale} onDirtyChange={chapterDirty} onSave={async (id, payload) => {
      const savingProject = projectId; setBusy(true); setError("");
      try { await api.saveChapterProgress(savingProject, id, payload); if (projectRef.current === savingProject) await refresh(); }
      catch (cause) { if (projectRef.current === savingProject) setError(cause instanceof Error ? cause.message : "章节进度保存失败，编辑已保留"); throw cause; }
      finally { setBusy(false); }
    }} />)}
    {note?.sync_status && note.sync_status !== "synced" && <p role="status" className="mt-2 rounded bg-amber-50 p-2 text-sm text-amber-900">工作笔记尚未同步，已生成的候选稿仍可审阅。</p>}
    <StructuredMemoryPanel key={projectId} projectId={projectId} refreshKey={refreshKey} onDirtyChange={setStructuredDirty} freeNotes={<>
    <textarea aria-label="项目工作笔记内容" className="mt-3 min-h-56 w-full rounded border border-slate-300 p-3 font-mono text-sm" value={content} disabled={busy || !note || chapterEdits.size > 0}
      onChange={(event) => { dirtyRef.current = true; setDirty(true); setContent(event.target.value); }} />
    {dirty && <p className="text-xs text-amber-900">有未保存的编辑（基础 revision {baseRevision}）。异步刷新不会覆盖编辑内容。</p>}
    {dirty && note && note.revision !== baseRevision && <p role="status" className="mt-2 text-sm text-amber-900">服务器已有更新，保存时会检查版本冲突。请核对最新历史再合并。</p>}
    <div className="mt-2 flex flex-wrap gap-2"><button className={button} type="button" disabled={busy || !dirty || !note} onClick={() => void save()}>保存工作笔记</button>
      <button className={button} type="button" onClick={() => void refresh()}>刷新同步状态</button>
      {dirty && <button className={button} type="button" onClick={() => { if (window.confirm("放弃未保存的工作笔记编辑并加载最新版本？")) { dirtyRef.current = false; setDirty(false); void refresh(); } }}>加载最新笔记并放弃编辑</button>}
      <button className={button} type="button" onClick={() => { const historyProject = projectId; void api.listWorkNoteRevisions(projectId).then(value => { if (projectRef.current === historyProject) setRevisions(value); }).catch(cause => { if (projectRef.current === historyProject) setError(String(cause.message ?? cause)); }); }}>查看笔记历史</button></div>
    {note && <details className="mt-3 text-xs"><summary>当前笔记来源</summary><pre className="overflow-auto whitespace-pre-wrap p-2">{JSON.stringify(note.sources, null, 2)}</pre></details>}
    {note?.update_jobs?.map((job) => <div key={job.id} className="mt-2 rounded border bg-slate-50 p-2 text-xs">
      <p>{job.status} · 来源事件 {job.source_event_id} · 尝试 {job.attempts} 次</p>{job.error && <p className="mt-1 text-amber-900">{job.error}</p>}
      <details className="mt-1"><summary>更新来源</summary><pre className="whitespace-pre-wrap">{JSON.stringify(job.sources, null, 2)}</pre></details>
      {["failed", "retry_pending"].includes(job.status) && <button type="button" className={`${button} mt-2`} disabled={busy} onClick={() => { setBusy(true); void api.retryWorkNoteJob(job.id).then(refresh).catch((cause) => setError(String(cause.message ?? cause))).finally(() => setBusy(false)); }}>仅重试笔记同步</button>}
    </div>)}
    {revisions.map((revision) => <details key={revision.revision} className="mt-2 rounded border p-2 text-xs"><summary>revision {revision.revision} · {revision.author} · {revision.status} · {new Date(revision.created_at).toLocaleString()}</summary>
      <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap">{revision.content}</pre><pre className="mt-2 whitespace-pre-wrap">{JSON.stringify(revision.sources, null, 2)}</pre></details>)}
    </>} />
    {error && <p role="alert" className="mt-3 rounded bg-amber-50 p-2 text-sm text-amber-900">{error}</p>}
  </section>;
}

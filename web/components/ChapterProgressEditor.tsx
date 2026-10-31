"use client";

import { useEffect, useState } from "react";
import type { ChapterProgress, ChapterProgressEdit } from "@/lib/types";

const statuses = ["未开始", "提纲", "初稿", "修改中", "待核对", "待复核", "已确认"];

export default function ChapterProgressEditor({ chapter, noteRevision, draftRevision, disabled, onSave, onDirtyChange }: {
  chapter: ChapterProgress; noteRevision: number; draftRevision: number | null; disabled: boolean;
  onSave: (id: string, payload: ChapterProgressEdit) => Promise<void>; onDirtyChange: (id: string, dirty: boolean) => void;
}) {
  const [form, setForm] = useState(chapter), [base, setBase] = useState(noteRevision), [dirty, setDirty] = useState(false);
  const [sourceRevision, setSourceRevision] = useState(draftRevision);
  useEffect(() => { if (!dirty) { setForm(chapter); setBase(noteRevision); setSourceRevision(draftRevision); } }, [chapter, noteRevision, draftRevision, dirty]);
  useEffect(() => { onDirtyChange(chapter.id, dirty); return () => onDirtyChange(chapter.id, false); }, [chapter.id, dirty, onDirtyChange]);
  return <details className="mt-3 rounded border border-slate-200 p-3" aria-label={`章节进度 ${chapter.title}`}>
    <summary className="cursor-pointer text-sm font-medium">{chapter.title} <span className="ml-2 text-xs text-slate-500">{chapter.removed ? "已从草稿移除" : chapter.status}{dirty ? " · 未保存" : ""}</span></summary>
    <p className="mt-2 text-xs text-slate-500">{chapter.path}:{chapter.line} · 依据草稿修订 {chapter.source_revision ?? "初始版本"}。正文按需从草稿读取。</p>
    {!chapter.removed && <label className="mt-3 block text-xs">完成状态<select aria-label={`${chapter.title} 完成状态`} value={form.status} disabled={disabled} className="ml-2 rounded border p-1" onChange={(event) => { setForm({ ...form, status: event.target.value }); setDirty(true); }}>{statuses.map(status => <option key={status}>{status}</option>)}</select></label>}
    {([["thinking", "写作思路"], ["completed", "已完成"], ["remaining", "待完成与核对"], ["next_action", "下一步"]] as const).map(([key, label]) => <label className="mt-2 block text-xs" key={key}>{label}<textarea aria-label={`${chapter.title} ${label}`} maxLength={4000} disabled={disabled || chapter.removed} className="mt-1 min-h-16 w-full rounded border p-2 text-sm" value={form[key]} onChange={(event) => { setForm({ ...form, [key]: event.target.value }); setDirty(true); }} /></label>)}
    {!chapter.removed && <><p className="mt-2 text-xs text-slate-500">自动状态依据章节结构和待补标记提出；“已确认”由你确认，不代表编译或正式稿验收通过。</p>
      {dirty && base !== noteRevision && <p role="status" className="mt-2 text-xs text-amber-800">笔记已有更新，请重新加载本章后再保存。</p>}
      <button type="button" className="mt-2 rounded border px-3 py-2 text-xs disabled:opacity-40" disabled={disabled || !dirty} onClick={() => void onSave(chapter.id, { base_revision: base, draft_revision: sourceRevision, status: form.status, thinking: form.thinking, completed: form.completed, remaining: form.remaining, next_action: form.next_action }).then(() => setDirty(false)).catch(() => {})}>保存本章进度</button>
      {dirty && <button type="button" className="ml-2 text-xs underline" onClick={() => setDirty(false)}>放弃本章编辑</button>}</>}
  </details>;
}

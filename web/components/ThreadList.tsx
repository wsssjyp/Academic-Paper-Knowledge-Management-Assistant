"use client";

import { useEffect, useRef, useState } from "react";
import type { Thread, WorkspaceProject } from "@/lib/types";

export default function ThreadList({ threads, projects, selected, archived, busy, onSelect, onUpdate, onDelete, onCopy }: {
  threads: Thread[]; projects: WorkspaceProject[]; selected: string | null; archived: boolean; busy: boolean;
  onSelect: (id: string) => void; onUpdate: (updates: { title?: string; archived?: boolean }, id: string) => Promise<boolean | undefined>;
  onDelete: (thread: Thread) => Promise<void>; onCopy: (thread: Thread) => void;
}) {
  const [query, setQuery] = useState("");
  const [menu, setMenu] = useState<string | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [title, setTitle] = useState("");
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const close = (event: PointerEvent) => { if (!root.current?.contains(event.target as Node)) setMenu(null); };
    document.addEventListener("pointerdown", close);
    return () => document.removeEventListener("pointerdown", close);
  }, []);
  const filtered = threads.filter((thread) => `${thread.title} ${projects.find((project) => project.id === thread.project_id)?.name ?? ""}`.toLowerCase().includes(query.toLowerCase()));
  return <div ref={root} className="min-h-0 flex-1 space-y-1 overflow-y-auto px-2" onKeyDown={(event) => { if (event.key === "Escape") { setMenu(null); setEditing(null); } }}>
    <input type="search" aria-label="搜索会话" placeholder="搜索会话或项目" className="mb-2 w-full rounded border px-3 py-2 text-sm" value={query} onChange={(event) => setQuery(event.target.value)} />
    {filtered.map((thread) => <div key={thread.id} className={`relative rounded-lg ${selected === thread.id ? "bg-neutral-200" : "hover:bg-slate-50"}`} onContextMenu={(event) => { event.preventDefault(); setMenu(thread.id); }}>
      <div className="flex items-center">
        {editing === thread.id ? <form className="min-w-0 flex-1 p-2" onSubmit={(event) => { event.preventDefault(); if (title.trim()) void onUpdate({ title: title.trim() }, thread.id).then((saved) => { if (saved) setEditing(null); }); }}><input autoFocus aria-label="会话名称" className="w-full rounded border p-2 text-sm" value={title} onChange={(event) => setTitle(event.target.value)} /><button disabled={busy || !title.trim()} className="p-2 text-xs" type="submit">保存名称</button><button type="button" className="p-2 text-xs" onClick={() => setEditing(null)}>取消</button></form> : <button onClick={() => onSelect(thread.id)} className="min-w-0 flex-1 px-3 py-3 text-left text-sm" title={thread.title}><p className="truncate font-medium">{thread.title === "Untitled thread" ? "新研究对话" : thread.title}</p><p className="mt-1 truncate text-xs text-slate-500">{projects.find((project) => project.id === thread.project_id)?.name ?? "未绑定项目"} · {new Date(thread.updated_at).toLocaleDateString()}</p></button>}
        <button type="button" aria-label={`${thread.title}的更多操作`} aria-expanded={menu === thread.id} className="shrink-0 px-3 py-3" onClick={() => setMenu(menu === thread.id ? null : thread.id)}>⋯</button>
      </div>
      {menu === thread.id && <div aria-label={`${thread.title}的操作`} className="mx-2 mb-2 rounded border bg-white p-1 text-sm shadow-lg">
        {!thread.archived_at && <button className="block w-full p-2 text-left" disabled={busy} onClick={() => { setEditing(thread.id); setTitle(thread.title); setMenu(null); }}>重命名</button>}
        <button className="block w-full p-2 text-left" onClick={() => { onCopy(thread); setMenu(null); }}>复制会话链接</button>
        <button className="block w-full p-2 text-left disabled:opacity-50" disabled={busy || !!thread.active_run_id} title={thread.active_run_id ? "请先结束运行并处理排队请求" : "将检查此会话的运行和排队状态"} onClick={() => { setMenu(null); void onUpdate({ archived: !thread.archived_at }, thread.id); }}>{thread.archived_at ? "恢复会话" : "归档会话"}</button>
        {!!thread.archived_at && <button className="block w-full p-2 text-left text-rose-700" disabled={busy} onClick={() => { setMenu(null); void onDelete(thread); }}>删除会话</button>}
      </div>}
    </div>)}
    {!filtered.length && <p className="p-3 text-sm text-slate-500">{query ? "没有匹配的会话" : archived ? "没有归档会话" : "还没有研究会话"}</p>}
  </div>;
}

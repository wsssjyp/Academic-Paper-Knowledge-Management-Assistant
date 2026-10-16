"use client";

import { Suspense, useCallback, useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import WorkspacePanel from "@/components/WorkspacePanel";
import WorkNotesPanel from "@/components/WorkNotesPanel";
import type { WorkspaceRunOptions } from "@/lib/types";

function DraftWorkspace() {
  const initialProjectId = useSearchParams().get("project_id") ?? undefined;
  const [projectId, setProjectId] = useState("");
  const [notesDirty, setNotesDirty] = useState(false);
  const onOptions = useCallback((options: WorkspaceRunOptions) => setProjectId(options.project_id ?? ""), []);
  useEffect(() => { document.title = "论文草稿与工作笔记 · 论文助手"; }, []);
  return <main className="mx-auto max-w-7xl px-5 py-7">
    <h1 className="mb-2 text-xl font-semibold">论文草稿与工作笔记</h1>
    <p className="mb-5 text-sm text-slate-500">编辑正式正文、审阅候选修改并核对版本历史。保存正文会创建新的正式版本。</p>
    <WorkspacePanel initialProjectId={initialProjectId} onOptionsChange={onOptions} run={null} canSwitchProject={() => !notesDirty || window.confirm("工作笔记尚未保存，是否切换项目？")} />
    {projectId && <WorkNotesPanel key={projectId} projectId={projectId} onDirtyChange={setNotesDirty} />}
  </main>;
}

export default function DraftPage() {
  return <Suspense fallback={<p className="p-5 text-sm text-slate-500">加载项目工作区…</p>}><DraftWorkspace /></Suspense>;
}

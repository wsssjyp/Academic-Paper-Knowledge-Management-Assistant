"use client";

import { useCallback, useEffect, useState } from "react";
import { api, type SharedFile, type SandboxStatus, type ProjectInstructions } from "@/lib/api";
import Markdown from "./Markdown";

const labels: Record<string, string> = { disabled: "沙箱尚未启用", absent: "等待预热", warm: "环境已就绪", prepared: "环境已就绪", ready: "环境已就绪", queued: "等待可用环境", recovering: "正在恢复", unknown: "操作结果未知，请协调恢复", quarantined: "环境已隔离", preparing: "正在预热", idle: "环境空闲", active: "任务运行中", running: "正在执行", succeeded: "已完成", failed: "失败", cancelled: "已取消", reconciled: "协调恢复已完成" };

export default function SandboxPanel({ projectId, prewarm = true, onStatusChange }: { projectId?: string; prewarm?: boolean; onStatusChange?: (status: SandboxStatus) => void }) {
  const [status, setStatus] = useState<SandboxStatus | null>(null), [files, setFiles] = useState<SharedFile[]>([]);
  const [instructions, setInstructions] = useState<ProjectInstructions | null>(null), [content, setContent] = useState("");
  const [preview, setPreview] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState("");
  const [rename, setRename] = useState<SharedFile | null>(null), [target, setTarget] = useState("");
  const [tasks, setTasks] = useState<Array<{ id: string; status: string; summary: string }>>([]);
  useEffect(() => { if (status) onStatusChange?.(status); }, [status, onStatusChange]);
  const refresh = useCallback(async () => {
    const next = await api.sandboxStatus(); setStatus(next);
    if (next.status !== "disabled") setFiles(await api.sharedFiles());
  }, []);
  useEffect(() => {
    let live = true;
    // Prewarming is intentionally detached from the page's primary loading path.
    void (prewarm ? api.prepareSandbox() : api.sandboxStatus()).then((next) => { if (live) { setStatus(next); if (next.status !== "disabled") void refresh().catch((cause) => setError(String(cause))); } }).catch((cause) => { if (live) setError(String(cause)); });
    const timer = window.setInterval(() => { if (live) void refresh().catch((cause) => setError(String(cause))); }, 10000);
    return () => { live = false; window.clearInterval(timer); };
  }, [prewarm, refresh]);
  useEffect(() => {
    let live = true; setInstructions(null); setContent("");
    if (projectId && status && status.status !== "disabled") void api.projectInstructions(projectId).then((next) => { if (live) { setInstructions(next); setContent(next.content); } }).catch((cause) => { if (live) setError(String(cause)); });
    return () => { live = false; };
  }, [projectId, status?.status === "disabled", status === null]); // Keep unsaved text across ordinary polling.
  useEffect(() => {
    if (!projectId || !status || status.status === "disabled") return;
    let live = true;
    const poll = () => void api.sandboxSubtasks(projectId).then((next) => { if (live) setTasks(next); }).catch((cause) => { if (live) setError(String(cause)); });
    poll(); const timer = window.setInterval(poll, 10000);
    return () => { live = false; window.clearInterval(timer); };
  }, [projectId, status?.status]);
  async function act(action: () => Promise<unknown>) { setBusy(true); setError(""); try { await action(); await refresh(); } catch (cause) { setError(String(cause)); } finally { setBusy(false); } }
  return <details className="my-3 rounded-lg border bg-white p-3 text-xs"><summary className="cursor-pointer font-medium">共享工作区 · {status ? labels[status.status] ?? status.status : "正在预热"}</summary>
    {error && <p role="alert" className="my-2 text-amber-800">{error}</p>}
    {status && status.status !== "disabled" && <div className="mt-3 space-y-3">
      {status.logical_id && <p className="break-all text-slate-500">环境 {status.logical_id} · generation {status.generation}</p>}
      <div className="flex gap-3"><button disabled={busy} onClick={() => void act(() => api.prepareSandbox())}>准备环境</button><button disabled={busy} onClick={() => void act(async () => { const result = await api.sandboxAction("reconcile"); if (result.status === "unknown") setError("仍有操作结果未知，需要管理员核对实例与操作记录；未自动重建环境或重放命令。"); })}>协调恢复</button><button disabled={busy} onClick={() => { if (window.confirm("回收执行环境？持久文件会保留。")) void act(() => api.sandboxAction("recycle")); }}>回收环境</button></div>
      <p className="text-slate-500">公共文件在你的会话之间共享。任务执行时，人工修改可能被拒绝。</p>
      {tasks.length > 0 && <section aria-label="子任务状态"><h3 className="font-semibold">异步子任务</h3>{tasks.map((task) => <p className="my-2 break-words" key={task.id}>{task.id.slice(0, 8)} · {labels[task.status] ?? task.status}{task.summary ? `：${task.summary}` : ""}</p>)}</section>}
      <input aria-label="上传共享文件" type="file" disabled={busy} onChange={(event) => { const file = event.target.files?.[0]; if (file) { const previous = files.find((item) => item.path === file.name); if (!previous || window.confirm("覆盖已有共享文件？")) void act(() => api.uploadShared(file, file.name, previous?.version)); } event.target.value = ""; }} />
      {files.map((file) => <div key={file.path} className="flex flex-wrap items-center gap-2 border-b py-2"><a className="min-w-0 flex-1 break-all text-teal-800 underline" href={api.sharedDownload(file.path)}>{file.path}</a><span>{file.size_bytes} B</span><button disabled={busy} onClick={() => { setRename(file); setTarget(file.path); }}>重命名</button><button disabled={busy} onClick={() => { if (window.confirm(`删除共享文件 ${file.path}？`)) void act(() => api.deleteShared(file)); }}>删除</button></div>)}
      {rename && <form onSubmit={(event) => { event.preventDefault(); void act(async () => { await api.renameShared(rename, target); setRename(null); }); }}><input aria-label="共享文件新路径" value={target} onChange={(event) => setTarget(event.target.value)} className="w-full rounded border p-2" /><button disabled={busy || !target}>确认重命名</button><button type="button" onClick={() => setRename(null)}>取消</button></form>}
      {instructions && projectId && <section className="space-y-2 border-t pt-3"><h3 className="font-semibold">项目指令 AGENTS.md</h3><p className="text-slate-500">{instructions.notice}</p><textarea aria-label="项目指令" className="min-h-32 w-full rounded border p-2" value={content} onChange={(event) => setContent(event.target.value)} /><div className="flex gap-3"><button onClick={() => setPreview(!preview)}>预览</button><button disabled={busy} onClick={() => void act(async () => setInstructions(await api.saveInstructions(projectId, content, instructions.revision)))}>保存草稿</button><button disabled={busy || !instructions.revision || content !== instructions.content} onClick={() => { if (instructions.revision && window.confirm("确认将当前草稿发布为项目指令？发布后应用于新任务。")) void act(async () => setInstructions(await api.publishInstructions(projectId, instructions.revision!))); }}>确认发布</button></div>{preview && <Markdown>{content}</Markdown>}<p className="break-all text-slate-500">已发布版本：{instructions.published?.version ?? "尚未发布"}</p></section>}
    </div>}
  </details>;
}

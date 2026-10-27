"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, type SandboxStatus } from "@/lib/api";
import type { DraftImport, ProjectDraft, Run, WorkspaceCandidate, WorkspaceProject, WorkspaceRunOptions, WorkspaceVersion } from "@/lib/types";
import { ChangeSet, Text } from "@codemirror/state";
import { presentableDiff } from "@codemirror/merge";
import LatexEditor from "./LatexEditor";
import ResearchChat from "./ResearchChat";
import ProjectSkillsPanel from "./ProjectSkillsPanel";
import WorkNotesPanel from "./WorkNotesPanel";
import SandboxPanel from "./SandboxPanel";
import PdfPreview from "./PdfPreview";

const button = "rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs hover:bg-slate-50 disabled:opacity-40";
const active = (run: Run | null) => !!run && !run.done && !["failed", "cancelled", "completed", "succeeded"].includes(run.status);
type CompileResult = { draft_revision?: number | null; version_id?: string; candidate_id?: string | null; main_file?: string; output?: string; diagnostics?: Array<{ path: string; line: number; message: string }> };
function equalMap(left: Record<string, unknown>, right: Record<string, unknown>): boolean {
  const keys = Object.keys(left);
  return keys.length === Object.keys(right).length && keys.every((key) => key in right && (typeof left[key] === "object" && left[key] !== null ? equalMap(left[key] as Record<string, unknown>, (right[key] ?? {}) as Record<string, unknown>) : left[key] === right[key]));
}
type FormalVersion = WorkspaceVersion & { main_file?: string; assets?: ProjectDraft["assets"] };
type Conflict = { path: string; current: string; incoming: string; base: string; candidate_id: string };

export default function DraftWorkbench({ initialProjectId }: { initialProjectId?: string }) {
  const [projects, setProjects] = useState<WorkspaceProject[]>([]), [projectId, setProjectId] = useState(initialProjectId ?? "");
  const [sandboxStatus, setSandboxStatus] = useState<SandboxStatus | null>(null);
  const [instructionsDirty, setInstructionsDirty] = useState(false);
  const [acceptPreview, setAcceptPreview] = useState<ProjectDraft | null>(null);
  const [conflictError, setConflictError] = useState(false);
  const [selection, setSelection] = useState<{ start: number; end: number } | null>(null);
  const [savedAt, setSavedAt] = useState("");
  const compileRequest = useRef<{ project: string; revision: number; main: string; key: string } | null>(null);
  const [formalMain, setFormalMain] = useState("");
  const [formalAssets, setFormalAssets] = useState<ProjectDraft["assets"]>({});
  const [draft, setDraft] = useState<ProjectDraft | null>(null), [files, setFiles] = useState<Record<string, string>>({}), [main, setMain] = useState("");
  const [assets, setAssets] = useState<ProjectDraft["assets"]>({});
  const [baseFiles, setBaseFiles] = useState<Record<string, string>>({}), [agentFiles, setAgentFiles] = useState<Record<string, string>>({});
  const [path, setPath] = useState(""), [treeOpen, setTreeOpen] = useState(true), [view, setView] = useState("code"), [split, setSplit] = useState(52);
  const [refreshKey, setRefreshKey] = useState(0);
  const notifyWorkspace = useCallback(() => setRefreshKey((current) => current + 1), []);
  const [chatOpen, setChatOpen] = useState(false), [auxiliary, setAuxiliary] = useState(false), [notesDirty, setNotesDirty] = useState(false), [writing, setWriting] = useState(true);
  const [rangeStart, setRangeStart] = useState(""), [rangeEnd, setRangeEnd] = useState("");
  const [resourceConflicts, setResourceConflicts] = useState<Array<{ path: string; current: ProjectDraft["assets"][string] | undefined; incoming: ProjectDraft["assets"][string] | undefined }>>([]);
  const [pending, setPending] = useState<WorkspaceCandidate[]>([]), [conflicts, setConflicts] = useState<Conflict[]>([]), [resolved, setResolved] = useState<Set<string>>(new Set());
  const [importPlan, setImportPlan] = useState<DraftImport | null>(null), [importMain, setImportMain] = useState(""), [overwrite, setOverwrite] = useState(false);
  const [replaceDefaults, setReplaceDefaults] = useState(false);
  const [compilation, setCompilation] = useState<Run | null>(null), [successful, setSuccessful] = useState<Run | null>(null);
  const [versions, setVersions] = useState<WorkspaceVersion[]>([]), [historyFiles, setHistoryFiles] = useState<Record<string, string> | null>(null);
  const [jump, setJump] = useState<{ line: number; token: number } | null>(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [notice, setNotice] = useState(""), [remoteChanged, setRemoteChanged] = useState(false);
  const agentFilesRef = useRef(agentFiles); agentFilesRef.current = agentFiles;
  const projectRef = useRef(projectId), dirtyRef = useRef(false), draftRef = useRef(draft), filesRef = useRef(files), mainRef = useRef(main), assetsRef = useRef(assets);
  const operation = useRef(false), loadToken = useRef(0), pane = useRef<HTMLDivElement>(null);
  const dirty = !!draft && (!equalMap(files, draft.files) || main !== (draft.main_file ?? "") || !equalMap(assets, draft.assets ?? {}));
  const formalChanged = dirty || !equalMap(files, baseFiles) || main !== formalMain || !equalMap(assets, formalAssets) || !!draft?.candidate_ids.length;
  const sandboxAvailable = !!sandboxStatus && ["warm", "prepared", "ready", "idle", "active", "running"].includes(sandboxStatus.status);
  projectRef.current = projectId; dirtyRef.current = dirty; draftRef.current = draft; filesRef.current = files; mainRef.current = main; assetsRef.current = assets;
  const apply = useCallback((next: ProjectDraft, origin: "reset" | "agent" | "human" = "reset") => {
    const previous = draftRef.current;
    const nextAgent = origin === "reset" ? next.files : Object.fromEntries(Object.entries(next.files).map(([name, text]) => {
      const knownAgent = agentFilesRef.current[name] ?? "";
      if (origin === "human") return [name, knownAgent];
      const oldText = previous?.files[name] ?? "";
      const mapping = (before: string, after: string) => ChangeSet.of(presentableDiff(before, after, { timeout: 40 }).map((change) => ({ from: change.fromA, to: change.toA, insert: after.slice(change.fromB, change.toB) })), before.length);
      return [name, mapping(oldText, text).map(mapping(oldText, knownAgent)).apply(Text.of(knownAgent.split("\n"))).toString()];
    }));
    setDraft(next); draftRef.current = next; setFiles(next.files); filesRef.current = next.files; setAgentFiles(nextAgent); agentFilesRef.current = nextAgent; setAssets(next.assets ?? {}); setMain(next.main_file ?? ""); setConflicts((next.conflicts ?? []) as Conflict[]); setResolved(new Set()); setResourceConflicts([]); setRemoteChanged(false); setPath((current) => current in next.files ? current : next.main_file || Object.keys(next.files)[0] || ""); }, []);
  function safelyApply(next: ProjectDraft, previousFiles: Record<string, string>, previousMain: string, previousAssets: ProjectDraft["assets"], origin: "reset" | "agent" | "human" = "reset") {
    if (filesRef.current === previousFiles && mainRef.current === previousMain && assetsRef.current === previousAssets) apply(next, origin);
    else { setRemoteChanged(true); setNotice("已收到服务器更新，正在输入的内容已保留，请合并最新修订。"); }
  }
  useEffect(() => { void api.listWorkspaces().then((loaded) => { setProjects(loaded); if (!projectRef.current) setProjectId(loaded[0]?.id ?? ""); }).catch((cause) => setError(String(cause))); }, []);
  useEffect(() => {
    const token = ++loadToken.current; setDraft(null); setFiles({}); setAssets({}); setPending([]); setCompilation(null); setSuccessful(null); setError(""); setHistoryFiles(null); setNotesDirty(false); setInstructionsDirty(false); setAcceptPreview(null); setSelection(null); setSavedAt(""); compileRequest.current = null;
    if (!projectId) return;
    void Promise.all([api.getProjectDraft(projectId), api.listWorkspaceFiles(projectId), api.latestCompilation(projectId), api.listWorkspaceVersions(projectId)]).then(([next, formal, latest, history]) => { if (token !== loadToken.current) return; apply(next); const base = history.find((version) => version.id === next.base_version_id) as FormalVersion | undefined; setFormalMain(base?.main_file || (formal.some((file) => file.path === "main.tex") ? "main.tex" : formal.find((file) => file.path.endsWith(".tex"))?.path || "")); setFormalAssets(base?.assets ?? {}); setBaseFiles(Object.fromEntries(formal.map((file) => [file.path, file.content]))); setCompilation(latest.latest); setSuccessful(latest.last_successful); setVersions(history); }).catch((cause) => { if (token === loadToken.current) setError(String(cause)); });
  }, [projectId, apply]);
  useEffect(() => {
    const before = (event: BeforeUnloadEvent) => { if (dirtyRef.current || notesDirty || instructionsDirty) event.preventDefault(); };
    const leave = (event: MouseEvent) => { const target = (event.target as HTMLElement).closest("a[href]"); if (target && (dirtyRef.current || notesDirty || instructionsDirty) && !window.confirm("草稿、工作笔记或项目指令尚未保存，是否离开？")) { event.preventDefault(); event.stopPropagation(); } };
    window.addEventListener("beforeunload", before); document.addEventListener("click", leave, true);
    return () => { window.removeEventListener("beforeunload", before); document.removeEventListener("click", leave, true); };
  }, [notesDirty, instructionsDirty]);
  // Candidate writes become visible before their containing run completes. Never replace local edits.
  useEffect(() => {
    if (!projectId) return;
    let live = true, polling = false;
    const poll = async () => {
      if (polling || operation.current || !draftRef.current) return;
      polling = true;
      try {
        const [candidates, latest] = await Promise.all([api.listWorkspaceCandidates(projectId), api.latestCompilation(projectId)]);
        if (!live || projectRef.current !== projectId || operation.current) return;
        setCompilation(latest.latest); setSuccessful(latest.last_successful);
        const unseen = candidates.filter((candidate) => candidate.status === "pending" && !draftRef.current?.candidate_ids.includes(candidate.id));
        setPending(unseen);
        const next = await api.getProjectDraft(projectId);
        if (!live || projectRef.current !== projectId || operation.current) return;
        if (next.revision !== draftRef.current?.revision) { if (dirtyRef.current) setRemoteChanged(true); else apply(next, next.candidate_ids.some((id) => !draftRef.current?.candidate_ids.includes(id)) ? "agent" : "reset"); }
        if (unseen.length && !dirtyRef.current && !operation.current) {
          operation.current = true; setBusy(true);
          try { const merged = await api.mergeDraftCandidate(projectId, draftRef.current!.revision, unseen[0].id); if (live && !dirtyRef.current) { apply(merged, "agent"); setPending((current) => current.filter((candidate) => candidate.id !== unseen[0].id)); setNotice("收到新候选，已载入草稿供审阅。"); } else if (live) setRemoteChanged(true); }
          finally { operation.current = false; setBusy(false); }
        }
      } catch (cause) { if (live) setNotice(`候选同步暂未完成：${cause instanceof Error ? cause.message : String(cause)}`); }
      finally { polling = false; }
    };
    void poll(); const timer = window.setInterval(() => void poll(), 2500);
    return () => { live = false; window.clearInterval(timer); };
  }, [projectId, apply, refreshKey]);
  useEffect(() => {
    if (!projectId || !active(compilation)) return;
    const id = compilation!.id; let live = true;
    const timer = window.setInterval(() => { void api.getCompilation(projectId, id).then(async (next) => { if (!live) return; if (!active(next)) { const latest = await api.latestCompilation(projectId); if (!live) return; setSuccessful(latest.last_successful); } setCompilation(next); }).catch((cause) => { if (live) setError(String(cause)); }); }, 1500);
    return () => { live = false; window.clearInterval(timer); };
  }, [projectId, compilation?.id, compilation?.status, compilation?.done]);

  async function act(action: () => Promise<void>) { if (operation.current) return; operation.current = true; setBusy(true); setError(""); setConflictError(false); try { await action(); } catch (cause) { setConflictError(cause instanceof ApiError && cause.status === 409 && /draft|revision|version/i.test(cause.message)); setError(cause instanceof Error ? cause.message : String(cause)); } finally { operation.current = false; setBusy(false); } }
  async function save(): Promise<ProjectDraft> {
    const saved = draftRef.current;
    if (!saved) throw new Error("请先加载草稿。");
    if (resourceConflicts.length) throw new Error("请先选择冲突资源的版本。");
    if (conflicts.some((conflict) => !resolved.has(`${conflict.candidate_id}:${conflict.path}`))) throw new Error("请逐项处理冲突后再保存。");
    if (!dirtyRef.current && !(saved.conflicts?.length)) return saved;
    const snapshotFiles = filesRef.current, snapshotMain = mainRef.current, snapshotAssets = assetsRef.current;
    const next = await api.saveProjectDraft(projectRef.current, { base_revision: saved.revision, files: snapshotFiles, main_file: snapshotMain, assets: snapshotAssets, candidate_ids: saved.candidate_ids });
    // Typing during save is retained. Only the acknowledged snapshot becomes the baseline.
    setDraft(next); draftRef.current = next; setConflicts([]); setResolved(new Set()); setSavedAt(new Date().toLocaleTimeString()); setNotice(`草稿修订 ${next.revision} 已保存`); return next;
  }
  useEffect(() => {
    const shortcut = (event: KeyboardEvent) => { if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") { event.preventDefault(); if (draftRef.current && !operation.current && (dirtyRef.current || !!draftRef.current?.conflicts.length)) void act(async () => { await save(); }); } };
    window.addEventListener("keydown", shortcut);
    return () => window.removeEventListener("keydown", shortcut);
  });
  async function compile() {
    const saved = await save();
    if (!saved.main_file || !(saved.main_file in saved.files)) throw new Error("请选择有效的主 .tex 文件。");
    if (!window.confirm(`授权本次编译？将使用草稿修订 ${saved.revision} 的全部文件与资源，以 ${saved.main_file} 为入口生成 PDF 和源码包。`)) return;
    const previous = compileRequest.current;
    if (!previous || previous.project !== projectId || previous.revision !== saved.revision || previous.main !== saved.main_file) compileRequest.current = { project: projectId, revision: saved.revision, main: saved.main_file, key: crypto.randomUUID() };
    const request = compileRequest.current!;
    const next = await api.createCompilation(projectId, { draft_revision: request.revision, main_file: request.main, idempotency_key: request.key, confirmed: true });
    compileRequest.current = null;
    if (projectRef.current !== projectId) return;
    setCompilation(next); setNotice("编译任务已提交。若请求结果未知，请先刷新状态核对，重复提交相同修订会沿用原任务。");
  }
  useEffect(() => { setSelection(null); setRangeStart(""); setRangeEnd(""); }, [path]);
  async function beforeSend(): Promise<WorkspaceRunOptions> {
    if (operation.current) throw new Error("草稿操作正在进行，请稍后再发送。");
    operation.current = true; setBusy(true);
    try { const saved = await save(); const start = Number(rangeStart), end = Number(rangeEnd); if (writing && !path) throw new Error("请先选择写作目标文件。"); if ((rangeStart || rangeEnd) && (!Number.isInteger(start) || !Number.isInteger(end) || start < 1 || end < start)) throw new Error("请填写有效的目标行范围。"); return writing ? { task_type: "writing", target_path: path, draft_revision: saved.revision, ...(rangeStart ? { target_range: { start_line: start, end_line: end } } : {}) } : {}; }
    finally { operation.current = false; setBusy(false); }
  }
  async function mergePending() { const localFiles = filesRef.current, localMain = mainRef.current, localAssets = assetsRef.current; const saved = await save(); let next = saved; for (const candidate of pending) next = await api.mergeDraftCandidate(projectId, next.revision, candidate.id); safelyApply(next, localFiles, localMain, localAssets, "agent"); setPending([]); }
  async function rebase() {
    const head = await api.getProjectDraft(projectId);
    const latest = await api.rebaseProjectDraft(projectId, head.revision), old = draftRef.current!;
    const [formal, history] = await Promise.all([api.listWorkspaceFiles(projectId), api.listWorkspaceVersions(projectId)]); const base = history.find((version) => version.id === latest.base_version_id) as FormalVersion | undefined; setFormalMain(base?.main_file || (formal.some((file) => file.path === "main.tex") ? "main.tex" : formal.find((file) => file.path.endsWith(".tex"))?.path || "")); setFormalAssets(base?.assets ?? {}); setVersions(history); setBaseFiles(Object.fromEntries(formal.map((file) => [file.path, file.content]))); const merged = { ...filesRef.current }, collisions: Conflict[] = [];
    for (const name of new Set([...Object.keys(old.files), ...Object.keys(latest.files), ...Object.keys(merged)])) {
      const original = old.files[name], local = merged[name], remote = latest.files[name];
      if (local === original) { if (remote === undefined) delete merged[name]; else merged[name] = remote; }
      else if (remote !== original && local !== remote) collisions.push({ path: name, current: local ?? "", incoming: remote ?? "", base: original ?? "", candidate_id: "concurrent" });
    }
    const mergedAssets = { ...assetsRef.current }, assetCollisions: typeof resourceConflicts = [];
    for (const name of new Set([...Object.keys(old.assets ?? {}), ...Object.keys(latest.assets ?? {}), ...Object.keys(mergedAssets)])) {
      const original = old.assets?.[name], local = mergedAssets[name], remote = latest.assets?.[name];
      if (JSON.stringify(local) === JSON.stringify(original)) { if (remote === undefined) delete mergedAssets[name]; else mergedAssets[name] = remote; }
      else if (JSON.stringify(remote) !== JSON.stringify(original) && JSON.stringify(local) !== JSON.stringify(remote)) assetCollisions.push({ path: name, current: local, incoming: remote });
    }
    setAssets(mergedAssets); setResourceConflicts(assetCollisions);
    setDraft(latest); draftRef.current = latest; setFiles(merged); setConflicts([...(latest.conflicts as Conflict[]), ...collisions]); setResolved(new Set()); setRemoteChanged(false); setNotice(collisions.length ? "已保留本地内容，请处理并发修改冲突。" : "已合并最新草稿，请检查后保存。");
  }
  function resolve(conflict: Conflict, content: string) { setFiles((current) => ({ ...current, [conflict.path]: content })); setPath(conflict.path); setResolved((current) => new Set([...current, `${conflict.candidate_id}:${conflict.path}`])); }
  function changeProject(id: string) { if ((dirty || notesDirty || instructionsDirty) && !window.confirm("草稿、工作笔记或项目指令尚未保存，是否切换项目？")) return; setProjectId(id); }
  function rename() { if (!path) return; const name = window.prompt("新的相对文件路径", path)?.trim(); if (!name || name === path) return; if (name in files || name in assets) { setError("文件路径已存在。"); return; } setFiles((current) => { const next = { ...current, [name]: current[path] }; delete next[path]; return next; }); if (main === path) setMain(name); setPath(name); }
  function addFile() { const name = window.prompt("新文件相对路径，例如 chapters/introduction.tex")?.trim(); if (!name) return; if (name in files || name in assets) { setError("文件路径已存在。"); return; } setFiles((current) => ({ ...current, [name]: "" })); setPath(name); if (!main && name.endsWith(".tex")) setMain(name); }
  const lastOutput = compilation?.output as (Run["output"] & { compile?: CompileResult }) | null;
  const successOutput = successful?.output as (Run["output"] & { compile?: CompileResult }) | null;
  const pdf = successful?.output?.artifacts?.find((artifact) => artifact.media_type === "application/pdf");
  const pdfId = pdf?.artifact_id ?? pdf?.id;
  const previewRevision = successOutput?.compile?.draft_revision;
  const stale = !!pdfId && (dirty || previewRevision == null || previewRevision !== draft?.revision || !!successOutput?.compile?.candidate_id);

  const importTexFiles = [...new Set([...Object.keys(files).filter((name) => name.endsWith(".tex") && !(replaceDefaults && importPlan?.replaceable_defaults?.includes(name))), ...(importPlan?.tex_files ?? [])])];
  return <main className="draft-workbench relative flex min-h-0 flex-col bg-white">
    <header className="flex flex-wrap items-center gap-2 border-b px-4 py-3"><h1 className="mr-2 font-semibold">论文写作工作台</h1><select aria-label="论文项目" disabled={busy || !!acceptPreview} value={projectId} onChange={(event) => changeProject(event.target.value)} className="max-w-52 rounded-lg border p-2 text-sm"><option value="">选择项目</option>{projects.map((project) => <option value={project.id} key={project.id}>{project.name}</option>)}</select><span className="text-xs text-slate-500">修订 {draft?.revision ?? "—"}{dirty ? " · 未保存" : " · 已保存"}{savedAt ? ` · ${savedAt}` : ""}</span>
      <div className="ml-auto flex flex-wrap gap-2"><button className={button} disabled={!draft || busy || (!dirty && !conflicts.length)} onClick={() => void act(async () => { await save(); })}>{busy ? "处理中…" : "保存草稿"}</button>{active(compilation) && <button className={button} onClick={() => void act(async () => { setCompilation(await api.cancelRun(compilation!.id)); })}>取消编译</button>}<button className={button} disabled={!draft || busy || !formalChanged} onClick={() => void act(async () => { const saved = await save(); setAcceptPreview(saved); })}>接受为正式版本</button><button className={button} disabled={!draft || busy || active(compilation) || !sandboxAvailable || !main || !(main in files)} title={sandboxStatus?.status === "disabled" ? "沙箱尚未启用，无法编译 PDF" : "保存当前草稿并授权本次编译"} onClick={() => void act(compile)}>编译 PDF</button><button className={button} disabled={!draft || busy || !formalChanged} onClick={() => { if (window.confirm(`放弃全部草稿文件和资源变更，恢复正式版本 ${draft?.base_version_id ?? "初始版本"}？`)) void act(async () => { const localFiles = filesRef.current, localMain = mainRef.current, localAssets = assetsRef.current; const next = await api.discardProjectDraft(projectId, draft!.revision); safelyApply(next, localFiles, localMain, localAssets); setFormalMain(next.main_file); setFormalAssets(next.assets ?? {}); }); }}>放弃变更</button><button className={button} onClick={() => setChatOpen(!chatOpen)}>项目对话</button><button className={button} onClick={() => { if (!notesDirty || window.confirm("工作笔记尚未保存，是否收起？")) setAuxiliary(!auxiliary); }}>工作笔记与历史</button></div>
    </header>
    <div className="shrink-0 px-4"><SandboxPanel projectId={projectId || undefined} onStatusChange={setSandboxStatus} onDirtyChange={setInstructionsDirty} /></div>
    {error && <div role="alert" className="flex flex-wrap items-center gap-3 border-b bg-rose-50 px-4 py-2 text-sm text-rose-800">{error}{conflictError && <button className="underline" disabled={busy} onClick={() => void act(rebase)}>读取最新修订并合并</button>}</div>}
    {notice && <p role="status" className="border-b bg-teal-50 px-4 py-2 text-xs text-teal-900">{notice}</p>}
    {(pending.length > 0 || remoteChanged) && <div className="flex items-center gap-3 border-b bg-amber-50 px-4 py-2 text-sm text-amber-900">{pending.length ? `收到 ${pending.length} 个新候选` : "草稿已有更新"}{dirty && " · 本地未保存内容已保留"}<button className="underline" disabled={busy} onClick={() => void act(pending.length ? mergePending : rebase)}>{pending.length ? "保存并合并候选" : "合并最新修订"}</button></div>}
    {!!resourceConflicts.length && <section aria-label="资源冲突" className="border-b bg-amber-50 px-4 py-3 text-xs"><h2>请选择资源版本</h2>{resourceConflicts.map((conflict) => <div className="mt-2 flex flex-wrap items-center gap-3" key={conflict.path}><span>{conflict.path}</span>{([["保留本地资源", conflict.current], ["采用服务器资源", conflict.incoming]] as const).map(([label, resource]) => <button key={label} className={button} onClick={() => { setAssets((current) => { const next = { ...current }; if (resource) next[conflict.path] = resource; else delete next[conflict.path]; return next; }); setResourceConflicts((current) => current.filter((item) => item.path !== conflict.path)); }}>{label}{!resource ? "（删除）" : ""}</button>)}</div>)}</section>}
    {!!conflicts.length && <section aria-label="草稿冲突" className="max-h-56 overflow-auto border-b bg-amber-50 px-4 py-3 text-xs"><h2 className="font-semibold">剩余 {conflicts.filter((item) => !resolved.has(`${item.candidate_id}:${item.path}`)).length} 项冲突，完成后手动保存</h2>{conflicts.map((conflict, index) => <details key={`${conflict.candidate_id}:${index}`} className="mt-2" open={!resolved.has(`${conflict.candidate_id}:${conflict.path}`)}><summary>{conflict.path} · {resolved.has(`${conflict.candidate_id}:${conflict.path}`) ? "已处理" : "待处理"}</summary><div className="grid gap-2 py-2 md:grid-cols-3"><pre className="max-h-24 overflow-auto whitespace-pre-wrap rounded border p-2">基础内容：{conflict.base}</pre><pre className="max-h-24 overflow-auto whitespace-pre-wrap rounded border p-2">当前内容：{conflict.current}</pre><pre className="max-h-24 overflow-auto whitespace-pre-wrap rounded border p-2">传入内容：{conflict.incoming}</pre></div><div className="flex gap-2"><button className={button} onClick={() => resolve(conflict, conflict.current)}>保留当前</button><button className={button} onClick={() => resolve(conflict, conflict.incoming)}>采用传入</button><button className={button} onClick={() => resolve(conflict, files[conflict.path] ?? "")}>使用编辑器内容</button></div></details>)}</section>}
    <div className="flex min-h-0 flex-1 overflow-hidden">
      <div className="flex min-w-0 flex-1 flex-col">
        <div className="flex flex-wrap items-center gap-2 border-b px-3 py-2 text-xs"><button onClick={() => setTreeOpen(!treeOpen)} className={button}>文件树</button><span className="max-w-52 truncate">{path || "选择文件"}</span><label className="ml-auto">主文件 <select aria-label="主文件" value={main} onChange={(event) => setMain(event.target.value)} className="max-w-52 rounded border p-1"><option value="">请选择</option>{Object.keys(files).filter((name) => name.endsWith(".tex")).map((name) => <option key={name}>{name}</option>)}</select></label><div className="flex gap-2 lg:hidden"><button className={button} onClick={() => setView("code")}>代码</button><button className={button} onClick={() => setView("pdf")}>PDF</button></div></div>
        <div ref={pane} className="flex min-h-0 flex-1 overflow-hidden">
          <section aria-label="代码区域" style={{ flexBasis: `${split}%` }} className={`${view === "code" ? "flex" : "hidden"} min-w-0 flex-1 lg:flex lg:flex-none`}>
            {treeOpen && <aside aria-label="项目文件树" className="w-40 shrink-0 overflow-auto border-r bg-slate-50 p-2 text-xs"><div className="mb-2 flex flex-wrap gap-1"><button className={button} disabled={!draft} onClick={addFile}>新建</button><button className={button} disabled={!path} onClick={rename}>重命名</button><button className={button} disabled={!path} onClick={() => { if (!window.confirm(`删除 ${path}？`)) return; setFiles((current) => { const next = { ...current }; delete next[path]; return next; }); if (main === path) setMain(""); setPath(""); }}>删除</button></div>{Object.keys(files).sort().map((name) => <button key={name} onClick={() => setPath(name)} className={`mb-1 block w-full break-all rounded p-2 text-left ${name === path ? "bg-neutral-200 text-slate-900" : "hover:bg-white"}`}>{name === main ? "★ " : ""}{name}</button>)}{!!Object.keys(assets).length && <h3 className="mt-3 text-slate-400">图片、字体与资源</h3>}{Object.entries(assets).map(([name, asset]) => <div key={name} className="mt-2 break-all"><span>{name}</span><button aria-label={`删除资源 ${name}`} className="ml-1 text-rose-700" onClick={() => { if (window.confirm(`从草稿移除资源 ${name}？`)) setAssets((current) => { const next = { ...current }; delete next[name]; return next; }); }}>×</button><small className="block text-slate-400">{Math.ceil(asset.size_bytes / 1024)} KB</small></div>)}<label className="mt-4 block cursor-pointer rounded-lg border border-dashed p-2 text-teal-800">导入项目文件 / ZIP<input aria-label="导入项目文件" multiple type="file" className="mt-2 w-full text-xs" accept=".tex,.bib,.cls,.sty,.bst,.txt,.md,.png,.jpg,.jpeg,.pdf,.ttf,.ttc,.otf,.zip" disabled={!draft || busy} onChange={(event) => { const incoming = Array.from(event.target.files ?? []); if (incoming.length) void act(async () => { const plan = await api.previewDraftImport(projectId, incoming); setImportPlan(plan); setImportMain(plan.tex_files.length === 1 ? plan.tex_files[0] : main); setOverwrite(false); setReplaceDefaults(!!plan.replaceable_defaults?.length); }); event.target.value = ""; }} /></label><p className="mt-2 text-xs text-slate-400">支持 LaTeX 项目 ZIP 及 TTF/TTC/OTF 字体。参考材料通过项目对话上传，技能通过技能入口管理。</p></aside>}
            <div className="flex min-w-0 flex-1 flex-col"><div className="flex gap-3 border-b px-3 py-1 text-xs text-slate-500"><span className="text-teal-800">绿色：候选 / 草稿变更</span><span className="text-amber-800">黄色：人工修改</span><span>行边 − 展开删除内容</span><button type="button" disabled={!selection} className="text-teal-800 disabled:opacity-40" onClick={() => { if (!selection) return; setRangeStart(String(selection.start)); setRangeEnd(String(selection.end)); setWriting(true); setChatOpen(true); }}>让助手修改选中内容</button></div>{path in files ? <div className="min-h-0 flex-1"><LatexEditor key={projectId} fileId={path} value={files[path]} base={baseFiles[path] ?? ""} agent={agentFiles[path] ?? ""} onChange={(content) => setFiles((current) => ({ ...current, [path]: content }))} jump={jump} onSelectionChange={setSelection} /></div> : <p className="p-5 text-sm text-slate-400">选择或新建一个文本文件开始写作。</p>}</div>
          </section>
          <div role="separator" aria-label="调整代码与 PDF 宽度" aria-orientation="vertical" tabIndex={0} className="hidden w-1.5 shrink-0 cursor-col-resize bg-slate-200 hover:bg-teal-300 lg:block" onKeyDown={(event) => { if (event.key === "ArrowLeft") setSplit((current) => Math.max(25, current - 5)); if (event.key === "ArrowRight") setSplit((current) => Math.min(75, current + 5)); }} onPointerDown={(event) => { const element = event.currentTarget; element.setPointerCapture(event.pointerId); }} onPointerMove={(event) => { if (!event.currentTarget.hasPointerCapture(event.pointerId) || !pane.current) return; const rect = pane.current.getBoundingClientRect(); setSplit(Math.max(25, Math.min(75, 100 * (event.clientX - rect.left) / rect.width))); }} onPointerUp={(event) => event.currentTarget.releasePointerCapture(event.pointerId)} />
          <section aria-label="PDF 预览" className={`${view === "pdf" ? "flex" : "hidden"} min-w-0 flex-1 flex-col bg-slate-100 lg:flex`}><div className="flex flex-wrap gap-2 border-b bg-white px-3 py-2 text-xs"><span>{active(compilation) ? "正在编译论文…" : compilation?.status === "failed" ? "本次编译失败" : "PDF 预览"}{previewRevision != null ? ` · 草稿修订 ${previewRevision}` : ""}</span>{stale && <span className="text-amber-800">预览不是最新草稿</span>}{sandboxStatus?.status === "disabled" && pdfId && <span className="text-slate-500">沙箱未启用，当前仅显示历史 PDF</span>}{pdfId && <a className="ml-auto text-teal-800 underline" href={api.artifactDownloadUrl(pdfId)} target="_blank" rel="noopener noreferrer">下载 PDF</a>}</div>{pdfId ? <PdfPreview key={pdfId} src={api.artifactPreviewUrl(pdfId)} /> : <div className="flex flex-1 items-center justify-center p-6 text-center text-sm text-slate-500">{sandboxStatus?.status === "disabled" ? "沙箱尚未启用，当前无法新编译 PDF。启用执行环境后，点击“编译 PDF”授权本次编译。" : "点击“编译 PDF”，保存草稿并授权编译后，结果会自动显示在这里。"}</div>}{compilation && <details className="max-h-60 overflow-auto border-t bg-white p-3 text-xs" open={compilation.status === "failed"}><summary className="cursor-pointer">编译日志与产物 · {({ completed: "已完成", succeeded: "已完成", running: "编译中", failed: "编译失败", cancelled: "已取消", queued: "排队中" } as Record<string, string>)[compilation.status] ?? compilation.status}</summary>{compilation.error && <p className="mt-2 text-rose-800">{compilation.error}</p>}{lastOutput?.compile?.diagnostics?.map((diagnostic, index) => <button className="mt-2 block text-left text-teal-800 underline" key={index} onClick={() => { if (diagnostic.path in files) { setPath(diagnostic.path); setView("code"); setJump({ line: diagnostic.line, token: Date.now() }); } }}>{diagnostic.path}:{diagnostic.line} · {diagnostic.message}</button>)}<pre className="mt-2 max-h-32 overflow-auto whitespace-pre-wrap">{lastOutput?.compile?.output}</pre><div className="mt-2 flex flex-wrap gap-3">{compilation.output?.artifacts?.map((artifact, index) => <a className="text-teal-800 underline" key={index} href={api.artifactDownloadUrl(artifact.artifact_id ?? artifact.id ?? "")}>{artifact.name ?? artifact.media_type ?? "下载产物"}</a>)}</div></details>}</section>
        </div>
      </div>
      {chatOpen && projectId && <aside aria-label="写作项目对话" className="absolute inset-y-16 right-0 z-20 flex w-[min(100vw,480px)] flex-col border-l bg-white xl:static xl:w-[420px] xl:shrink-0"><div className="flex flex-wrap items-center gap-2 border-b p-2 text-xs"><label><input type="checkbox" checked={writing} onChange={(event) => setWriting(event.target.checked)} /> 写作任务（发送前保存草稿）</label><span className="truncate">{path}</span>{writing && <><input aria-label="写作起始行" placeholder="起始行" value={rangeStart} onChange={(event) => setRangeStart(event.target.value)} className="w-16 rounded border p-1" /><input aria-label="写作结束行" placeholder="结束行" value={rangeEnd} onChange={(event) => setRangeEnd(event.target.value)} className="w-16 rounded border p-1" /></>}<button className="ml-auto" onClick={() => setChatOpen(false)}>收起</button></div><div className="min-h-0 flex-1"><ResearchChat key={projectId} projectId={projectId} embedded beforeSend={beforeSend} onWorkspaceEvent={notifyWorkspace} /></div></aside>}
      {auxiliary && projectId && <aside aria-label="写作辅助面板" className="absolute inset-y-16 right-0 z-30 w-[min(100vw,420px)] overflow-auto border-l bg-slate-50 p-4 shadow-lg"><button className="float-right text-xs" onClick={() => { if (!notesDirty || window.confirm("工作笔记尚未保存，是否收起？")) setAuxiliary(false); }}>收起</button><WorkNotesPanel key={projectId} projectId={projectId} onDirtyChange={setNotesDirty} /><ProjectSkillsPanel projectId={projectId} /><details className="mt-5 text-sm"><summary>正式正文版本历史</summary>{versions.map((version) => <button className="mt-2 block text-left text-xs text-teal-800 underline" key={version.id} onClick={() => void act(async () => setHistoryFiles(Object.fromEntries((await api.getWorkspaceVersionFiles(projectId, version.id)).map((file) => [file.path, file.content]))))}>{version.id.slice(0, 8)} · {version.created_at}</button>)}{historyFiles && Object.entries(historyFiles).map(([name, content]) => <details className="mt-2" key={name}><summary>{name}</summary><pre className="max-h-64 overflow-auto whitespace-pre-wrap text-xs">{content}</pre></details>)}</details></aside>}
    </div>
    {acceptPreview && <div role="dialog" aria-modal="true" aria-label="审阅正式版本变更" className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4" onKeyDown={(event) => { if (event.key === "Escape" && !busy) setAcceptPreview(null); }}><div className="max-h-[85vh] w-full max-w-3xl overflow-auto rounded-xl bg-white p-5"><h2 className="font-semibold">审阅后接受为正式版本</h2><p className="my-3 text-sm">草稿修订 {acceptPreview.revision} · 基础版本 {acceptPreview.base_version_id ?? "初始版本"} · 主文件 {formalMain || "未选择"} → {acceptPreview.main_file || "未选择"}。确认后整体接受所有文件与资源。</p>{[...new Set([...Object.keys(baseFiles), ...Object.keys(acceptPreview.files)])].filter((name) => baseFiles[name] !== acceptPreview.files[name]).map((name) => <details key={name} className="my-3 rounded border p-3" open><summary>{name} · {!(name in baseFiles) ? "新增" : !(name in acceptPreview.files) ? "删除" : "修改"}</summary>{presentableDiff(baseFiles[name] ?? "", acceptPreview.files[name] ?? "", { timeout: 80 }).map((change, index) => <div key={index} className="my-2 text-xs"><pre className="overflow-auto whitespace-pre-wrap bg-rose-50 p-2">− {(baseFiles[name] ?? "").slice(change.fromA, change.toA) || "（无删除）"}</pre><pre className="overflow-auto whitespace-pre-wrap bg-teal-50 p-2">+ {(acceptPreview.files[name] ?? "").slice(change.fromB, change.toB) || "（无新增）"}</pre></div>)}</details>)}<h3 className="mt-3 text-sm font-medium">全部资源与变更</h3>{[...new Set([...Object.keys(formalAssets), ...Object.keys(acceptPreview.assets ?? {})])].map((name) => { const before = formalAssets[name], after = acceptPreview.assets?.[name]; return <p className="my-1 break-all text-xs" key={name}>{name} · {!before ? "新增" : !after ? "删除" : before.sha256 !== after.sha256 ? "修改" : "保留"} · {before?.size_bytes ?? 0} → {after?.size_bytes ?? 0} B{after ? ` · ${after.sha256}` : ""}</p>; })}{!Object.keys(acceptPreview.assets ?? {}).length && <p className="my-1 text-xs text-slate-500">无图片、字体或其他二进制资源。</p>}<div className="mt-4 flex gap-3"><button autoFocus className={button} disabled={busy} onClick={() => setAcceptPreview(null)}>返回编辑</button><button className={button} disabled={busy || dirty || draft?.revision !== acceptPreview.revision} onClick={() => void act(async () => { const localFiles = filesRef.current, localMain = mainRef.current, localAssets = assetsRef.current; const result = await api.acceptProjectDraft(projectId, acceptPreview.revision, acceptPreview.base_version_id); safelyApply(result.draft, localFiles, localMain, localAssets); setBaseFiles(result.draft.files); setFormalMain(result.draft.main_file); setFormalAssets(result.draft.assets ?? {}); setAcceptPreview(null); setNotice("所有文件已整体接受为一个正式版本。"); setVersions(await api.listWorkspaceVersions(projectId)); })}>确认接受全部变更</button></div></div></div>}
    {importPlan && <div role="dialog" aria-modal="true" aria-label="确认项目文件导入" className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4"><div className="max-h-[85vh] w-full max-w-lg overflow-auto rounded-xl bg-white p-5"><h2 className="font-semibold">确认导入至草稿</h2>{!!importPlan.font_corrections?.length && <div className="mt-3 rounded border border-amber-200 bg-amber-50 p-2 text-xs text-amber-900"><p>为兼容 Linux 编译，导入后将修正以下字体文件名大小写：</p><ul>{importPlan.font_corrections.map((item, index) => <li key={index}>{item.path}：{item.original} → {item.replacement}</li>)}</ul></div>}<ul className="my-3 space-y-1 text-xs">{importPlan.files.map((file) => <li key={file.path} className={file.overwrite ? "text-amber-800" : ""}>{file.path} · {file.kind} · {Math.ceil(file.size_bytes / 1024)} KB {file.overwrite ? "（覆盖）" : ""}</li>)}</ul>{!!importPlan.replaceable_defaults?.length && <label className="my-3 block text-sm"><input type="checkbox" checked={replaceDefaults} onChange={(event) => { setReplaceDefaults(event.target.checked); if (event.target.checked && !importPlan.tex_files.includes(importMain)) setImportMain(importPlan.tex_files.length === 1 ? importPlan.tex_files[0] : ""); }} /> 替换默认模板文件<p className="mt-1 text-xs text-slate-500">将移除未修改的默认文件：{importPlan.replaceable_defaults.filter((name) => !importPlan.files.some((file) => file.path === name)).join("、") || "同名文件将由上传模板覆盖"}。已编辑文件保留。</p></label>}<label className="block text-sm">选择主 .tex 文件<select aria-label="导入主文件" className="ml-2 rounded border p-2" value={importMain} onChange={(event) => setImportMain(event.target.value)}><option value="">请选择</option>{importTexFiles.map((name) => <option key={name}>{name}</option>)}</select></label>{importPlan.files.some((file) => file.overwrite) && <label className="mt-3 block text-sm text-amber-800"><input type="checkbox" checked={overwrite} onChange={(event) => setOverwrite(event.target.checked)} /> 确认覆盖列出的现有文件</label>}<div className="mt-4 flex gap-2"><button className={button} disabled={busy || (replaceDefaults && !importPlan.tex_files.includes(importMain)) || (importTexFiles.length > 0 && !importMain) || (importPlan.files.some((file) => file.overwrite) && !overwrite)} onClick={() => void act(async () => { const localFiles = filesRef.current, localMain = mainRef.current, localAssets = assetsRef.current; const saved = await save(); const imported = await api.confirmDraftImport(projectId, importPlan.import_id, { base_revision: saved.revision, main_file: importMain, overwrite, replace_defaults: replaceDefaults }); safelyApply(imported, localFiles, localMain, localAssets, "human"); setImportPlan(null); setNotice("项目文件已导入草稿，尚未更新正式正文。"); })}>确认导入</button><button className={button} onClick={() => setImportPlan(null)}>取消</button></div></div></div>}
  </main>;
}

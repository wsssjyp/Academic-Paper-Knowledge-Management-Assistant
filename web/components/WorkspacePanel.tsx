"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import type { Paper, Run, WorkspaceCandidate, WorkspaceFile, WorkspaceMaterial, WorkspaceProject, WorkspaceProjectSkill, WorkspaceRunOptions, WorkspaceSkill, WorkspaceVersion } from "@/lib/types";

const field = "rounded-md border border-slate-300 bg-white px-3 py-2 text-sm";
const button = "rounded-md border border-slate-300 px-3 py-2 text-sm hover:bg-slate-50 disabled:opacity-50";

function CandidateDiff({ before, after }: { before: string; after: string }) {
  const oldLines = before.split("\n"), newLines = after.split("\n");
  let start = 0, end = 0;
  while (start < oldLines.length && start < newLines.length && oldLines[start] === newLines[start]) start++;
  while (end < oldLines.length - start && end < newLines.length - start && oldLines[oldLines.length - 1 - end] === newLines[newLines.length - 1 - end]) end++;
  return <pre aria-label="候选修改对比" className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap rounded border text-xs">
    {oldLines.slice(0, start).map((line, i) => <span className="block px-2" key={`same-${i}`}>  {line}</span>)}
    {oldLines.slice(start, oldLines.length - end).map((line, i) => <span className="block bg-rose-50 px-2 text-rose-900" key={`remove-${i}`}>− {line}</span>)}
    {newLines.slice(start, newLines.length - end).map((line, i) => <span className="block bg-emerald-50 px-2 text-emerald-900" key={`add-${i}`}>+ {line}</span>)}
    {end > 0 && oldLines.slice(oldLines.length - end).map((line, i) => <span className="block px-2" key={`tail-${i}`}>  {line}</span>)}
  </pre>;
}

export default function WorkspacePanel({ onOptionsChange, run, fixedProjectId, initialProjectId, onDirtyChange, canSwitchProject }: { onOptionsChange: (options: WorkspaceRunOptions) => void; run: Run | null; fixedProjectId?: string | null; initialProjectId?: string; onDirtyChange?: (dirty: boolean) => void; canSwitchProject?: () => boolean }) {
  const [projects, setProjects] = useState<WorkspaceProject[]>([]);
  const [projectId, setProjectId] = useState(fixedProjectId ?? initialProjectId ?? "");
  const [projectName, setProjectName] = useState("");
  const [files, setFiles] = useState<WorkspaceFile[]>([]);
  const [materials, setMaterials] = useState<WorkspaceMaterial[]>([]);
  const [candidates, setCandidates] = useState<WorkspaceCandidate[]>([]);
  const [candidateBases, setCandidateBases] = useState<Record<string, WorkspaceFile[]>>({});
  const [versions, setVersions] = useState<WorkspaceVersion[]>([]);
  const [skills, setSkills] = useState<WorkspaceSkill[]>([]);
  const [projectSkills, setProjectSkills] = useState<WorkspaceProjectSkill[]>([]);
  const [papers, setPapers] = useState<Paper[]>([]);
  const [paperId, setPaperId] = useState("");
  const [path, setPath] = useState("main.tex");
  const [content, setContent] = useState("");
  const [baseVersion, setBaseVersion] = useState<string | null>(null);
  const [dirty, setDirty] = useState(false);
  const [taskType, setTaskType] = useState<"research" | "analysis" | "writing" | "compile">("research");
  const [attachmentIds, setAttachmentIds] = useState<string[]>([]);
  const [rangeStart, setRangeStart] = useState("");
  const [rangeEnd, setRangeEnd] = useState("");
  const [selectedSkill, setSelectedSkill] = useState<WorkspaceSkill | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [restoreId, setRestoreId] = useState("");
  const [historyFiles, setHistoryFiles] = useState<WorkspaceFile[]>([]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const currentProject = useRef(projectId);
  currentProject.current = projectId;
  const project = projects.find((item) => item.id === projectId);

  useEffect(() => { if (fixedProjectId !== undefined) setProjectId(fixedProjectId ?? ""); }, [fixedProjectId]);
  useEffect(() => { onDirtyChange?.(dirty); }, [dirty, onDirtyChange]);
  useEffect(() => {
    const warn = (event: BeforeUnloadEvent) => { if (dirty) event.preventDefault(); };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const refresh = useCallback(async (id: string) => {
    const [nextFiles, nextMaterials, nextCandidates, nextVersions, nextSkills, nextProjects] = await Promise.all([
      api.listWorkspaceFiles(id), api.listWorkspaceMaterials(id), api.listWorkspaceCandidates(id), api.listWorkspaceVersions(id), api.listProjectSkills(id), api.listWorkspaces(),
    ]);
    if (currentProject.current !== id) return;
    setFiles(nextFiles); setMaterials(nextMaterials); setCandidates(nextCandidates); setVersions(nextVersions); setProjectSkills(nextSkills); setProjects(nextProjects);
    const baseIds = [...new Set(nextCandidates.filter((item) => item.status === "pending" && item.base_version_id).map((item) => item.base_version_id as string))];
    const bases = await Promise.all(baseIds.map(async (version) => [version, await api.getWorkspaceVersionFiles(id, version)] as const));
    if (currentProject.current === id) setCandidateBases(Object.fromEntries(bases));
  }, []);

  async function act(action: () => Promise<unknown>, message = "操作已保存") {
    setBusy(true); setError(""); setNotice("");
    try { await action(); setNotice(message); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "操作失败，请稍后重试"); }
    finally { setBusy(false); }
  }

  useEffect(() => {
    let live = true;
    void Promise.all([api.listWorkspaces(), api.listWorkspaceSkills(), api.listPapers()]).then(([p, s, library]) => {
      if (live) { setProjects(p); setSkills(s); setPapers(library); }
    }).catch((cause) => { if (live) setError(cause instanceof Error ? cause.message : "工作区加载失败"); });
    return () => { live = false; };
  }, []);

  useEffect(() => {
    setFiles([]); setMaterials([]); setCandidates([]); setCandidateBases({}); setVersions([]); setProjectSkills([]); setAttachmentIds([]); setContent(""); setBaseVersion(null); setDirty(false); setRestoreId(""); setHistoryFiles([]); setNotice(""); setError("");
    if (!projectId) return;
    let live = true;
    void refresh(projectId).catch((cause) => { if (live) setError(cause instanceof Error ? cause.message : "项目加载失败"); });
    return () => { live = false; };
  }, [projectId, refresh]);

  useEffect(() => {
    const start = Number(rangeStart), end = Number(rangeEnd);
    onOptionsChange(projectId ? { project_id: projectId, ...(taskType === "research" ? {} : { task_type: taskType, target_path: path, attachment_ids: attachmentIds, ...(rangeStart || rangeEnd ? { target_range: { start_line: start, end_line: end } } : {}) }) } : {});
  }, [projectId, taskType, path, attachmentIds, rangeStart, rangeEnd, onOptionsChange]);

  useEffect(() => {
    if (projectId && run?.done) void refresh(projectId).catch((cause) => setError(cause instanceof Error ? cause.message : "结果加载失败"));
  }, [projectId, run?.id, run?.done, refresh]);

  useEffect(() => {
    if (dirty) return;
    const file = files.find((item) => item.path === path);
    setContent(file?.content ?? "");
    setBaseVersion(file?.version_id ?? project?.current_version_id ?? null);
  }, [files, path, dirty, project?.current_version_id]);

  function openFile(file: WorkspaceFile) {
    if (dirty && !window.confirm("当前编辑尚未保存，是否放弃后打开另一文件？")) return;
    setPath(file.path); setContent(file.content); setBaseVersion(file.version_id); setDirty(false);
  }

  const artifacts = run?.output?.artifacts ?? [];
  const pdf = artifacts.find((item) => item.media_type === "application/pdf" || item.name?.toLowerCase().endsWith(".pdf"));
  const pdfId = pdf?.artifact_id ?? pdf?.id;

  return <section className="mb-5 rounded-lg border border-slate-200 bg-slate-50 p-4">
    <h2 className="font-semibold">论文写作工作区</h2>
    <p className="mt-1 text-xs text-slate-500">逐段写作、查看修改后接受。手动保存会创建新的正式正文版本；候选修改需要单独接受。学校模板格式尚待验收。</p>
    <div className="mt-3 flex flex-wrap gap-2">
      <select aria-label="论文项目" className={field} disabled={busy || fixedProjectId !== undefined} value={projectId} onChange={(event) => { if ((!dirty || window.confirm("编辑尚未保存，是否切换项目？")) && (!canSwitchProject || canSwitchProject())) setProjectId(event.target.value); }}>
        <option value="">选择论文项目</option>
        {projects.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select>
      {fixedProjectId === undefined && <><input aria-label="新项目名称" placeholder="新项目名称" className={field} value={projectName} onChange={(event) => setProjectName(event.target.value)} />
      <button type="button" className={button} disabled={busy || !projectName.trim()} onClick={() => { if ((dirty && !window.confirm("编辑尚未保存，是否创建并切换项目？")) || (canSwitchProject && !canSwitchProject())) return; void act(async () => { const item = await api.createWorkspace(projectName.trim()); setProjects((items) => [...items, item]); setProjectName(""); setProjectId(item.id); }); }}>新建项目</button></>}
      {fixedProjectId && <span className="self-center text-xs text-slate-500">会话项目已固定</span>}
    </div>
    {projectId && <div className="mt-4 space-y-4">
      <div className="flex flex-wrap gap-2">
        <select aria-label="工作区任务" className={field} value={taskType} onChange={(event) => setTaskType(event.target.value as typeof taskType)}><option value="research">研究讨论（自动读取笔记）</option><option value="writing">章节写作</option><option value="analysis">分析与绘图</option><option value="compile">编译 PDF</option></select>
        <input disabled={busy} aria-label="目标文件" className={field} value={path} onChange={(event) => { if (!dirty || window.confirm("编辑尚未保存，是否切换目标文件？")) { setDirty(false); setPath(event.target.value); } }} />
        <input aria-label="起始行（可选）" className={`${field} w-28`} type="number" min="1" placeholder="起始行" value={rangeStart} onChange={(event) => setRangeStart(event.target.value)} />
        <input aria-label="结束行（可选）" className={`${field} w-28`} type="number" min="1" placeholder="结束行" value={rangeEnd} onChange={(event) => setRangeEnd(event.target.value)} />
      </div>
      <p className="text-xs text-slate-500">在下方任务框填写写作或分析要求。任务执行授权不会接受任何正文修改。</p>
      {taskType !== "research" && <button type="button" className={button} disabled={busy} onClick={() => void act(() => api.prepareWorkspace(projectId), "执行环境检查已完成")}>检查任务执行环境</button>}
      <button type="button" className={button} disabled={busy} onClick={() => void act(async () => { await api.reconcileWorkspace(projectId); await refresh(projectId); }, "恢复检查已完成；未确认的执行结果仍会保留")}>恢复检查</button>
      <details className="rounded border bg-white p-3" open><summary className="text-sm font-medium">材料与论文来源</summary>
        <label className="mt-3 block text-sm">上传材料<input aria-label="上传项目材料" type="file" disabled={busy} className="ml-3 max-w-full text-xs" accept=".pdf,.docx,.txt,.md,.csv,.xlsx,.json,.tex,.bib,.png,.jpg,.jpeg" onChange={(event) => { const file = event.target.files?.[0]; event.target.value = ""; if (file) void act(async () => { await api.uploadWorkspaceMaterial(projectId, file); await refresh(projectId); }); }} /></label>
        <div className="mt-2 flex flex-wrap gap-2">{materials.map((item) => <label key={item.id} className="text-xs"><input type="checkbox" checked={attachmentIds.includes(item.id)} onChange={(event) => setAttachmentIds((ids) => event.target.checked ? [...ids, item.id] : ids.filter((id) => id !== item.id))} /> {item.filename}</label>)}</div>
        <div className="mt-3 flex gap-2"><select aria-label="引用论文库材料" className={`${field} min-w-0 flex-1`} value={paperId} onChange={(event) => setPaperId(event.target.value)}><option value="">选择论文库来源</option>{papers.map((item) => <option key={item.paper_id} value={item.paper_id}>{item.title}</option>)}</select><button className={button} disabled={busy || !paperId} type="button" onClick={() => void act(() => api.addWorkspaceSource(projectId, paperId), "论文已加入项目来源")}>加入来源</button></div>
      </details>
      <div className="grid gap-3 md:grid-cols-[180px_1fr]">
        <div className="space-y-1">{files.map((file) => <button type="button" key={file.path} className={`${button} block w-full truncate text-left ${path === file.path ? "bg-teal-50" : "bg-white"}`} disabled={busy} onClick={() => openFile(file)}>{file.path}</button>)}</div>
        <div><textarea disabled={busy} aria-label="章节文件内容" className={`${field} min-h-64 w-full font-mono`} value={content} onChange={(event) => { setContent(event.target.value); setDirty(true); }} /><button type="button" className={button} disabled={busy || !dirty || !path.trim()} onClick={() => void act(async () => { await api.saveWorkspaceFile(projectId, { path, content, version_id: baseVersion ?? project?.current_version_id ?? null }); setDirty(false); await refresh(projectId); const latest = await api.listWorkspaceFiles(projectId); if (currentProject.current === projectId) setBaseVersion(latest.find((file) => file.path === path)?.version_id ?? null); }, "编辑已保存为新版本")}>保存新版本</button></div>
      </div>
      <details className="rounded border bg-white p-3" open><summary className="text-sm font-medium">候选修改与待补事实</summary>
        {candidates.filter((item) => item.status === "pending").map((item) => <div key={item.id} className="mt-3 rounded border p-3">
          <p className="text-sm font-medium">{item.path}</p><p className="mt-1 text-xs text-slate-500">基础版本：{item.base_version_id ?? "初稿"} · 引用来源：{item.source_ids?.join("、") || "暂无"}</p>
          {item.base_version_id && candidateBases[item.base_version_id] ? <CandidateDiff before={candidateBases[item.base_version_id].find((file) => file.path === item.path)?.content ?? ""} after={item.content} /> : <p className="mt-2 text-xs text-slate-500">正在读取候选基础版本以展示差异。</p>}
          {item.base_version_id !== project?.current_version_id && <p className="mt-1 text-xs text-amber-900">正式正文已有新版本，需要重新核对候选基础版本后再接受。</p>}
          {!!item.missing_facts?.length && <ul className="my-2 list-inside list-disc text-xs text-amber-800">{item.missing_facts.map((fact, index) => <li key={index}>{fact}</li>)}</ul>}
          <div className="mt-2 flex gap-2">{(["accept", "reject"] as const).map((action) => <button key={action} type="button" className={button} disabled={busy || (action === "accept" && (dirty || item.base_version_id !== project?.current_version_id))} onClick={() => void act(async () => { await api.decideWorkspaceCandidate(projectId, item.id, action); await refresh(projectId); }, action === "accept" ? "候选已接受并形成新版本" : "候选已拒绝")}>{action === "accept" ? "接受正文修改" : "拒绝候选"}</button>)}</div>
        </div>)}
        {!candidates.some((item) => item.status === "pending") && <p className="mt-2 text-xs text-slate-500">暂无待处理候选，任务完成后可刷新查看。</p>}
        <button type="button" className={`${button} mt-2`} disabled={busy} onClick={() => void act(() => refresh(projectId), "工作区已刷新")}>刷新候选与版本</button>
      </details>
      <details className="rounded border bg-white p-3"><summary className="text-sm font-medium">历史版本</summary>
        <select aria-label="历史版本" className={`${field} mt-2`} value={restoreId} onChange={(event) => { const id = event.target.value; setRestoreId(id); setHistoryFiles([]); if (id) void act(async () => { const loaded = await api.getWorkspaceVersionFiles(projectId, id); if (currentProject.current === projectId) setHistoryFiles(loaded); }, "历史版本已加载"); }}><option value="">选择版本查看</option>{versions.map((item) => <option key={item.id} value={item.id}>{new Date(item.created_at).toLocaleString()} · {item.reason ?? item.id}</option>)}</select>
        {historyFiles.map((file) => <details key={file.path} className="mt-2"><summary className="text-xs">{file.path}</summary><pre className="max-h-48 overflow-auto whitespace-pre-wrap text-xs">{file.content}</pre></details>)}
        <button type="button" className={`${button} mt-2`} disabled={busy || !restoreId || !historyFiles.length || dirty} onClick={() => { if (window.confirm("恢复会创建新的当前版本，历史记录继续保留。确认恢复所选版本？")) void act(async () => { await api.restoreWorkspaceVersion(projectId, restoreId, project?.current_version_id ?? null); await refresh(projectId); }, "历史版本已恢复为新版本"); }}>恢复为当前版本</button>
      </details>
      <p className="text-xs text-slate-500">当前模板：{project?.template_version ?? "加载中"}。缺失事实可保留在预览中，下载前请核对待补清单。</p>
      {!!versions.find((version) => version.id === project?.current_version_id)?.missing_facts?.length && <ul className="list-inside list-disc text-xs text-amber-800">{versions.find((version) => version.id === project?.current_version_id)?.missing_facts.map((fact, index) => <li key={index}>当前正式稿待补：{fact}</li>)}</ul>}
      {artifacts.map((item, index) => { const id = item.artifact_id ?? item.id; return id ? <div key={id} className="text-sm"><a className="text-teal-700 underline" href={api.artifactDownloadUrl(id)}>下载 {item.name ?? `产物 ${index + 1}`}</a>{item.missing_facts?.map((fact, i) => <p className="text-xs text-amber-800" key={i}>待补：{fact}</p>)}</div> : null; })}
      {pdfId && <iframe title="论文 PDF 预览" className="h-[500px] w-full rounded border" src={api.artifactPreviewUrl(pdfId)} />}
    </div>}
    <details className="mt-4 rounded border bg-white p-3"><summary className="text-sm font-medium">技能库与项目技能</summary>
      <label className="mt-3 block text-sm">导入技能 ZIP<input aria-label="导入技能 ZIP" className="ml-3 max-w-full text-xs" type="file" accept=".zip" disabled={busy} onChange={(event) => { const file = event.target.files?.[0]; event.target.value = ""; if (file) void act(async () => { const draft = await api.uploadWorkspaceSkill(file); setSelectedSkill(draft); setConfirmed(false); setSkills(await api.listWorkspaceSkills()); }, "技能已导入草稿，请查看清单后确认激活"); }} /></label>
      <select aria-label="选择技能版本" className={`${field} mt-2`} value={selectedSkill?.id ?? ""} onChange={(event) => { setSelectedSkill(skills.find((item) => item.id === event.target.value) ?? null); setConfirmed(false); }}><option value="">查看技能版本</option>{skills.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.version} · {item.status}</option>)}</select>
      {selectedSkill && <div className="mt-3"><pre className="max-h-48 overflow-auto rounded bg-slate-50 p-3 text-xs">{JSON.stringify(selectedSkill.manifest, null, 2)}</pre><label className="mt-2 block text-sm"><input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} /> 我已查看技能身份、版本、文件清单与所需环境，确认使用该版本</label><div className="mt-2 flex flex-wrap gap-2"><button type="button" className={button} disabled={busy || !confirmed || selectedSkill.status !== "draft"} onClick={() => void act(async () => { const item = await api.activateWorkspaceSkill(selectedSkill.id); setSelectedSkill(item); setConfirmed(false); setSkills(await api.listWorkspaceSkills()); })}>确认激活草稿</button><button type="button" className={button} disabled={busy || !confirmed || !projectId || selectedSkill.status === "draft"} onClick={() => void act(async () => { await api.changeProjectSkill(projectId, selectedSkill.id, "enable"); await refresh(projectId); setConfirmed(false); }, "项目技能已启用")}>在当前项目启用</button><button type="button" className={button} disabled={busy || !confirmed || !projectId} onClick={() => void act(async () => { await api.changeProjectSkill(projectId, selectedSkill.id, "rollback"); await refresh(projectId); setConfirmed(false); }, "项目技能已回滚")}>回滚至所选版本</button></div></div>}
      {projectId && <p className="mt-2 text-xs text-slate-500">当前项目技能：{projectSkills.map((item) => `${item.name} ${skills.find((skill) => skill.id === item.skill_id)?.version ?? ""}${item.pending_operation_id ? "（同步中，请稍候）" : ""}`).join("、") || "暂无"}</p>}
    </details>
    {notice && <p role="status" className="mt-3 text-sm text-teal-800">{notice}</p>}
    {error && <p role="alert" className="mt-3 rounded bg-amber-50 p-3 text-sm text-amber-900">{error}</p>}
  </section>;
}

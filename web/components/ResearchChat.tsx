"use client";

import {
  ArrowUpRight,
  Check,
  Download,
  Plus,
  RotateCcw,
  Send,
  X,
} from "lucide-react";
import {
  FormEvent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";

import { api, isUnauthorizedError } from "@/lib/api";
import Link from "next/link";
import { AnswerCards, messageText, messageMarkdown } from "@/components/ChatAnswer";
import Markdown from "@/components/Markdown";
import ResearchTimeline from "@/components/ResearchTimeline";
import { researchProcessGroups } from "@/lib/research-process";
import InformationRequestForm from "@/components/InformationRequestForm";
import WorkNotesPanel from "@/components/WorkNotesPanel";
import ThreadList from "@/components/ThreadList";
import SandboxPanel from "@/components/SandboxPanel";
import ContextPanel from "@/components/ContextPanel";
import { BudgetFields, RunBudgetStatus } from "@/components/RunBudget";
import type {
  ApprovalDecision,
  BudgetRetry,
  TaskBudget,
  InterruptToolCall,
  Message,
  Run,
  RunEvent,
  RunInterrupt,
  RunKind,
  Thread,
  WorkspaceRunOptions,
  WorkspaceProject,
  WorkspaceMaterial,
  Paper,
  ResearchOptions,
  ThreadState,
  ToolOperation,
} from "@/lib/types";

type DecisionMap = Record<string, "approve" | "reject">;
type InterruptKind = "approval" | "information_request" | "workspace_authorization" | "context_recovery" | "intent_recovery";
const workspaceOperationLabels: Record<string, string> = {
  read_project_inputs: "读取项目材料",
  execute_offline_commands: "执行离线分析命令",
  write_task_candidates: "生成本次任务候选修改",
  compile_and_export: "编译与导出产物",
  write_shared_files: "写入共享文件",
};

function isRunTerminal(run: Run | null): boolean {
  if (!run) return false;
  return (
    ["failed", "cancelled", "interrupted"].includes(run.status) ||
    (run.done && run.delivered)
  );
}

function getInterruptKind(
  interrupt: RunInterrupt | undefined,
): InterruptKind | null {
  if (!interrupt) return null;
  if (interrupt.type === "context_recovery") return "context_recovery";
  if (interrupt.type === "intent_recovery") return "intent_recovery";
  if (interrupt.type === "workspace_authorization") return "workspace_authorization";
  if (
    interrupt.type === "information_request" ||
    interrupt.tool_name === "request_additional_info"
  ) {
    return "information_request";
  }
  if (interrupt.type === "approval") return "approval";
  if (interrupt.tool_calls?.length || interrupt.tool_call_id) {
    return "approval";
  }
  return null;
}

function getInterruptToolCalls(
  interrupt: RunInterrupt | undefined,
): InterruptToolCall[] {
  if (!interrupt) return [];
  if (interrupt.tool_calls?.length) {
    return interrupt.tool_calls.filter(
      (toolCall) => toolCall.tool_call_id && toolCall.tool_name,
    );
  }
  if (interrupt.tool_call_id && interrupt.tool_name) {
    return [
      {
        tool_call_id: interrupt.tool_call_id,
        tool_name: interrupt.tool_name,
        arguments: interrupt.arguments ?? {},
      },
    ];
  }
  return [];
}

function interruptSignature(interrupt: RunInterrupt | undefined): string {
  if (!interrupt) return "";
  return JSON.stringify({
    type: interrupt.type,
    interrupt_id: interrupt.interrupt_id,
    tool_name: interrupt.tool_name,
    tool_call_id: interrupt.tool_call_id,
    tool_calls: getInterruptToolCalls(interrupt),
    question: interrupt.question,
    questions: interrupt.questions,
    target_path: interrupt.target_path,
  });
}

export default function ResearchChat({ projectId: pinnedProjectId, embedded = false, beforeSend, onWorkspaceEvent }: { projectId?: string; embedded?: boolean; beforeSend?: () => Promise<WorkspaceRunOptions>; onWorkspaceEvent?: () => void }) {
  const [threads, setThreads] = useState<Thread[]>([]);
  const [projects, setProjects] = useState<WorkspaceProject[]>([]);
  const [newProjectId, setNewProjectId] = useState("");
  const [threadState, setThreadState] = useState<ThreadState | null>(null);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [historyCheckpoint, setHistoryCheckpoint] = useState<string | null>(null);
  const [historyUpdated, setHistoryUpdated] = useState(false);
  const [threadId, setThreadId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [goal, setGoal] = useState("");
  const [mode, setMode] = useState("normal");
  const runKind: RunKind = "async";
  const [run, setRun] = useState<Run | null>(null);
  const [operationCheck, setOperationCheck] = useState<{ runId: string; loading: boolean; rows: ToolOperation[]; error?: string } | null>(null);
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [historicalEvents, setHistoricalEvents] = useState<Record<string, RunEvent[]>>({});
  const [decisions, setDecisions] = useState<DecisionMap>({});
  const [submittedInterrupts, setSubmittedInterrupts] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const workspaceOptions: WorkspaceRunOptions = {};
  const [error, setError] = useState<string | null>(null);
  const threadIdRef = useRef<string | null>(null);
  const messageScrollRef = useRef<HTMLDivElement | null>(null);
  const followMessages = useRef(true);
  const historyScrollAnchor = useRef<{ height: number; top: number } | null>(null);
  const historyPinned = useRef(false);
  const historyRequest = useRef(0);
  const stateRequest = useRef(0);
  const pendingRequest = useRef<{ fingerprint: string; key: string } | null>(null);
  const [instructionsDirty, setInstructionsDirty] = useState(false);
  const draftDirty = instructionsDirty;
  const [archived, setArchived] = useState(false);
  const listScope = useRef({ archived, pinnedProjectId });
  listScope.current = { archived, pinnedProjectId };
  const [stopping, setStopping] = useState(false);
  const [creatingThread, setCreatingThread] = useState(false);
  const creatingThreadRef = useRef(false);
  const [copied, setCopied] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ text: string; undo?: { id: string; archived: boolean } } | null>(null);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const goalRef = useRef(goal);
  const previousThread = useRef<string | null>(null);
  const initialThread = useRef<string | null>(null);
  const initialRead = useRef(false);
  const listRequest = useRef(0);
  useEffect(() => { goalRef.current = goal; }, [goal]);
  useEffect(() => {
    const previous = previousThread.current;
    if (previous) setDrafts((current) => ({ ...current, [previous]: goalRef.current }));
    setGoal(threadId ? drafts[threadId] ?? "" : "");
    previousThread.current = threadId;
  }, [threadId]);
  useEffect(() => {
    if (embedded || !threadId) return;
    const url = new URL(window.location.href);
    url.searchParams.set("thread_id", threadId);
    if (archived) url.searchParams.set("archived", "1"); else url.searchParams.delete("archived");
    window.history.replaceState(null, "", url);
  }, [threadId, embedded, archived]);
  const [projectName, setProjectName] = useState("");
  const [leftOpen, setLeftOpen] = useState(false);
  const [rightOpen, setRightOpen] = useState(false);
  const [rightTab, setRightTab] = useState("sources");
  const [papers, setPapers] = useState<Paper[]>([]);
  const [taskBudget, setTaskBudget] = useState<TaskBudget>({});
  const [materials, setMaterials] = useState<WorkspaceMaterial[]>([]);
  const [researchOptions, setResearchOptions] = useState<ResearchOptions>({ allow_external_search: false, retrieval_top_k: 5, selected_paper_ids: [], selected_material_ids: [] });
  const lastEventSeq = useRef<Record<string, number>>({});
  const resetEvents = useCallback(() => {
    // A cursor is only valid while the events used to render that Run are retained.
    lastEventSeq.current = {};
    setEvents([]);
  }, []);
  const [liveStream, setLiveStream] = useState<{ runId: string; threadId: string } | null>(null);
  const [notesDirty, setNotesDirty] = useState(false);
  const currentThread = threads.find((item) => item.id === threadId);
  const readOnly = !!currentThread?.archived_at;
  const fixedProjectId = threads.find((item) => item.id === threadId)?.project_id ?? null;

  useEffect(() => { if (pinnedProjectId) setNewProjectId(pinnedProjectId); }, [pinnedProjectId]);

  useEffect(() => {
    threadIdRef.current = threadId;
  }, [threadId]);

  const handleError = useCallback((loadError: unknown, fallback: string) => {
    if (isUnauthorizedError(loadError)) {
      setThreads([]);
      setThreadId(null);
      setMessages([]);
      setRun(null);
      resetEvents();
      setDecisions({});
      setError("请先登录后再继续。");
      return;
    }
    setError(loadError instanceof Error ? loadError.message : fallback);
  }, [resetEvents]);

  const loadThreads = useCallback(async () => {
    const requestId = ++listRequest.current;
    const scope = listScope.current;
    if (!initialRead.current) {
      initialRead.current = true;
      const params = new URLSearchParams(window.location.search);
      initialThread.current = embedded ? null : params.get("thread_id");
      if (!embedded && params.get("archived") === "1" && !archived) { setArchived(true); return; }
    }
    try {
      const all = await api.listThreads(scope.archived);
      if (requestId !== listRequest.current || scope.archived !== listScope.current.archived || scope.pinnedProjectId !== listScope.current.pinnedProjectId) return;
      const loaded = scope.pinnedProjectId ? all.filter((thread) => thread.project_id === scope.pinnedProjectId) : all;
      setThreads(loaded);
      const requested = initialThread.current;
      initialThread.current = null;
      setThreadId((current) => {
        if (current && loaded.some((thread) => thread.id === current)) {
          return current;
        }
        return loaded.find((thread) => thread.id === requested)?.id ?? loaded[0]?.id ?? null;
      });
      setError(null);
    } catch (loadError) {
      if (isUnauthorizedError(loadError) || (requestId === listRequest.current && scope.archived === listScope.current.archived && scope.pinnedProjectId === listScope.current.pinnedProjectId)) handleError(loadError, "加载失败");
    }
  }, [handleError, archived, pinnedProjectId]);

  const loadMessages = useCallback(
    async (id: string, force = false) => {
      if (force) { followMessages.current = true; historyScrollAnchor.current = null; }
      if (historyPinned.current && !force) { setHistoryUpdated(true); return; }
      const requestId = ++historyRequest.current;
      try {
        const loaded = await api.listMessages(id, undefined, true);
        if (threadIdRef.current === id && requestId === historyRequest.current) {
          if (historyPinned.current && !force) { setHistoryUpdated(true); return; }
          historyPinned.current = false;
          setMessages(loaded.messages);
          setNextCursor(loaded.next_cursor);
          setHistoryCheckpoint(loaded.checkpoint_id);
          setHistoryUpdated(false);
        }
      } catch (loadError) {
        if (threadIdRef.current === id) {
          handleError(loadError, "加载消息失败");
        }
      }
    },
    [handleError],
  );

  const loadState = useCallback(async (id: string) => {
    const requestId = ++stateRequest.current;
    try {
      const loaded = await api.getThreadState(id);
      if (threadIdRef.current !== id || requestId !== stateRequest.current) return;
      setThreadState(loaded);
      setRun((current) => loaded.active_run ?? (current?.thread_id === id ? current : loaded.delivery?.[0] ?? null));
    } catch (cause) { if (threadIdRef.current === id) handleError(cause, "加载会话状态失败"); }
  }, [handleError]);

  async function loadMore() {
    if (!threadId || !nextCursor) return;
    const id = threadId;
    const snapshotRequest = historyRequest.current;
    try {
      const loaded = await api.listMessages(id, nextCursor);
      if (threadIdRef.current !== id || snapshotRequest !== historyRequest.current) return;
      if (loaded.checkpoint_id !== historyCheckpoint) throw new Error("历史快照已变化，请重新加载历史。");
      const viewport = messageScrollRef.current;
      if (viewport) historyScrollAnchor.current = { height: viewport.scrollHeight, top: viewport.scrollTop };
      historyPinned.current = true;
      setMessages((current) => [...new Map([...loaded.messages, ...current].map((item) => [item.id, item])).values()]);
      setNextCursor(loaded.next_cursor);
    } catch (cause) { handleError(cause, "历史分页失败"); }
  }

  useEffect(() => {
    void loadThreads();
    void api.listPapers().then(setPapers).catch((cause) => handleError(cause, "加载论文失败"));
    void api.listWorkspaces().then(setProjects).catch((cause) => handleError(cause, "加载论文项目失败"));
  }, [loadThreads]);

  useEffect(() => {
    setMaterials([]);
    setResearchOptions((current) => ({ ...current, selected_paper_ids: [], selected_material_ids: [] }));
    if (!fixedProjectId) return;
    let live = true;
    void api.listWorkspaceMaterials(fixedProjectId).then((loaded) => { if (live) setMaterials(loaded); }).catch((cause) => { if (live) handleError(cause, "加载项目材料失败"); });
    return () => { live = false; };
  }, [fixedProjectId, threadId, handleError]);

  useEffect(() => {
    const warn = (event: BeforeUnloadEvent) => { if (notesDirty || draftDirty) event.preventDefault(); };
    const leave = (event: MouseEvent) => {
      const link = (event.target as Element).closest?.("a[href]");
      if (link && (notesDirty || draftDirty) && !window.confirm("工作笔记或项目指令尚未保存，是否离开？")) { event.preventDefault(); event.stopPropagation(); }
    };
    window.addEventListener("beforeunload", warn); document.addEventListener("click", leave, true);
    return () => { window.removeEventListener("beforeunload", warn); document.removeEventListener("click", leave, true); };
  }, [notesDirty, draftDirty]);

  useEffect(() => {
    if (!threadId) {
      setRun(null); resetEvents(); setNotesDirty(false);
      setMessages([]);
      return;
    }
    setMessages([]); setRun(null); resetEvents(); setHistoricalEvents({}); setNotesDirty(false);
    followMessages.current = true; historyScrollAnchor.current = null;
    setThreadState(null); setNextCursor(null); setHistoryCheckpoint(null); historyPinned.current = false;
    void loadMessages(threadId, true);
    void loadState(threadId);
  }, [threadId, loadMessages, loadState, onWorkspaceEvent, resetEvents]);

  useEffect(() => {
    if (!threadId || liveStream?.threadId === threadId) return;
    const timer = window.setInterval(() => void loadState(threadId), 3000);
    return () => window.clearInterval(timer);
  }, [threadId, liveStream, loadState]);

  useEffect(() => {
    if (!run || isRunTerminal(run) || liveStream?.runId === run.id) return;

    const runId = run.id;
    const activeThreadId = run.thread_id;
    let cancelled = false;
    let timer: number | undefined;
    let delay = 800;

    const poll = async () => {
      try {
        const [nextRun, nextEvents] = await Promise.all([
          api.getRun(runId),
          api.listRunEvents(runId),
        ]);
        if (cancelled || threadIdRef.current !== activeThreadId) return;

        setRun((current) => (current?.id === runId ? nextRun : current));
        setEvents((current) => [...new Map([...current, ...nextEvents].map((item) => [`${item.run_id}:${item.seq}`, item])).values()].sort((a, b) => a.seq - b.seq));
        if (nextEvents.some((item) => item.seq > (lastEventSeq.current[runId] ?? 0) && (item.type.startsWith("workspace.") || (item.type === "tool.finished" && ["candidate", "compile"].includes(String(item.payload.action)))))) onWorkspaceEvent?.();
        for (const item of nextEvents) lastEventSeq.current[runId] = Math.max(lastEventSeq.current[runId] ?? 0, item.seq);
        void loadState(activeThreadId);

        if (isRunTerminal(nextRun)) {
          void loadMessages(activeThreadId);
          void loadThreads();
          return;
        }

        delay = Math.min(Math.round(delay * 1.6), 10_000);
        timer = window.setTimeout(() => void poll(), delay);
      } catch (pollError) {
        if (cancelled || threadIdRef.current !== activeThreadId) return;
        handleError(pollError, "轮询失败");
        if (!isUnauthorizedError(pollError)) {
          delay = Math.min(Math.round(delay * 1.6), 10_000);
          timer = window.setTimeout(() => void poll(), delay);
        }
      }
    };

    timer = window.setTimeout(() => void poll(), delay);
    return () => {
      cancelled = true;
      if (timer !== undefined) {
        window.clearTimeout(timer);
      }
    };
  }, [
    run?.id,
    run?.status,
    run?.done,
    run?.delivered,
    liveStream,
    loadMessages,
    loadState,
    handleError,
    onWorkspaceEvent,
  ]);

  useEffect(() => {
    if (!run || isRunTerminal(run) || run.status === "queued") return;
    const id = run.thread_id;
    const runId = run.id;
    const source = new EventSource(api.runStreamUrl(runId, lastEventSeq.current[runId] ?? 0), { withCredentials: true });
    const markOffline = () => setLiveStream((current) => current?.runId === runId ? null : current);
    const reread = () => { if (threadIdRef.current === id) { void loadState(id); void loadMessages(id); } };
    const onEvent = (event: Event) => {
      try {
        const item = JSON.parse((event as MessageEvent).data) as RunEvent;
        if (threadIdRef.current !== id || !item.seq) return;
        lastEventSeq.current[item.run_id] = Math.max(lastEventSeq.current[item.run_id] ?? 0, item.seq);
        setEvents((current) => [...new Map([...current, item].map((entry) => [`${entry.run_id}:${entry.seq}`, entry])).values()].sort((a, b) => a.seq - b.seq));
        if (item.type.startsWith("workspace.") || (item.type === "tool.finished" && ["candidate", "compile"].includes(String(item.payload.action)))) onWorkspaceEvent?.();
        if (!item.type.startsWith("answer.")) reread();
      } catch { markOffline(); }
    };
    source.onopen = () => {
      if (threadIdRef.current !== id) return;
      setLiveStream({ runId, threadId: id });
      reread();
    };
    source.onerror = markOffline;
    for (const type of ["run.lifecycle", "run.started", "run.completed", "run.interrupted", "run.failed", "model.message", "intent.recognized", "intent.clarification_required", "intent.failed", "sandbox.preparing", "sandbox.queued", "sandbox.ready", "sandbox.command.finished", "subtask.updated", "tool.started", "tool.retry", "tool.finished", "tool.failed", "tool.cancelled", "tool.cache_hit", "workspace.candidate.created", "workspace.compile", "workspace.compile.finished", "workspace.compile.started", "workspace.compile.completed", "workspace.compile.failed", "workspace.compile.cancelled", "subagent.completed", "memory.updated", "memory.sync_failed", "answer.started", "answer.delta", "answer.aborted"]) source.addEventListener(type, onEvent);
    source.addEventListener("run.terminal", (event) => {
      if (threadIdRef.current !== id) return;
      try {
        const nextRun = JSON.parse((event as MessageEvent).data) as Run;
        if (nextRun.id === runId && isRunTerminal(nextRun)) {
          setRun((current) => current?.id === runId ? nextRun : current);
        }
      } catch { /* Fallback polling reconciles an invalid terminal frame. */ }
      source.close();
      markOffline();
      reread();
      void loadThreads();
    });
    return () => { source.close(); markOffline(); };
  }, [run?.id, run?.status, run?.done, run?.delivered, loadMessages, loadState, loadThreads, onWorkspaceEvent]);

  const stateInterrupt = threadState?.active_run?.id === run?.id ? threadState?.interrupts?.[0] : undefined;
  const interrupt = stateInterrupt?.value ?? (["interrupted", "waiting_approval", "waiting_input"].includes(run?.status ?? "") ? run?.state.interrupt : undefined);
  const pendingToolCalls = useMemo(
    () => getInterruptToolCalls(interrupt),
    [interrupt],
  );
  const currentInterruptKey = run
    ? `${run.id}:${stateInterrupt?.id ?? interrupt?.interrupt_id ?? interruptSignature(interrupt)}`
    : null;
  const interruptKind = currentInterruptKey && !submittedInterrupts.has(currentInterruptKey) ? getInterruptKind(interrupt) : null;
  function markInterruptSubmitted(key: string | null) {
    if (key) setSubmittedInterrupts((current) => new Set([...current, key]));
  }

  useEffect(() => {
    setDecisions({});
  }, [currentInterruptKey]);

  async function createThread() {
    if (creatingThreadRef.current) return;
    if (!newProjectId) { setError("新会话必须选择固定论文项目，请先创建或选择项目。"); return; }
    if ((draftDirty || notesDirty) && !window.confirm("正文或工作笔记或项目指令尚未保存，是否切换会话？")) return;
    creatingThreadRef.current = true; setCreatingThread(true);
    try {
      const thread = await api.createThread("Untitled thread", newProjectId);
      setArchived(false);
      setThreads((current) => [thread, ...current.filter((item) => !item.archived_at)]);
      threadIdRef.current = thread.id;
      setThreadId(thread.id);
      setLeftOpen(false);
      setMessages([]);
      setRun(null);
      resetEvents();
      setError(null);
    } catch (createError) {
      handleError(createError, "创建失败");
    } finally { creatingThreadRef.current = false; setCreatingThread(false); }
  }

  function selectThread(id: string) {
    if (id === threadId) return;
    if ((draftDirty || notesDirty) && !window.confirm("正文或工作笔记或项目指令尚未保存，是否切换会话？")) return;
    threadIdRef.current = id;
    setThreadId(id);
    setLeftOpen(false);
    setMessages([]);
    setRun(null);
    resetEvents();
    setDecisions({});
    setError(null);
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy || !threadId || !goal.trim() || readOnly) return;
    if (!fixedProjectId) { setError("该会话尚未绑定论文项目，请创建绑定项目的新会话。"); return; }
    if (workspaceOptions.task_type && !workspaceOptions.target_path?.trim()) {
      setError("请填写本次任务的目标文件。");
      return;
    }
    const range = workspaceOptions.target_range;
    if (range && (!Number.isInteger(range.start_line) || !Number.isInteger(range.end_line) || range.start_line < 1 || range.end_line < range.start_line)) {
      setError("请填写有效的起始行和结束行，结束行不得小于起始行。");
      return;
    }
    setBusy(true);
    try {
      const savedOptions = beforeSend ? await beforeSend() : {};
      const fingerprint = JSON.stringify({ savedOptions, threadId, goal: goal.trim(), mode, runKind, workspaceOptions, researchOptions, taskBudget });
      if (pendingRequest.current?.fingerprint !== fingerprint) pendingRequest.current = { fingerprint, key: crypto.randomUUID() };
      const created = await api.createRun(
        threadId,
        goal.trim(),
        mode,
        runKind,
        { ...workspaceOptions, ...savedOptions, ...(Object.keys(taskBudget).length ? { budget: taskBudget } : {}), ...(savedOptions.task_type === "writing" ? { attachment_ids: [...researchOptions.selected_material_ids] } : {}), research_options: { ...researchOptions, allow_external_search: false }, project_id: fixedProjectId, idempotency_key: pendingRequest.current.key },
      );
      if (threadIdRef.current !== threadId) return;
      pendingRequest.current = null;
      setRun((current) => created.status === "queued" && current && !isRunTerminal(current) ? current : created);
      if (created.status !== "queued") resetEvents();
      setGoal((current) => current === goal ? "" : current);
      setDrafts((current) => ({ ...current, [threadId]: "" }));
      await loadMessages(threadId);
      await loadState(threadId);
      void loadThreads();
      setError(null);
    } catch (runError) {
      handleError(runError, "运行失败");
    } finally {
      setBusy(false);
    }
  }

  function setDecision(
    toolCallId: string,
    action: "approve" | "reject",
  ) {
    setDecisions((current) => ({ ...current, [toolCallId]: action }));
  }

  function resumeBinding() {
    const interruptId = stateInterrupt?.id;
    const checkpointId = threadState?.checkpoint_id;
    if (!interruptId || !checkpointId || threadState?.active_run?.id !== run?.id) throw new Error("中断状态已变化，请刷新会话状态后再提交。");
    return { interrupt_id: interruptId, checkpoint_id: checkpointId };
  }

  async function submitApproval() {
    if (!run || pendingToolCalls.length === 0) return;
    const payloadDecisions: ApprovalDecision[] = [];
    for (const toolCall of pendingToolCalls) {
      const action = decisions[toolCall.tool_call_id];
      if (!action) {
        setError("请为每个待审批动作选择批准或拒绝。");
        return;
      }
      payloadDecisions.push({
        tool_call_id: toolCall.tool_call_id,
        action,
      });
    }

    const key = currentInterruptKey;
    setBusy(true);
    try {
      setRun(
        await api.resumeRun(run.id, {
          type: "approval",
          ...resumeBinding(),
          decisions: payloadDecisions,
        }),
      );
      markInterruptSubmitted(key);
      setError(null);
      if (threadId) await loadState(threadId);
    } catch (decisionError) {
      handleError(decisionError, "审批提交失败");
    } finally {
      setBusy(false);
    }
  }

  async function submitInformation(information: string) {
    if (!run || !information.trim()) return;
    const key = currentInterruptKey;
    setBusy(true);
    try {
      setRun(
        await api.resumeRun(run.id, {
          type: "information_request",
          ...resumeBinding(),
          information: information.trim(),
        }),
      );
      markInterruptSubmitted(key);
      if (threadId) await loadState(threadId);
      setError(null);
    } catch (informationError) {
      handleError(informationError, "补充信息提交失败");
    } finally {
      setBusy(false);
    }
  }

  async function authorizeWorkspace(approved: boolean) {
    if (!run) return;
    const key = currentInterruptKey;
    setBusy(true);
    try {
      setRun(await api.resumeRun(run.id, { ...resumeBinding(), type: "workspace_authorization", approved }));
      markInterruptSubmitted(key);
      if (threadId) await loadState(threadId);
      setError(null);
    } catch (authorizationError) {
      handleError(authorizationError, "任务授权提交失败");
    } finally { setBusy(false); }
  }

  async function recoverContext() {
    if (!run || busy) return;
    const key = currentInterruptKey, id = threadId;
    setBusy(true);
    try {
      const next = await api.resumeRun(run.id, { ...resumeBinding(), type: "context_recovery" });
      if (threadIdRef.current !== id) return;
      setRun(next); markInterruptSubmitted(key); setError(null);
      if (id) await loadState(id);
    } catch (cause) { if (threadIdRef.current === id) handleError(cause, "上下文整理恢复失败"); }
    finally { setBusy(false); }
  }

  async function recoverIntent() {
    if (!run || busy) return;
    const key = currentInterruptKey, id = threadId;
    setBusy(true);
    try {
      const next = await api.resumeRun(run.id, { ...resumeBinding(), type: "intent_recovery" });
      if (threadIdRef.current !== id) return;
      setRun(next); markInterruptSubmitted(key); setError(null);
      if (id) await loadState(id);
    } catch (cause) { if (threadIdRef.current === id) handleError(cause, "意图识别重试失败"); }
    finally { setBusy(false); }
  }

  async function cancel() {
    if (!run || stopping) return;
    const id = threadId;
    setStopping(true);
    try {
      const next = await api.cancelRun(run.id);
      if (threadIdRef.current !== id) return;
      setRun(next);
      setNotice({ text: next.status === "cancelled" ? "任务已停止" : "停止请求已提交，正在等待任务结束。" });
      setError(null);
    } catch (cancelError) {
      if (threadIdRef.current === id) handleError(cancelError, "取消失败");
    } finally { setStopping(false); }
  }

  async function retry(payload?: BudgetRetry) {
    if (!run) return;
    setBusy(true);
    try {
      setRun(await api.retryRun(run.id, payload));
      resetEvents();
      setError(null);
    } catch (retryError) {
      handleError(retryError, "重试失败");
    } finally {
      setBusy(false);
    }
  }

  async function createProject() {
    if (!projectName.trim()) return;
    setBusy(true);
    try { const project = await api.createWorkspace(projectName.trim()); setProjects((current) => [project, ...current]); setNewProjectId(project.id); setProjectName(""); setError(null); }
    catch (cause) { handleError(cause, "创建项目失败"); } finally { setBusy(false); }
  }

  async function copyThread(thread: Thread) {
    const url = new URL("/chat", window.location.origin);
    url.searchParams.set("thread_id", thread.id);
    if (thread.archived_at) url.searchParams.set("archived", "1");
    try { await navigator.clipboard.writeText(url.toString()); setNotice({ text: "会话链接已复制" }); }
    catch { setError("复制失败，请手动复制地址栏链接。"); }
  }

  async function updateThread(updates: { title?: string; archived?: boolean }, targetId = threadId) {
    if (!targetId || busy) return;
    if (targetId === threadId && updates.archived !== undefined && (notesDirty || draftDirty) && !window.confirm("工作笔记或项目指令尚未保存，是否切换会话？")) return;
    setBusy(true);
    try {
      if (updates.archived) {
        const state = await api.getThreadState(targetId);
        if (state.active_run || state.queue?.length) throw new Error("请先结束该会话的运行并处理排队请求。");
      }
      await api.updateThread(targetId, updates);
      setNotice(updates.archived !== undefined ? { text: updates.archived ? "会话已归档" : "会话已恢复", undo: { id: targetId, archived: !updates.archived } } : { text: "会话名称已更新" });
      await loadThreads(); setError(null); return true;
    } catch (cause) { handleError(cause, "更新会话失败"); return false; }
    finally { setBusy(false); }
  }

  async function deleteThread(target = currentThread) {
    if (!target?.archived_at || busy) return;
    if (!window.confirm(`删除会话“${target.title}”？删除后无法从会话列表恢复，项目材料、草稿和已生成的 PDF 会保留。${notesDirty && target.id === threadId ? "未保存的工作笔记修改将丢失。" : ""}`)) return;
    const id = target.id;
    setBusy(true);
    try {
      await api.deleteThread(id);
      if (threadIdRef.current === id) {
        threadIdRef.current = null;
        setThreadId(null); setMessages([]); setRun(null); resetEvents();
        setHistoricalEvents({}); setThreadState(null); setNotesDirty(false);
        historyRequest.current++; stateRequest.current++;
      }
      await loadThreads(); setError(null);
    } catch (cause) { handleError(cause, "删除会话失败"); }
    finally { setBusy(false); }
  }

  function toggleSelection(kind: "selected_paper_ids" | "selected_material_ids", id: string) {
    setResearchOptions((current) => ({ ...current, [kind]: current[kind].includes(id) ? current[kind].filter((item) => item !== id) : [...current[kind], id] }));
  }

  async function uploadMaterial(file?: File) {
    if (!file || !fixedProjectId || readOnly) return;
    const projectId = fixedProjectId;
    setBusy(true);
    try { const material = await api.uploadWorkspaceMaterial(projectId, file); if (projectId === threads.find((item) => item.id === threadIdRef.current)?.project_id) { setMaterials((current) => [material, ...current]); setResearchOptions((current) => ({ ...current, selected_material_ids: [...current.selected_material_ids, material.id] })); } setError(null); }
    catch (cause) { handleError(cause, "材料上传失败"); } finally { setBusy(false); }
  }

  const streamDrafts = useMemo(() => {
    const drafts = new Map<string, { id: string; generation: string; text: string; aborted: boolean; processOnly: boolean }>();
    for (const event of events) {
      if (event.payload.run_id && event.payload.run_id !== run?.id) continue;
      const { message_id, generation_id, offset, text } = event.payload;
      if (typeof message_id !== "string" || typeof generation_id !== "string") continue;
      if (event.type === "answer.started") drafts.set(message_id, { id: message_id, generation: generation_id, text: "", aborted: false, processOnly: false });
      const draft = drafts.get(message_id);
      if (!draft || draft.generation !== generation_id) continue;
      if (event.type === "answer.delta" && typeof text === "string" && typeof offset === "number") {
        const length = Array.from(draft.text).length;
        if (offset <= length) draft.text += Array.from(text).slice(length - offset).join("");
      }
      if (event.type === "answer.aborted") {
        draft.aborted = true;
        draft.processOnly = ["tool_call", "subtask_review_required"].includes(String(event.payload.reason));
      }
    }
    return [...drafts.values()].filter((draft) => draft.text && !draft.processOnly && !messages.some((message) => message.id === draft.id && message.answer));
  }, [events, messages, run?.id]);

  useEffect(() => {
    let live = true;
    const ids = [...new Set(messages.map((message) => message.metadata?.run_id).filter((id): id is string => typeof id === "string" && !(id in historicalEvents)))];
    void Promise.allSettled(ids.map(async (id) => {
      const loaded = await api.listRunEvents(id);
      if (live) setHistoricalEvents((current) => ({ ...current, [id]: loaded }));
    }));
    return () => { live = false; };
  }, [messages, run?.id]);

  const visibleMessages = messages.filter((message) => ["human", "user"].includes(message.role) || (["assistant", "ai"].includes(message.role) && !message.tool_calls?.length && (!!message.answer || !!messageText(message).trim())));
  const { groups: timelineGroups, anchors: timelineAnchors, messageRuns } = researchProcessGroups(messages, events, historicalEvents);
  const renderTimeline = (id: string) => {
    const item = timelineGroups.get(id);
    return item ? <ResearchTimeline projectId={fixedProjectId} events={item.events} messages={item.messages} /> : null;
  };

  useEffect(() => {
    const viewport = messageScrollRef.current;
    if (!viewport) return;
    const anchor = historyScrollAnchor.current;
    if (anchor) {
      viewport.scrollTop = anchor.top + viewport.scrollHeight - anchor.height;
      historyScrollAnchor.current = null;
    } else if (followMessages.current && !historyPinned.current) {
      viewport.scrollTop = viewport.scrollHeight;
    }
  }, [messages, events, currentInterruptKey]);

  return <main className={`research-chat ${embedded ? "is-embedded" : ""} relative flex min-h-0 overflow-hidden bg-slate-50`}>
    {(leftOpen || rightOpen) && <button aria-label="关闭抽屉遮罩" className="absolute inset-0 z-30 bg-slate-900/30 lg:hidden" onClick={() => { setLeftOpen(false); if (!(notesDirty || draftDirty) || window.confirm("工作笔记或项目指令尚未保存，是否收起面板？")) setRightOpen(false); }} />}
    {!embedded && <aside aria-label="项目与会话" className={`${leftOpen ? "flex" : "hidden"} research-sidebar absolute inset-y-0 left-0 z-40 w-72 shrink-0 flex-col border-r border-slate-200 bg-white lg:static lg:z-auto lg:flex lg:w-64`}>
      <div className="border-b p-4"><div className="flex items-center justify-between"><h2 className="font-semibold">研究会话</h2><button className="lg:hidden" aria-label="关闭会话列表" onClick={() => setLeftOpen(false)}><X size={18} /></button></div>
        <label className="mt-4 block text-xs text-slate-500">新会话的固定项目<select aria-label="新会话项目" value={newProjectId} onChange={(event) => setNewProjectId(event.target.value)} className="mt-1 w-full rounded-lg border p-2 text-sm"><option value="">选择论文项目</option>{projects.map((project) => <option key={project.id} value={project.id}>{project.name}</option>)}</select></label>
        <details className="mt-2 text-xs text-slate-600"><summary className="cursor-pointer">创建论文项目</summary><div className="mt-2 flex gap-1"><input aria-label="新项目名称" value={projectName} onChange={(event) => setProjectName(event.target.value)} className="min-w-0 flex-1 rounded border px-2" placeholder="项目名称" /><button onClick={() => void createProject()} disabled={busy || !projectName.trim()} className="rounded border px-2 py-2">创建项目</button></div></details>
        <button aria-label="新建会话" onClick={() => void createThread()} disabled={busy || creatingThread || !newProjectId} className="mt-3 flex w-full items-center justify-center gap-2 rounded-lg bg-neutral-900 py-2 text-sm text-white disabled:opacity-50"><Plus size={16} />新建会话</button>
      </div>
      <div className="flex gap-2 px-4 py-3 text-xs"><button className={!archived ? "font-semibold text-slate-900" : "text-slate-500"} onClick={() => { if (!(notesDirty || draftDirty) || window.confirm("工作笔记或项目指令尚未保存，是否切换会话列表？")) setArchived(false); }}>会话</button><button className={archived ? "font-semibold text-teal-800" : "text-slate-500"} onClick={() => { if (!(notesDirty || draftDirty) || window.confirm("工作笔记或项目指令尚未保存，是否切换会话列表？")) setArchived(true); }}>已归档</button></div>
      <ThreadList threads={threads} projects={projects} selected={threadId} archived={archived} busy={busy} onSelect={selectThread} onUpdate={updateThread} onDelete={deleteThread} onCopy={(thread) => void copyThread(thread)} />
    </aside>}
    <section className="flex min-w-0 flex-1 flex-col bg-white" aria-label="研究对话">
      <header className="research-header flex shrink-0 items-center justify-between gap-2 border-b border-slate-100 px-4 py-3"><div className="flex min-w-0 items-center gap-2">{!embedded && <button className="rounded border px-2 py-1 text-xs lg:hidden" onClick={() => { setLeftOpen(true); setRightOpen(false); }}>会话列表</button>}<div className="min-w-0">{embedded && <div className="mb-2 flex gap-2"><select aria-label="项目研究会话" className="max-w-40 rounded border p-1 text-xs" value={threadId ?? ""} onChange={(event) => selectThread(event.target.value)}><option value="">选择会话</option>{threads.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}</select><button type="button" className="shrink-0 text-xs text-teal-800" disabled={busy || creatingThread || !newProjectId} onClick={() => void createThread()}>新建会话</button></div>}<h1 className="truncate font-semibold">{currentThread?.title === "Untitled thread" ? "新研究对话" : currentThread?.title ?? "研究对话"}</h1><p className="mt-0.5 truncate text-xs text-slate-400">{projects.find((project) => project.id === fixedProjectId)?.name ?? "选择项目，开始研究"}{readOnly ? " · 已归档，只读" : run && !isRunTerminal(run) ? " · 研究进行中" : ""}</p></div></div><div className="flex shrink-0 gap-2 text-xs">
        {currentThread && <details className="relative"><summary className="cursor-pointer rounded border px-2 py-1">会话管理</summary><div className="absolute right-0 z-20 mt-2 w-36 rounded-lg border bg-white p-2 shadow-lg">{!readOnly && <button className="w-full rounded p-2 text-left hover:bg-slate-50" onClick={() => { const title = window.prompt("会话名称", currentThread.title); if (title?.trim()) void updateThread({ title: title.trim() }); }}>重命名</button>}<button className="w-full rounded p-2 text-left hover:bg-slate-50" disabled={!readOnly && (!!threadState?.active_run || !!threadState?.queue?.length)} onClick={() => void updateThread({ archived: !readOnly })}>{readOnly ? "恢复会话" : "归档会话"}</button>{readOnly && <button type="button" disabled={busy} onClick={() => void deleteThread()} className="w-full rounded p-2 text-left text-rose-700 hover:bg-rose-50 disabled:opacity-50">删除会话</button>}</div></details>}
        <button aria-expanded={rightOpen} onClick={() => { if (rightOpen && (notesDirty || draftDirty) && !window.confirm("工作笔记或项目指令尚未保存，是否收起面板？")) return; setRightOpen(!rightOpen); setLeftOpen(false); }} className="rounded border px-2 py-1">{rightOpen ? "收起资料" : "来源与材料"}</button>
      </div></header>
      {threadId && <ContextPanel key={threadId} threadId={threadId} disabled={readOnly || busy} paused={run?.status === "waiting_for_input" || run?.status === "waiting_for_approval"} refreshKey={`${run?.id}:${run?.updated_at}:${threadState?.checkpoint_id}:${events.filter((event) => event.type.startsWith("context.")).length}`} onQueued={(queued) => { if (threadIdRef.current !== threadId) return; setRun((current) => current && !isRunTerminal(current) ? current : queued); void loadState(threadId); }} />}
      <div ref={messageScrollRef} onScroll={(event) => { const viewport = event.currentTarget; followMessages.current = viewport.scrollHeight - viewport.scrollTop - viewport.clientHeight < 80; }} className="research-history min-h-0 flex-1 space-y-5 overflow-y-auto px-4 py-5 md:px-8" aria-label="消息记录">
        {threadId && <div className="flex flex-wrap gap-3 text-xs text-slate-500"><button onClick={() => void loadMessages(threadId, true)}>加载最新历史</button><button onClick={() => void loadState(threadId)}>刷新会话状态</button>{nextCursor && <button onClick={() => void loadMore()}>加载更多历史（固定快照）</button>}{historyUpdated && <span>有新的历史，当前分页快照已保留。</span>}</div>}
        {visibleMessages.map((message) => <article key={message.id} className={`research-message mx-auto max-w-3xl p-4 text-sm ${["human", "user"].includes(message.role) ? "is-human ml-auto" : "bg-white"}`}>
          <div className="mb-2 flex items-center justify-between text-xs font-medium text-slate-400"><span>{["human", "user"].includes(message.role) ? "你" : "研究助手"}</span><button onClick={() => void navigator.clipboard.writeText(messageMarkdown(message)).then(() => setCopied(message.id)).catch(() => setError("复制失败，请手动选择文字复制。"))} className="rounded px-2 py-1 hover:bg-slate-100">{copied === message.id ? "已复制" : "复制"}</button></div>{timelineAnchors.get(messageRuns.get(message.id) ?? "") === message.id && renderTimeline(messageRuns.get(message.id)!)}<Markdown>{messageText(message)}</Markdown>{message.answer && <AnswerCards answer={message.answer} projectId={fixedProjectId} />}
        </article>)}
        {[...timelineGroups.keys()].filter((id) => !timelineAnchors.has(id)).map((id) => <div key={id} className="mx-auto w-full max-w-3xl">{renderTimeline(id)}</div>)}
        {streamDrafts.map((draft) => <article key={`${draft.id}:${draft.generation}`} className="mx-auto max-w-3xl rounded-xl bg-slate-50 p-4 text-sm"><p className="mb-2 text-xs text-teal-700">{draft.aborted || ["failed", "cancelled"].includes(run?.status ?? "") ? "回答未完成" : isRunTerminal(run) ? "回答未通过最终校验" : "研究助手 · 正在生成"}</p><button type="button" className="mb-2 text-xs text-slate-500" onClick={() => void navigator.clipboard.writeText(draft.text).catch(() => setError("复制失败，请手动选择文字复制。"))}>复制</button><Markdown>{draft.text}</Markdown></article>)}
        {visibleMessages.length === 0 && streamDrafts.length === 0 && <div className="research-empty"><h2>从一个研究问题开始</h2><p>读懂论文、比较方法，或为下一次实验找到方向。对话与研究依据会保留在当前项目中。</p><div className="research-prompts" aria-label="研究问题建议">{["梳理这些论文的核心方法与研究局限", "比较相关方法，找出值得验证的改进方向", "根据项目材料，拟定一份实验方案"].map((prompt) => <button type="button" key={prompt} className="research-prompt" onClick={() => { setGoal(prompt); if (!threadId && !embedded) setLeftOpen(true); }}><span>{prompt}</span><ArrowUpRight size={16} className="shrink-0" /></button>)}</div><p className="text-xs">{threadId ? "选择一个问题，补充你的研究目标后发送。" : "先选择或创建论文项目，再新建研究会话。"}</p></div>}
        {threadState?.queue?.length ? <section aria-label="排队请求" className="mx-auto max-w-3xl rounded-lg border bg-slate-50 p-3"><h2 className="text-xs font-semibold">排队请求（尚未进入已执行历史）</h2>{threadState.queue.map((item) => <div key={item.id} className="mt-2 flex gap-3 text-sm"><span>#{item.queue_sequence} · {item.input.goal}</span><button className="ml-auto shrink-0 text-slate-500 underline" onClick={() => void api.cancelRun(item.id).then(async () => { if (threadId) await loadState(threadId); }).catch((cause) => handleError(cause, "取消排队失败"))}>取消排队</button></div>)}</section> : null}
        {interruptKind === "intent_recovery" ? (
          <section aria-label="意图识别暂停" className="mx-auto w-full max-w-3xl rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm"><h2 className="font-medium text-amber-900">意图识别暂时失败</h2><p className="mt-2 leading-6 text-amber-900">{interrupt?.message || "意图识别服务暂时失败，请重试识别。"}</p><button type="button" disabled={busy || readOnly} onClick={() => void recoverIntent()} className="mt-3 rounded border border-amber-300 bg-white px-3 py-2 disabled:opacity-50">{busy ? "正在重试识别…" : "重试识别"}</button></section>
        ) : interruptKind === "context_recovery" ? (
          <section aria-label="上下文整理暂停" className="mx-auto max-w-3xl rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm"><h2 className="font-medium text-amber-900">上下文需要整理</h2><p className="mt-2 leading-6 text-amber-900">{interrupt?.reason || "当前输入暂时无法在预算内可靠组织，请重试上下文整理以继续当前任务。"}</p><button type="button" disabled={busy} onClick={() => void recoverContext()} className="mt-3 rounded border border-amber-300 bg-white px-3 py-2 disabled:opacity-50">重试上下文整理</button></section>
        ) : interruptKind === "workspace_authorization" ? (
          <div className="mx-5 mb-4 rounded-lg border border-amber-200 bg-amber-50 p-4">
            <h2 className="text-sm font-semibold text-amber-950">确认本次工作区任务</h2>
            <p className="mt-2 text-sm">{({ compile: "编译", writing: "修改", analysis: "分析" } as Record<string, string>)[interrupt?.task_type ?? ""] ?? "处理"} {interrupt?.target_path ?? String(interrupt?.arguments?.target_path ?? "本项目文件")}</p>
            <p className="mt-1 text-sm">文本范围：{interrupt?.target_range ? `第 ${interrupt.target_range.start_line} 至 ${interrupt.target_range.end_line} 行` : "整个目标文件"}</p>
            {interrupt?.operations?.includes("write_shared_files") && <p className="mt-2 text-sm font-medium text-amber-950">本次任务还允许写入共享文件。</p>}
            <p className="mt-2 text-xs text-amber-900">仅授权本次任务；正文修改仍需你单独接受。</p>
            <details className="mt-2 text-xs text-slate-600"><summary className="cursor-pointer">查看权限与版本详情</summary><div className="mt-2 space-y-1 break-all"><p>项目：{projects.find((item) => item.id === interrupt?.project_id)?.name ?? interrupt?.project_id}</p><p>执行权限：{(interrupt?.operations ?? []).map((operation) => workspaceOperationLabels[operation] ?? operation).join("、") || "未提供"}</p><p>引用附件：{interrupt?.attachment_ids?.length ?? 0} 份</p><p>基础版本：{interrupt?.base_version_id ?? "未提供"}</p><p>固定技能：{interrupt?.skills?.map((skill) => `${skill.namespace}/${skill.name}（${skill.skill_id}）`).join("、") || "无"}</p></div></details>
            <div className="mt-3 flex gap-2"><button type="button" className="rounded bg-amber-900 px-3 py-2 text-sm text-white disabled:opacity-50" disabled={busy} onClick={() => void authorizeWorkspace(true)}>{busy ? "正在提交…" : "授权本次任务"}</button><button type="button" className="rounded border border-slate-300 px-3 py-2 text-sm" disabled={busy} onClick={() => void authorizeWorkspace(false)}>拒绝执行</button></div>
          </div>
        ) : interruptKind === "approval" ? (
          <div className="mx-5 mb-4 rounded-lg border border-amber-200 bg-amber-50 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="text-sm font-semibold text-amber-950">
                需要审批
              </div>
              <div className="text-xs text-amber-800">
                {pendingToolCalls.length} 个待处理动作
              </div>
            </div>
            <div className="mt-3 space-y-3">
              {pendingToolCalls.map((toolCall) => {
                const action = decisions[toolCall.tool_call_id];
                return (
                  <div
                    className="rounded-md border border-amber-200 bg-white/70 p-3"
                    key={toolCall.tool_call_id}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="text-sm font-medium text-amber-950">
                        {toolCall.tool_name}
                      </div>
                      <code className="text-xs text-amber-700">
                        {toolCall.tool_call_id}
                      </code>
                    </div>
                    <pre className="mt-3 overflow-x-auto rounded bg-slate-950 p-3 text-xs text-slate-100">
                      {JSON.stringify(toolCall.arguments ?? {}, null, 2)}
                    </pre>
                    <div className="mt-3 flex gap-2">
                      <button
                        className={`inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-xs font-medium ${
                          action === "approve"
                            ? "border-emerald-700 bg-emerald-700 text-white"
                            : "border-emerald-300 bg-white text-emerald-800"
                        }`}
                        disabled={busy}
                        onClick={() =>
                          setDecision(toolCall.tool_call_id, "approve")
                        }
                        type="button"
                      >
                        <Check size={14} />
                        批准
                      </button>
                      <button
                        className={`inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-xs font-medium ${
                          action === "reject"
                            ? "border-rose-700 bg-rose-700 text-white"
                            : "border-rose-300 bg-white text-rose-700"
                        }`}
                        disabled={busy}
                        onClick={() =>
                          setDecision(toolCall.tool_call_id, "reject")
                        }
                        type="button"
                      >
                        <X size={14} />
                        拒绝
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
            <button
              className="mt-4 inline-flex items-center gap-2 rounded-md bg-amber-900 px-3 py-2 text-xs font-medium text-white disabled:opacity-60"
              disabled={busy || pendingToolCalls.length === 0}
              onClick={() => void submitApproval()}
              type="button"
            >
              <Check size={15} />
              提交审批
            </button>
          </div>
        ) : interruptKind === "information_request" && interrupt ? (
          <InformationRequestForm key={currentInterruptKey} interrupt={interrupt} busy={busy} onSubmit={submitInformation} />
        ) : null}

      </div>
      {run?.error && <div className="mx-4 mb-2 rounded-lg bg-amber-50 p-3 text-sm text-amber-900" role="status">
        <p>{run.state?.error_detail?.next_action === "reconcile" ? "执行结果待核对，请先确认操作状态。" : "研究任务未完成：" + run.error}</p>

        {run.state?.error_detail?.next_action === "reconcile" && <button type="button" className="mt-2 underline" disabled={operationCheck?.runId === run.id && operationCheck.loading} onClick={async () => {
          const id = run.id;
          setOperationCheck({ runId: id, loading: true, rows: [] });
          try {
            const rows = await api.listToolOperations(id);
            const reference = run.state?.error_detail?.operation_id;
            if (reference && !rows.some(item => item.id === reference)) rows.push(await api.getToolOperation(reference));
            setOperationCheck({ runId: id, loading: false, rows });
          }
          catch { setOperationCheck({ runId: id, loading: false, rows: [], error: "操作状态暂时无法查询，请稍后再次核对。" }); }
        }}>核对操作状态</button>}
        {operationCheck?.runId === run.id && !operationCheck.loading && <div className="mt-2" aria-label="操作核对结果">
          {operationCheck.error ? <p>{operationCheck.error}</p> : operationCheck.rows.length ? <ul className="space-y-1">{operationCheck.rows.map((item) => <li className="break-all" key={item.id}>{({ paper_relation_create: "创建论文关系" } as Record<string, string>)[item.tool_name] || "研究操作"} · {({ pending: "等待执行确认", executing: "执行结果待核对", unknown: "执行结果待核对", succeeded: "已确认成功", failed: "失败", rejected: "已拒绝" } as Record<string, string>)[item.status] || item.status}<span className="block text-xs">操作编号：{item.id}</span></li>)}</ul> : <p>没有已确认的操作结果，仍需核对；此查询不会重新执行任务。</p>}
        </div>}
      </div>}
      {run && <RunBudgetStatus key={run.id} run={run} busy={busy} checkpointId={threadState?.checkpoint_id} onRetry={retry} />}
      {notice && <div role="status" className="mx-4 mb-2 flex gap-3 rounded bg-slate-100 p-3 text-sm">{notice.text}{notice.undo && <button disabled={busy} type="button" className="underline" onClick={() => void updateThread({ archived: notice.undo!.archived }, notice.undo!.id)}>撤销</button>}<button type="button" aria-label="关闭操作反馈" onClick={() => setNotice(null)}>×</button></div>}
      {error && <div role="alert" className="mx-4 mb-3 rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">{error}</div>}
      <form onSubmit={submit} className="research-composer shrink-0 bg-white">
        {!!(researchOptions.selected_paper_ids.length + researchOptions.selected_material_ids.length) && <div aria-label="本次引用资料" className="mb-2 flex flex-wrap gap-2 text-xs">{researchOptions.selected_paper_ids.map((id) => <button type="button" key={id} className="rounded bg-slate-100 px-2 py-1" onClick={() => toggleSelection("selected_paper_ids", id)}>{papers.find((paper) => paper.paper_id === id)?.title ?? id} ×</button>)}{researchOptions.selected_material_ids.map((id) => <button type="button" key={id} className="rounded bg-slate-100 px-2 py-1" onClick={() => toggleSelection("selected_material_ids", id)}>{materials.find((item) => item.id === id)?.filename ?? id} ×</button>)}</div>}
        {readOnly ? <p className="py-4 text-center text-sm text-slate-500">该会话已归档，恢复后可继续发送。</p> : <>
          <textarea aria-label="研究消息" placeholder={threadId ? "描述研究问题，或引用材料继续讨论…" : "新建项目会话后，在这里描述研究问题…"} value={goal} onKeyDown={(event) => { if (event.key === "Enter" && (event.ctrlKey || event.metaKey) && !event.nativeEvent.isComposing && event.nativeEvent.keyCode !== 229) { event.preventDefault(); event.currentTarget.form?.requestSubmit(); } }} onChange={(event) => setGoal(event.target.value)} disabled={!threadId} className="min-h-24 max-h-48 w-full resize-y rounded-xl border border-slate-200 p-3 text-sm outline-none focus:border-teal-600 disabled:bg-slate-50" />
          <div className="mt-2 flex flex-wrap items-center gap-3 text-xs text-slate-600"><button type="button" onClick={() => { setRightTab("materials"); setRightOpen(true); setLeftOpen(false); }} className="rounded-lg border px-3 py-2">引用材料 {researchOptions.selected_paper_ids.length + researchOptions.selected_material_ids.length || ""}</button><span className="composer-scope">仅检索论文库与项目材料</span><details className="relative"><summary className="cursor-pointer">高级设置</summary><div className="absolute bottom-8 left-0 z-20 max-h-[65vh] w-64 max-w-[80vw] space-y-3 overflow-y-auto rounded-lg border bg-white p-4 shadow-lg"><label className="block">运行模式<select aria-label="运行模式" value={mode} onChange={(event) => setMode(event.target.value)} className="mt-1 w-full rounded border p-2"><option value="simple">简洁</option><option value="normal">标准</option><option value="complex">深入</option></select></label><label className="block">检索数量<input aria-label="检索数量" type="number" min={1} max={20} value={researchOptions.retrieval_top_k} onChange={(event) => setResearchOptions((current) => ({ ...current, retrieval_top_k: Math.max(1, Math.min(20, Number(event.target.value) || 5)) }))} className="mt-1 w-full rounded border p-2" /></label><BudgetFields value={taskBudget} onChange={setTaskBudget} disabled={busy} /></div></details>
            <div className="ml-auto flex gap-2">{run && !isRunTerminal(run) && <button type="button" disabled={stopping} onClick={() => void cancel()} className="rounded-lg border px-3 py-2">{stopping ? "正在停止…" : "停止"}</button>}{run && ["failed", "cancelled"].includes(run.status) && run.state?.error_detail?.next_action !== "reconcile" && !run.state?.error_detail?.budget && <button type="button" disabled={busy} onClick={() => void retry()} className="rounded-lg border px-3 py-2"><RotateCcw size={13} className="mr-1 inline" />重试</button>}<button type="submit" disabled={busy || !threadId || !fixedProjectId || !goal.trim()} className="inline-flex items-center gap-2 rounded-lg bg-neutral-900 px-4 py-2 font-medium text-white disabled:opacity-50"><Send size={14} />{threadState?.active_run ? "加入队列" : "发送"}</button></div>
          </div><p className="composer-note mt-2">Ctrl+Enter 发送 · Shift+Enter 换行。所选资料优先参考，仍可补充检索论文库。实验方案需结合实际条件验证。</p>
        </>}
      </form>
    </section>
    <aside aria-label="研究辅助面板" className={`${rightOpen ? "flex" : "hidden"} absolute inset-y-0 right-0 z-40 w-[min(92vw,360px)] shrink-0 flex-col border-l border-slate-200 bg-slate-50 lg:static lg:z-auto lg:w-80`}>
      <div className="flex items-center justify-between gap-2 border-b bg-white p-3 text-sm"><div className="flex gap-3">{[["sources", "来源"], ["materials", "材料"], ["notes", "工作笔记"]].map(([id, label]) => <button key={id} onClick={() => setRightTab(id)} className={rightTab === id ? "font-semibold text-teal-800" : "text-slate-500"}>{label}</button>)}</div><button aria-label="关闭辅助面板" onClick={() => { if (!(notesDirty || draftDirty) || window.confirm("工作笔记或项目指令尚未保存，是否收起面板？")) setRightOpen(false); }}><X size={16} /></button></div>
      <div className="min-h-0 flex-1 overflow-y-auto p-4">
        {!embedded && <SandboxPanel projectId={fixedProjectId || undefined} onDirtyChange={setInstructionsDirty} />}
        <div className={rightTab === "sources" ? "space-y-3" : "hidden"}><h2 className="text-sm font-semibold">对话依据</h2><p className="text-xs leading-5 text-slate-500">已校验的引用随回答保存。点击来源可查看论文。</p>{messages.filter((message) => message.answer?.citations?.length).map((message) => <div key={message.id} className="rounded-lg border bg-white p-3 text-sm">{message.answer?.citations?.map((citation, index) => <p key={index} className="mb-2">{typeof citation.paper_id === "string" ? <Link className="text-teal-800 underline" href={`/library/${encodeURIComponent(citation.paper_id)}`}>{String(citation.title ?? citation.paper_id)}</Link> : String(citation.title ?? citation.source_id ?? "项目材料")}{citation.location ? <span className="block text-xs text-slate-500">{typeof citation.location === "string" ? citation.location : JSON.stringify(citation.location)}</span> : null}</p>)}</div>)}<Link href={fixedProjectId ? `/draft?project_id=${encodeURIComponent(fixedProjectId)}` : "/draft"} className="block rounded-lg border border-teal-200 bg-white p-3 text-sm text-teal-800">打开论文草稿与候选修改 →</Link></div>
        <div className={rightTab === "materials" ? "space-y-4" : "hidden"}><h2 className="text-sm font-semibold">引用资料</h2><p className="text-xs leading-5 text-slate-500">选择后用于下一条消息。项目材料仅在本项目内可用。</p><section><h3 className="mb-2 text-xs font-semibold text-slate-500">当前项目材料</h3><label className="mb-3 block cursor-pointer rounded-lg border border-dashed border-teal-300 bg-white p-3 text-center text-sm text-teal-800">上传项目材料<input aria-label="上传项目材料" type="file" disabled={!fixedProjectId || readOnly || busy} className="mt-2 block w-full text-xs" onChange={(event) => { void uploadMaterial(event.target.files?.[0]); event.target.value = ""; }} /></label>{materials.map((material) => <label key={material.id} className="mb-2 flex gap-2 rounded-lg border bg-white p-3 text-sm"><input type="checkbox" disabled={readOnly} checked={researchOptions.selected_material_ids.includes(material.id)} onChange={() => toggleSelection("selected_material_ids", material.id)} /><span className="min-w-0 break-words">{material.filename}<small className="mt-1 block text-slate-400">{Math.ceil(material.size_bytes / 1024)} KB</small></span></label>)}{materials.length === 0 && <p className="text-xs text-slate-400">暂无项目材料</p>}</section><section><h3 className="mb-2 text-xs font-semibold text-slate-500">已有论文</h3>{papers.map((paper) => <label key={paper.paper_id} className="mb-2 flex gap-2 rounded-lg border bg-white p-3 text-sm"><input type="checkbox" disabled={readOnly} checked={researchOptions.selected_paper_ids.includes(paper.paper_id)} onChange={() => toggleSelection("selected_paper_ids", paper.paper_id)} /><span>{paper.title}</span></label>)}{papers.length === 0 && <p className="text-xs text-slate-400">论文库暂无论文</p>}</section></div>
        <div className={rightTab === "notes" ? "" : "hidden"}>{fixedProjectId ? <WorkNotesPanel key={`${threadId}:${fixedProjectId}`} projectId={fixedProjectId} refreshKey={`${run?.id}:${run?.done}:${events.filter((item) => item.type.startsWith("memory.")).length}`} onDirtyChange={setNotesDirty} /> : <p className="text-sm text-slate-500">选择项目会话后查看工作笔记。</p>}</div>
      </div>
    </aside>
  </main>;
}

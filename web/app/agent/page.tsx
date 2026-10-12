"use client";

import {
  Bot,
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
import WorkspacePanel from "@/components/WorkspacePanel";
import type {
  ApprovalDecision,
  InterruptToolCall,
  Message,
  Run,
  RunEvent,
  RunInterrupt,
  RunKind,
  Thread,
  WorkspaceRunOptions,
} from "@/lib/types";

type DecisionMap = Record<string, "approve" | "reject">;
type InterruptKind = "approval" | "information_request" | "workspace_authorization";
const workspaceOperationLabels: Record<string, string> = {
  read_project_inputs: "读取项目材料",
  execute_offline_commands: "执行离线分析命令",
  write_task_candidates: "生成本次任务候选修改",
  compile_and_export: "编译与导出产物",
};

function isRunTerminal(run: Run | null): boolean {
  if (!run) return false;
  return (
    ["failed", "cancelled"].includes(run.status) ||
    (run.done && run.delivered)
  );
}

function getInterruptKind(
  interrupt: RunInterrupt | undefined,
): InterruptKind | null {
  if (!interrupt) return null;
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
  });
}

export default function AgentPage() {
  const [threads, setThreads] = useState<Thread[]>([]);
  const [threadId, setThreadId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [goal, setGoal] = useState("");
  const [mode, setMode] = useState("normal");
  const [runKind, setRunKind] = useState<RunKind>("async");
  const [run, setRun] = useState<Run | null>(null);
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [decisions, setDecisions] = useState<DecisionMap>({});
  const [information, setInformation] = useState("");
  const [busy, setBusy] = useState(false);
  const [workspaceOptions, setWorkspaceOptions] = useState<WorkspaceRunOptions>({});
  const [error, setError] = useState<string | null>(null);
  const threadIdRef = useRef<string | null>(null);

  useEffect(() => {
    threadIdRef.current = threadId;
  }, [threadId]);

  const handleError = useCallback((loadError: unknown, fallback: string) => {
    if (isUnauthorizedError(loadError)) {
      setThreads([]);
      setThreadId(null);
      setMessages([]);
      setRun(null);
      setEvents([]);
      setDecisions({});
      setInformation("");
      setError("请先登录后再继续。");
      return;
    }
    setError(loadError instanceof Error ? loadError.message : fallback);
  }, []);

  const loadThreads = useCallback(async () => {
    try {
      const loaded = await api.listThreads();
      setThreads(loaded);
      setThreadId((current) => {
        if (current && loaded.some((thread) => thread.id === current)) {
          return current;
        }
        return loaded[0]?.id ?? null;
      });
      setError(null);
    } catch (loadError) {
      handleError(loadError, "加载失败");
    }
  }, [handleError]);

  const loadMessages = useCallback(
    async (id: string) => {
      try {
        const loaded = await api.listMessages(id);
        if (threadIdRef.current === id) {
          setMessages(loaded);
        }
      } catch (loadError) {
        if (threadIdRef.current === id) {
          handleError(loadError, "加载消息失败");
        }
      }
    },
    [handleError],
  );

  useEffect(() => {
    void loadThreads();
  }, [loadThreads]);

  useEffect(() => {
    if (!threadId) {
      setMessages([]);
      return;
    }
    setMessages([]);
    void loadMessages(threadId);
  }, [threadId, loadMessages]);

  useEffect(() => {
    if (!run || isRunTerminal(run)) return;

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
        setEvents(nextEvents);

        if (isRunTerminal(nextRun)) {
          if (nextRun.done) {
            void loadMessages(activeThreadId);
          }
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
    loadMessages,
    handleError,
  ]);

  const interrupt = run?.state.interrupt;
  const interruptKind = getInterruptKind(interrupt);
  const pendingToolCalls = useMemo(
    () => getInterruptToolCalls(interrupt),
    [interrupt],
  );
  const currentInterruptKey = run
    ? `${run.id}:${interruptSignature(interrupt)}`
    : null;

  useEffect(() => {
    setDecisions({});
    setInformation("");
  }, [currentInterruptKey]);

  async function createThread() {
    try {
      const thread = await api.createThread("研究任务");
      setThreads((current) => [thread, ...current]);
      threadIdRef.current = thread.id;
      setThreadId(thread.id);
      setMessages([]);
      setRun(null);
      setEvents([]);
      setError(null);
    } catch (createError) {
      handleError(createError, "创建失败");
    }
  }

  function selectThread(id: string) {
    if (id === threadId) return;
    threadIdRef.current = id;
    setThreadId(id);
    setMessages([]);
    setRun(null);
    setEvents([]);
    setDecisions({});
    setInformation("");
    setError(null);
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!threadId || !goal.trim()) return;
    if (workspaceOptions.project_id && !workspaceOptions.target_path?.trim()) {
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
      const created = await api.createRun(
        threadId,
        goal.trim(),
        mode,
        runKind,
        workspaceOptions,
      );
      setRun(created);
      setEvents([]);
      setGoal("");
      await loadMessages(threadId);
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

    setBusy(true);
    try {
      setRun(
        await api.resumeRun(run.id, {
          type: "approval",
          decisions: payloadDecisions,
        }),
      );
      setError(null);
    } catch (decisionError) {
      handleError(decisionError, "审批提交失败");
    } finally {
      setBusy(false);
    }
  }

  async function submitInformation() {
    if (!run || !information.trim()) return;
    setBusy(true);
    try {
      setRun(
        await api.resumeRun(run.id, {
          type: "information_request",
          information: information.trim(),
        }),
      );
      setInformation("");
      setError(null);
    } catch (informationError) {
      handleError(informationError, "补充信息提交失败");
    } finally {
      setBusy(false);
    }
  }

  async function authorizeWorkspace(approved: boolean) {
    if (!run) return;
    setBusy(true);
    try {
      setRun(await api.resumeRun(run.id, { type: "workspace_authorization", approved }));
      setError(null);
    } catch (authorizationError) {
      handleError(authorizationError, "任务授权提交失败");
    } finally { setBusy(false); }
  }

  async function cancel() {
    if (!run) return;
    try {
      setRun(await api.cancelRun(run.id));
      setError(null);
    } catch (cancelError) {
      handleError(cancelError, "取消失败");
    }
  }

  async function retry() {
    if (!run) return;
    setBusy(true);
    try {
      setRun(await api.retryRun(run.id));
      setEvents([]);
      setError(null);
    } catch (retryError) {
      handleError(retryError, "重试失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto grid max-w-7xl gap-5 px-5 py-7 lg:grid-cols-[280px_1fr]">
      <aside className="rounded-lg border border-slate-200 bg-white">
        <div className="flex items-center justify-between border-b border-slate-100 px-4 py-3">
          <div className="flex items-center gap-2 text-sm font-semibold">
            <Bot size={16} />
            线程
          </div>
          <button
            aria-label="新建线程"
            className="rounded-md p-1.5 text-slate-500 hover:bg-slate-100"
            onClick={() => void createThread()}
            title="新建线程"
            type="button"
          >
            <Plus size={16} />
          </button>
        </div>
        <div className="max-h-[70vh] overflow-y-auto p-2">
          {threads.map((thread) => (
            <button
              className={`w-full rounded-md px-3 py-2 text-left text-sm ${
                thread.id === threadId
                  ? "bg-teal-50 text-teal-900"
                  : "hover:bg-slate-50"
              }`}
              key={thread.id}
              onClick={() => selectThread(thread.id)}
              type="button"
            >
              <div className="truncate font-medium">{thread.title}</div>
              <div className="mt-1 text-xs text-slate-500">
                {new Date(thread.updated_at).toLocaleString()}
              </div>
            </button>
          ))}
        </div>
      </aside>

      <section className="min-w-0 rounded-lg border border-slate-200 bg-white">
        <div className="p-5 pb-0"><WorkspacePanel onOptionsChange={setWorkspaceOptions} run={run} /></div>
        <div className="border-b border-slate-100 px-5 py-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="min-w-0">
              <h1 className="font-semibold">Agent 运行</h1>
              <p className="mt-1 truncate text-xs text-slate-500">
                {run
                  ? `${run.status} · ${run.kind} · ${run.id}`
                  : "等待任务"}
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              {run?.artifact_id ? (
                <a
                  className="inline-flex items-center gap-1.5 rounded-md border border-teal-300 px-3 py-1.5 text-xs font-medium text-teal-800 hover:bg-teal-50"
                  href={api.artifactDownloadUrl(run.artifact_id)}
                >
                  <Download size={14} />
                  下载产物
                </a>
              ) : null}
              {run && !isRunTerminal(run) ? (
                <button
                  className="rounded-md border border-slate-300 px-3 py-1.5 text-xs hover:bg-slate-50"
                  onClick={() => void cancel()}
                  type="button"
                >
                  取消
                </button>
              ) : null}
              {run && ["failed", "cancelled", "interrupted"].includes(run.status) ? (
                <button
                  className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 px-3 py-1.5 text-xs hover:bg-slate-50"
                  disabled={busy}
                  onClick={() => void retry()}
                  type="button"
                >
                  <RotateCcw size={14} />
                  重试
                </button>
              ) : null}
            </div>
          </div>
          {run ? (
            <div className="mt-3 flex flex-wrap gap-2 text-xs">
              <span className="rounded border border-slate-200 bg-slate-50 px-2 py-1 text-slate-600">
                done: {run.done ? "true" : "false"}
              </span>
              <span className="rounded border border-slate-200 bg-slate-50 px-2 py-1 text-slate-600">
                delivered: {run.delivered ? "true" : "false"}
              </span>
              <span
                className={`rounded border px-2 py-1 ${
                  run.delivery_status === "delivered"
                    ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                    : "border-amber-200 bg-amber-50 text-amber-800"
                }`}
              >
                delivery: {run.delivery_status}
              </span>
            </div>
          ) : null}
        </div>

        <div className="max-h-[52vh] space-y-3 overflow-y-auto p-5">
          {messages.map((message) => (
            <div
              className={`max-w-3xl rounded-lg px-4 py-3 text-sm ${
                message.role === "user"
                  ? "ml-auto bg-teal-700 text-white"
                  : "bg-slate-100 text-slate-800"
              }`}
              key={message.id}
            >
              <div className="whitespace-pre-wrap leading-6">
                {message.content}
              </div>
            </div>
          ))}
          {messages.length === 0 ? (
            <div className="py-16 text-center text-sm text-slate-500">
              新建线程后提交研究任务
            </div>
          ) : null}
        </div>

        {interruptKind === "workspace_authorization" ? (
          <div className="mx-5 mb-4 rounded-lg border border-amber-200 bg-amber-50 p-4">
            <h2 className="text-sm font-semibold text-amber-950">确认本次工作区任务</h2>
            <p className="mt-2 text-sm">项目：{interrupt?.project_id ?? String(interrupt?.arguments?.project_id ?? "未指定")}</p>
            <p className="mt-1 text-sm">目标文件：{interrupt?.target_path ?? String(interrupt?.arguments?.target_path ?? "未指定")}</p>
            <p className="mt-1 text-sm">操作范围：{interrupt?.task_type ?? String(interrupt?.arguments?.task_type ?? "工作区分析与候选文件生成")}</p>
            <p className="mt-1 text-sm">文本范围：{interrupt?.target_range ? `第 ${interrupt.target_range.start_line} 至 ${interrupt.target_range.end_line} 行` : "整个目标文件"}</p>
            <p className="mt-1 text-sm">引用附件：{interrupt?.attachment_ids?.length ?? 0} 份 · 基础版本：{interrupt?.base_version_id ?? "未提供"}</p>
            <p className="mt-1 text-sm">执行权限：{(interrupt?.operations ?? []).map((operation) => workspaceOperationLabels[operation] ?? operation).join("、") || "未提供"}</p>
            <p className="mt-1 text-sm">固定技能版本：{interrupt?.skills?.map((skill) => `${skill.namespace}/${skill.name}（${skill.skill_id}）`).join("、") || "无"}</p>
            <p className="mt-2 text-xs text-amber-900">授权后可执行本次任务。生成的正文修改仍需在候选面板中独立接受。</p>
            <div className="mt-3 flex gap-2"><button type="button" className="rounded border border-amber-700 px-3 py-2 text-sm" disabled={busy} onClick={() => void authorizeWorkspace(true)}>授权本次任务</button><button type="button" className="rounded border border-slate-300 px-3 py-2 text-sm" disabled={busy} onClick={() => void authorizeWorkspace(false)}>拒绝执行</button></div>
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
        ) : interruptKind === "information_request" ? (
          <div className="mx-5 mb-4 rounded-lg border border-sky-200 bg-sky-50 p-4">
            <div className="text-sm font-semibold text-sky-950">需要补充信息</div>
            {interrupt?.clarification ? (
              <p className="mt-2 text-sm text-sky-900">
                {interrupt.clarification}
              </p>
            ) : null}
            <textarea
              className="mt-3 min-h-24 w-full resize-y rounded-md border border-sky-300 bg-white px-3 py-2 text-sm outline-none focus:border-sky-600"
              onChange={(event) => setInformation(event.target.value)}
              placeholder="补充信息"
              value={information}
            />
            <button
              className="mt-3 inline-flex items-center gap-2 rounded-md bg-sky-800 px-3 py-2 text-xs font-medium text-white disabled:opacity-60"
              disabled={busy || !information.trim()}
              onClick={() => void submitInformation()}
              type="button"
            >
              <Send size={15} />
              提交补充
            </button>
          </div>
        ) : null}

        <form
          className="grid gap-3 border-t border-slate-100 p-5 md:grid-cols-[1fr_140px_150px_auto]"
          onSubmit={submit}
        >
          <textarea
            className="min-h-20 resize-y rounded-md border border-slate-300 px-3 py-2 text-sm outline-none focus:border-teal-600"
            onChange={(event) => setGoal(event.target.value)}
            placeholder="研究目标"
            value={goal}
          />
          <select
            aria-label="运行模式"
            className="rounded-md border border-slate-300 px-3 py-2 text-sm outline-none focus:border-teal-600"
            onChange={(event) => setMode(event.target.value)}
            value={mode}
          >
            <option value="simple">simple</option>
            <option value="normal">normal</option>
            <option value="complex">complex</option>
          </select>
          <select
            aria-label="运行类型"
            className="rounded-md border border-slate-300 px-3 py-2 text-sm outline-none focus:border-teal-600"
            onChange={(event) => setRunKind(event.target.value as RunKind)}
            value={runKind}
          >
            <option value="async">async</option>
            <option value="sync">sync</option>
          </select>
          <button
            className="inline-flex items-center justify-center gap-2 rounded-md bg-teal-700 px-4 py-2 text-sm font-medium text-white disabled:opacity-60"
            disabled={busy || !threadId}
            type="submit"
          >
            <Send size={16} />
            运行
          </button>
        </form>
        {error ? (
          <div className="mx-5 mb-5 rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
            {error}
          </div>
        ) : null}
        {events.length ? (
          <div className="border-t border-slate-100 px-5 py-4">
            <div className="mb-3 text-xs font-medium text-slate-500">事件</div>
            <div className="flex max-h-28 flex-wrap gap-2 overflow-y-auto">
              {events.slice(-20).map((event) => (
                <div
                  className={`rounded border px-2 py-1 text-xs ${
                    event.status === "failed"
                      ? "border-rose-200 bg-rose-50 text-rose-800"
                      : "border-slate-200 bg-slate-50 text-slate-600"
                  }`}
                  key={event.id}
                >
                  <span className="font-medium">
                    #{event.seq} {event.type}
                  </span>
                  {event.event_key ? (
                    <span className="ml-2 text-slate-400">
                      {event.event_key}
                    </span>
                  ) : null}
                </div>
              ))}
            </div>
          </div>
        ) : null}
      </section>
    </main>
  );
}

"use client";

import { Bot, Check, Plus, RotateCcw, Send, X } from "lucide-react";
import { FormEvent, useCallback, useEffect, useState } from "react";

import { api } from "@/lib/api";
import type { Message, Run, RunEvent, Thread } from "@/lib/types";

export default function AgentPage() {
  const [threads, setThreads] = useState<Thread[]>([]);
  const [threadId, setThreadId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [goal, setGoal] = useState("");
  const [mode, setMode] = useState("normal");
  const [run, setRun] = useState<Run | null>(null);
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadThreads = useCallback(async () => {
    try {
      const loaded = await api.listThreads();
      setThreads(loaded);
      if (!threadId && loaded[0]) setThreadId(loaded[0].id);
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : "加载失败");
    }
  }, [threadId]);

  const loadMessages = useCallback(async (id: string) => {
    setMessages(await api.listMessages(id));
  }, []);

  useEffect(() => {
    void loadThreads();
  }, [loadThreads]);

  useEffect(() => {
    if (threadId) void loadMessages(threadId);
  }, [threadId, loadMessages]);

  useEffect(() => {
    if (!run || ["completed", "failed", "cancelled"].includes(run.status)) return;
    const timer = window.setInterval(() => {
      void Promise.all([api.getRun(run.id), api.listRunEvents(run.id)])
        .then(([nextRun, nextEvents]) => {
          setRun(nextRun);
          setEvents(nextEvents);
          if (["completed", "failed", "cancelled"].includes(nextRun.status)) {
            if (threadId) void loadMessages(threadId);
          }
        })
        .catch((pollError: unknown) =>
          setError(pollError instanceof Error ? pollError.message : "轮询失败"),
        );
    }, 1200);
    return () => window.clearInterval(timer);
  }, [run, threadId, loadMessages]);

  async function createThread() {
    try {
      const thread = await api.createThread("研究任务");
      setThreads((current) => [thread, ...current]);
      setThreadId(thread.id);
      setMessages([]);
      setRun(null);
      setEvents([]);
    } catch (createError) {
      setError(createError instanceof Error ? createError.message : "创建失败");
    }
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!threadId || !goal.trim()) return;
    setBusy(true);
    try {
      const created = await api.createRun(threadId, goal.trim(), mode);
      setRun(created);
      setGoal("");
      await loadMessages(threadId);
      setError(null);
    } catch (runError) {
      setError(runError instanceof Error ? runError.message : "运行失败");
    } finally {
      setBusy(false);
    }
  }

  async function decide(approved: boolean) {
    if (!run) return;
    setBusy(true);
    try {
      setRun(await api.resumeRun(run.id, approved));
    } catch (decisionError) {
      setError(decisionError instanceof Error ? decisionError.message : "审批失败");
    } finally {
      setBusy(false);
    }
  }

  async function cancel() {
    if (!run) return;
    try {
      setRun(await api.cancelRun(run.id));
    } catch (cancelError) {
      setError(cancelError instanceof Error ? cancelError.message : "取消失败");
    }
  }

  async function retry() {
    if (!run) return;
    setBusy(true);
    try {
      setRun(await api.retryRun(run.id));
      setError(null);
    } catch (retryError) {
      setError(retryError instanceof Error ? retryError.message : "重试失败");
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
              onClick={() => setThreadId(thread.id)}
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
        <div className="border-b border-slate-100 px-5 py-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h1 className="font-semibold">Agent 运行</h1>
              <p className="mt-1 text-xs text-slate-500">
                {run ? `${run.status} · ${run.id}` : "等待任务"}
              </p>
            </div>
            <div className="flex gap-2">
              {run && !["completed", "failed", "cancelled", "interrupted"].includes(run.status) ? (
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
              <div className="whitespace-pre-wrap leading-6">{message.content}</div>
            </div>
          ))}
          {messages.length === 0 ? (
            <div className="py-16 text-center text-sm text-slate-500">
              新建线程后提交研究任务
            </div>
          ) : null}
        </div>

        {run?.state.interrupt ? (
          <div className="mx-5 mb-4 rounded-lg border border-amber-200 bg-amber-50 p-4">
            <div className="text-sm font-semibold text-amber-950">
              需要审批：{run.state.interrupt.tool_name}
            </div>
            <pre className="mt-3 overflow-x-auto rounded bg-white/70 p-3 text-xs text-amber-950">
              {JSON.stringify(run.state.interrupt.arguments ?? {}, null, 2)}
            </pre>
            <div className="mt-3 flex gap-2">
              <button
                className="inline-flex items-center gap-2 rounded-md bg-emerald-700 px-3 py-2 text-xs font-medium text-white"
                disabled={busy}
                onClick={() => void decide(true)}
                type="button"
              >
                <Check size={15} />
                批准
              </button>
              <button
                className="inline-flex items-center gap-2 rounded-md border border-rose-300 bg-white px-3 py-2 text-xs font-medium text-rose-700"
                disabled={busy}
                onClick={() => void decide(false)}
                type="button"
              >
                <X size={15} />
                拒绝
              </button>
            </div>
          </div>
        ) : null}

        <form
          className="grid gap-3 border-t border-slate-100 p-5 md:grid-cols-[1fr_140px_auto]"
          onSubmit={submit}
        >
          <textarea
            className="min-h-20 resize-y rounded-md border border-slate-300 px-3 py-2 text-sm outline-none focus:border-teal-600"
            onChange={(event) => setGoal(event.target.value)}
            placeholder="研究目标"
            value={goal}
          />
          <select
            className="rounded-md border border-slate-300 px-3 py-2 text-sm outline-none focus:border-teal-600"
            onChange={(event) => setMode(event.target.value)}
            value={mode}
          >
            <option value="simple">simple</option>
            <option value="normal">normal</option>
            <option value="complex">complex</option>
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
                    <span className="ml-2 text-slate-400">{event.event_key}</span>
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


import { useEffect, useMemo, useState } from 'react'
import {
  Bot,
  Pause,
  Plus,
  RefreshCw,
  RotateCcw,
  Square,
} from 'lucide-react'
import { AgentRunTimeline } from '@/components/AgentRunTimeline'
import { ApprovalDialog } from '@/components/ApprovalDialog'
import { EvidencePanel } from '@/components/EvidencePanel'
import {
  approvalOf,
  cancelAgentRun,
  createAgentRun,
  decideAgentApproval,
  getAgentRun,
  listAgentConversations,
  resumeAgentRun,
  retryAgentRun,
  subscribeAgentEvents,
} from '@/services/agentApi'
import type {
  AgentConversationDetail,
  AgentMode,
  AgentRunDetail,
} from '@/types'

const MODES: Array<{ value: AgentMode; label: string }> = [
  { value: 'fixed', label: '固定' },
  { value: 'react', label: 'ReAct' },
  { value: 'plan_execute', label: 'Plan' },
]

export function AgentWorkspace() {
  const [conversations, setConversations] = useState<AgentConversationDetail[]>(
    [],
  )
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null)
  const [detail, setDetail] = useState<AgentRunDetail | null>(null)
  const [goal, setGoal] = useState('')
  const [mode, setMode] = useState<AgentMode>('fixed')
  const [busy, setBusy] = useState(false)
  const [approvalBusy, setApprovalBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const pendingApproval = useMemo(
    () => approvalOf(detail?.approvals ?? []),
    [detail],
  )

  async function refreshConversations() {
    const loaded = await listAgentConversations()
    setConversations(loaded)
  }

  async function refreshRun(runId: string) {
    const loaded = await getAgentRun(runId)
    setDetail(loaded)
  }

  useEffect(() => {
    refreshConversations().catch((reason: unknown) => {
      setError(reason instanceof Error ? reason.message : '加载会话失败')
    })
  }, [])

  useEffect(() => {
    if (!selectedRunId) return
    let disposed = false
    let closeStream: (() => void) | undefined

    getAgentRun(selectedRunId)
      .then((loaded) => {
        if (disposed) return
        setDetail(loaded)
        closeStream = subscribeAgentEvents(
          selectedRunId,
          () => {
            void refreshRun(selectedRunId)
          },
        )
      })
      .catch((reason: unknown) => {
        if (!disposed) {
          setError(reason instanceof Error ? reason.message : '加载 Run 失败')
        }
      })

    return () => {
      disposed = true
      closeStream?.()
    }
  }, [selectedRunId])

  async function handleCreateRun() {
    const trimmed = goal.trim()
    if (!trimmed) return
    setBusy(true)
    setError(null)
    try {
      const created = await createAgentRun({ goal: trimmed, mode })
      setDetail(created)
      setSelectedRunId(created.run.id)
      setGoal('')
      await refreshConversations()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '创建任务失败')
    } finally {
      setBusy(false)
    }
  }

  async function handleConversationSelect(item: AgentConversationDetail) {
    if (!item.runs.length) {
      setDetail(null)
      setSelectedRunId(null)
      return
    }
    const latest = [...item.runs].sort((left, right) =>
      right.updated_at.localeCompare(left.updated_at),
    )[0]
    setSelectedRunId(latest.id)
  }

  async function handleApproval(approved: boolean, reason?: string) {
    if (!detail || !pendingApproval) return
    setApprovalBusy(true)
    setError(null)
    try {
      const updated = await decideAgentApproval(
        detail.run.id,
        pendingApproval.id,
        approved,
        reason,
      )
      setDetail(updated)
    } catch (reasonValue) {
      setError(
        reasonValue instanceof Error ? reasonValue.message : '审批失败',
      )
    } finally {
      setApprovalBusy(false)
    }
  }

  async function handleResume() {
    if (!detail) return
    setBusy(true)
    try {
      setDetail(await resumeAgentRun(detail.run.id))
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '恢复失败')
    } finally {
      setBusy(false)
    }
  }

  async function handleCancel() {
    if (!detail) return
    setBusy(true)
    try {
      setDetail(await cancelAgentRun(detail.run.id))
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '取消失败')
    } finally {
      setBusy(false)
    }
  }

  async function handleRetry() {
    if (!detail) return
    setBusy(true)
    try {
      const retried = await retryAgentRun(detail.run.id)
      setDetail(retried)
      setSelectedRunId(retried.run.id)
      await refreshConversations()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '重试失败')
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="mx-auto grid max-w-[1600px] gap-6 px-4 py-6 sm:px-6 lg:grid-cols-[320px,minmax(0,1fr)]">
      <aside className="min-w-0 rounded-lg border border-neutral-200 bg-white shadow-sm">
        <div className="flex items-center justify-between border-b border-neutral-200 p-4">
          <div className="flex items-center gap-2">
            <Bot className="h-4 w-4 text-indigo-600" aria-hidden="true" />
            <h1 className="text-base font-semibold">Agent 会话</h1>
          </div>
          <button
            type="button"
            aria-label="新建任务"
            onClick={() => {
              setSelectedRunId(null)
              setDetail(null)
            }}
            className="inline-flex h-8 w-8 items-center justify-center rounded-md border border-neutral-300 text-neutral-600 hover:bg-neutral-50"
          >
            <Plus className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>
        <ul className="max-h-[70vh] divide-y divide-neutral-100 overflow-y-auto">
          {conversations.map((item) => {
            const latestRun = item.runs.at(-1)
            return (
              <li key={item.conversation.id}>
                <button
                  type="button"
                  onClick={() => void handleConversationSelect(item)}
                  className="w-full px-4 py-3 text-left hover:bg-neutral-50"
                >
                  <p className="truncate text-sm font-medium text-neutral-900">
                    {latestRun
                      ? latestRun.mode
                      : '尚未创建任务'}
                  </p>
                  <p className="mt-1 text-xs text-neutral-500">
                    {latestRun?.status ?? item.conversation.updated_at}
                  </p>
                </button>
              </li>
            )
          })}
        </ul>
      </aside>

      <section className="min-w-0 overflow-hidden rounded-lg border border-neutral-200 bg-white shadow-sm">
        <div className="border-b border-neutral-200 p-4 sm:p-5">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h2 className="text-lg font-semibold text-neutral-900">
                Agent 工作台
              </h2>
              <p className="mt-1 text-sm text-neutral-500">
                创建任务并观察计划、工具调用和证据链。
              </p>
            </div>
            {detail ? (
              <div className="flex flex-wrap gap-2">
                {(detail.run.status === 'WAITING_FOR_INPUT' ||
                  detail.run.status === 'PAUSED') && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void handleResume()}
                    className="inline-flex h-9 items-center gap-2 rounded-md border border-neutral-300 px-3 text-sm font-medium hover:bg-neutral-50 disabled:opacity-50"
                  >
                    <RefreshCw className="h-4 w-4" aria-hidden="true" />
                    恢复
                  </button>
                )}
                {detail.run.status === 'FAILED' && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void handleRetry()}
                    className="inline-flex h-9 items-center gap-2 rounded-md border border-neutral-300 px-3 text-sm font-medium hover:bg-neutral-50 disabled:opacity-50"
                  >
                    <RotateCcw className="h-4 w-4" aria-hidden="true" />
                    重试
                  </button>
                )}
                {!['SUCCEEDED', 'FAILED', 'CANCELLED'].includes(
                  detail.run.status,
                ) && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void handleCancel()}
                    className="inline-flex h-9 items-center gap-2 rounded-md border border-neutral-300 px-3 text-sm font-medium hover:bg-neutral-50 disabled:opacity-50"
                  >
                    <Square className="h-4 w-4" aria-hidden="true" />
                    取消
                  </button>
                )}
              </div>
            ) : null}
          </div>

          <label className="mt-4 block text-sm font-medium text-neutral-700">
            Agent 任务
            <textarea
              aria-label="Agent 任务"
              value={goal}
              onChange={(event) => setGoal(event.target.value)}
              className="mt-1 min-h-24 w-full rounded-md border border-neutral-300 px-3 py-2 text-sm outline-none focus:border-indigo-500"
            />
          </label>
          <div className="mt-3 flex flex-wrap items-center justify-between gap-3">
            <div className="flex gap-1 rounded-md border border-neutral-200 p-1">
              {MODES.map((item) => (
                <button
                  key={item.value}
                  type="button"
                  aria-pressed={mode === item.value}
                  onClick={() => setMode(item.value)}
                  className={`h-8 rounded px-3 text-sm ${
                    mode === item.value
                      ? 'bg-neutral-900 text-white'
                      : 'text-neutral-600 hover:bg-neutral-100'
                  }`}
                >
                  {item.label}
                </button>
              ))}
            </div>
            <button
              type="button"
              disabled={busy || !goal.trim()}
              onClick={() => void handleCreateRun()}
              className="inline-flex h-9 items-center gap-2 rounded-md bg-indigo-600 px-4 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
            >
              <Bot className="h-4 w-4" aria-hidden="true" />
              开始任务
            </button>
          </div>
          {error ? (
            <p className="mt-3 text-sm text-red-600">{error}</p>
          ) : null}
        </div>

        {detail ? (
          <>
            <AgentRunTimeline detail={detail} />
            <EvidencePanel detail={detail} />
          </>
        ) : (
          <div className="flex min-h-72 items-center justify-center p-8 text-center">
            <div>
              <Pause className="mx-auto h-7 w-7 text-neutral-400" aria-hidden="true" />
              <p className="mt-2 text-sm text-neutral-500">
                选择一个会话或创建新的 Agent 任务
              </p>
            </div>
          </div>
        )}
      </section>

      <ApprovalDialog
        approval={pendingApproval}
        busy={approvalBusy}
        onDecision={(approved, reason) => void handleApproval(approved, reason)}
      />
    </main>
  )
}

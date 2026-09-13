import { useEffect, useMemo, useRef, useState } from 'react'
import { MessageList } from '@/components/MessageList'
import { RecommendationContextPanel } from '@/components/RecommendationContextPanel'
import { ThreadList } from '@/components/ThreadList'
import {
  createRecommendationThread,
  deleteRecommendationThread,
  getRecommendationThread,
  listRecommendationThreads,
  sendRecommendationMessage,
  updateRecommendationThread,
} from '@/services/api'
import type {
  MessageRecord,
  RecommendationTurnResponse,
  ThreadRecord,
} from '@/types'

function upsertMessage(
  messages: MessageRecord[],
  incoming: MessageRecord,
): MessageRecord[] {
  const index = messages.findIndex((message) => message.id === incoming.id)
  if (index < 0) return [...messages, incoming]

  return messages.map((message, messageIndex) =>
    messageIndex === index ? incoming : message,
  )
}

function mergeTurnMessages(
  messages: MessageRecord[],
  response: RecommendationTurnResponse,
  optimisticId: string | null,
) {
  let next = optimisticId
    ? messages.filter((message) => message.id !== optimisticId)
    : messages

  next = upsertMessage(next, response.user_message)
  if (response.assistant_message) {
    next = upsertMessage(next, response.assistant_message)
  }

  return next
}

function latestAssistantMessage(messages: MessageRecord[]) {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    if (messages[index].role === 'assistant') return messages[index]
  }
  return null
}

export function RecommendationWorkspace({
  onOpenPaper,
}: {
  onOpenPaper: (paperId: string) => void
}) {
  const [threads, setThreads] = useState<ThreadRecord[]>([])
  const [activeThreadId, setActiveThreadId] = useState<string | null>(null)
  const [messages, setMessages] = useState<MessageRecord[]>([])
  const [turn, setTurn] = useState<RecommendationTurnResponse | null>(null)
  const [topK, setTopK] = useState(5)
  const [loadingThreads, setLoadingThreads] = useState(true)
  const [loadingThread, setLoadingThread] = useState(false)
  const [sending, setSending] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const activeThreadIdRef = useRef<string | null>(null)

  function selectThread(threadId: string | null) {
    activeThreadIdRef.current = threadId
    setActiveThreadId(threadId)
  }

  useEffect(() => {
    activeThreadIdRef.current = activeThreadId
  }, [activeThreadId])

  useEffect(() => {
    let cancelled = false
    setLoadingThreads(true)

    listRecommendationThreads()
      .then((loadedThreads) => {
        if (cancelled) return
        setThreads(loadedThreads)
        if (!activeThreadIdRef.current) {
          selectThread(loadedThreads[0]?.id ?? null)
        }
      })
      .catch((requestError) => {
        if (!cancelled) {
          setError(
            requestError instanceof Error ? requestError.message : '加载会话失败',
          )
        }
      })
      .finally(() => {
        if (!cancelled) setLoadingThreads(false)
      })

    return () => {
      cancelled = true
    }
  }, [])

  useEffect(() => {
    if (!activeThreadId) {
      setMessages([])
      setTurn(null)
      return
    }

    let cancelled = false
    setLoadingThread(true)
    setError(null)
    setTurn(null)

    getRecommendationThread(activeThreadId)
      .then((response) => {
        if (cancelled) return
        setMessages(response.messages)
        setThreads((current) =>
          current.map((thread) =>
            thread.id === response.thread.id ? response.thread : thread,
          ),
        )
      })
      .catch((requestError) => {
        if (!cancelled) {
          setMessages([])
          setError(
            requestError instanceof Error ? requestError.message : '加载会话失败',
          )
        }
      })
      .finally(() => {
        if (!cancelled) setLoadingThread(false)
      })

    return () => {
      cancelled = true
    }
  }, [activeThreadId])

  const activeTurn = turn?.thread.id === activeThreadId ? turn : null
  const lastAssistant = latestAssistantMessage(messages)
  const contextSources = activeTurn?.sources ?? lastAssistant?.sources ?? []
  const contextReport = activeTurn?.report ?? lastAssistant?.report ?? null

  const activeThread = useMemo(
    () => threads.find((thread) => thread.id === activeThreadId) ?? null,
    [activeThreadId, threads],
  )

  async function handleCreate() {
    if (sending) return
    setBusy(true)
    setError(null)
    try {
      const thread = await createRecommendationThread()
      setThreads((current) => [thread, ...current])
      setMessages([])
      setTurn(null)
      selectThread(thread.id)
    } catch (requestError) {
      setError(
        requestError instanceof Error ? requestError.message : '创建会话失败',
      )
    } finally {
      setBusy(false)
    }
  }

  async function handleRename(threadId: string, title: string) {
    if (sending) return
    setBusy(true)
    setError(null)
    try {
      const thread = await updateRecommendationThread(threadId, { title })
      setThreads((current) =>
        current.map((item) => (item.id === thread.id ? thread : item)),
      )
      setTurn((current) =>
        current?.thread.id === thread.id ? { ...current, thread } : current,
      )
    } catch (requestError) {
      setError(
        requestError instanceof Error ? requestError.message : '重命名会话失败',
      )
    } finally {
      setBusy(false)
    }
  }

  async function handleDelete(threadId: string) {
    if (sending) return
    setBusy(true)
    setError(null)
    try {
      await deleteRecommendationThread(threadId)
      const remaining = threads.filter((thread) => thread.id !== threadId)
      setThreads(remaining)
      if (activeThreadId === threadId) {
        selectThread(remaining[0]?.id ?? null)
        setMessages([])
        setTurn(null)
      }
    } catch (requestError) {
      setError(
        requestError instanceof Error ? requestError.message : '删除会话失败',
      )
    } finally {
      setBusy(false)
    }
  }

  async function submitMessage(
    content: string,
    retryMessage?: MessageRecord,
  ) {
    if (!activeThreadId || sending) return

    const requestThreadId = activeThreadId
    const optimisticId = retryMessage
      ? retryMessage.id.startsWith('optimistic-')
        ? retryMessage.id
        : null
      : `optimistic-${Date.now()}`
    if (retryMessage) {
      setMessages((current) =>
        current.map((message) =>
          message.id === retryMessage.id
            ? { ...message, status: 'pending', error: null }
            : message,
        ),
      )
    } else {
      const now = new Date().toISOString()
      setMessages((current) => [
        ...current,
        {
          id: optimisticId!,
          thread_id: requestThreadId,
          role: 'user',
          content,
          status: 'pending',
          sources: [],
          memory: null,
          created_at: now,
        },
      ])
    }

    setSending(true)
    setError(null)
    try {
      const canRetryById =
        retryMessage && !retryMessage.id.startsWith('optimistic-')
      const response = await sendRecommendationMessage(requestThreadId, {
        content,
        top_k: topK,
        ...(canRetryById ? { retry_message_id: retryMessage.id } : {}),
      })

      if (activeThreadIdRef.current !== requestThreadId) return

      setMessages((current) =>
        mergeTurnMessages(current, response, optimisticId),
      )
      setTurn(response)
      setThreads((current) => [
        response.thread,
        ...current.filter((thread) => thread.id !== response.thread.id),
      ])
    } catch (requestError) {
      if (activeThreadIdRef.current !== requestThreadId) return

      const message =
        requestError instanceof Error ? requestError.message : '生成建议失败'
      setMessages((current) =>
        current.map((item) =>
          (optimisticId && item.id === optimisticId) ||
          (retryMessage && item.id === retryMessage.id)
            ? { ...item, status: 'failed', error: message }
            : item,
        ),
      )
    } finally {
      setSending(false)
    }
  }

  return (
    <div className="mx-auto max-w-[1600px] px-4 py-5 sm:px-6">
      <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-neutral-900">实验建议</h1>
          <p className="mt-1 text-sm text-neutral-500">
            {activeThread?.title || '选择或创建会话开始追问'}
          </p>
        </div>
        {error ? (
          <p
            role="alert"
            className="max-w-2xl break-words text-sm text-red-600"
          >
            {error}
          </p>
        ) : null}
      </div>

      <div className="grid gap-4 lg:grid-cols-[260px,minmax(0,1fr),380px]">
        <aside className="min-w-0 self-start rounded-lg border border-neutral-200 bg-white shadow-sm lg:sticky lg:top-4">
          <ThreadList
            threads={threads}
            activeThreadId={activeThreadId}
            loading={loadingThreads}
            busy={busy}
            disabled={sending}
            onSelect={(threadId) => {
              if (!sending) selectThread(threadId)
            }}
            onCreate={() => {
              void handleCreate()
            }}
            onRename={(threadId, title) => {
              void handleRename(threadId, title)
            }}
            onDelete={(threadId) => {
              void handleDelete(threadId)
            }}
          />
        </aside>

        <section className="min-w-0 rounded-lg border border-neutral-200 bg-white shadow-sm">
          <MessageList
            messages={messages}
            loading={loadingThread}
            sending={sending}
            topK={topK}
            onTopKChange={setTopK}
            onSend={(content, selectedTopK) => {
              setTopK(selectedTopK)
              return submitMessage(content)
            }}
            onRetry={(message) => submitMessage(message.content, message)}
          />
        </section>

        <aside className="min-w-0 self-start rounded-lg border border-neutral-200 bg-white shadow-sm lg:sticky lg:top-4">
          <RecommendationContextPanel
            sources={contextSources}
            report={contextReport}
            onOpenPaper={onOpenPaper}
          />
        </aside>
      </div>
    </div>
  )
}

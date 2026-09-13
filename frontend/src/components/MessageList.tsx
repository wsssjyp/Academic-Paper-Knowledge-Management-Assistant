import { MessageCircle, RotateCcw, SendHorizontal } from 'lucide-react'
import { useState } from 'react'
import { Badge, Button, Input, Textarea } from '@/components/ui'
import { EmptyState } from '@/components/EmptyState'
import { Section } from '@/components/Section'
import { Spinner } from '@/components/Spinner'
import type { MessageRecord, RecommendationSource } from '@/types'

function SourceSummary({ sources }: { sources: RecommendationSource[] }) {
  if (sources.length === 0) return null

  return (
    <div className="mt-3 rounded-md border border-neutral-200 bg-neutral-50 p-3">
      <p className="text-xs font-medium text-neutral-500">本轮来源</p>
      <ul className="mt-2 grid gap-1">
        {sources.map((source) => (
          <li key={`${source.paper_id}-${source.rank}`} className="text-xs text-neutral-700">
            <span className="font-medium">{source.title || source.paper_id}</span>
            <span className="ml-2 text-neutral-500">
              第 {source.rank} 名 · 综合分 {source.score.toFixed(4)}
            </span>
          </li>
        ))}
      </ul>
    </div>
  )
}

function MessageBubble({
  message,
  onRetry,
  retrying,
}: {
  message: MessageRecord
  onRetry: (message: MessageRecord) => void
  retrying: boolean
}) {
  const isUser = message.role === 'user'

  return (
    <article
      className={[
        'max-w-[92%] rounded-lg border px-4 py-3',
        isUser
          ? 'ml-auto border-indigo-200 bg-indigo-50'
          : 'mr-auto border-neutral-200 bg-white',
      ].join(' ')}
    >
      <div className="mb-2 flex items-center justify-between gap-3">
        <span className="text-xs font-semibold text-neutral-500">
          {isUser ? '我' : '实验建议'}
        </span>
        {message.status === 'pending' ? (
          <Badge tone="brand">生成中</Badge>
        ) : message.status === 'failed' ? (
          <Badge className="bg-red-50 text-red-700">失败</Badge>
        ) : null}
      </div>

      <p className="whitespace-pre-wrap break-words text-sm leading-6 text-neutral-800">
        {message.content || '未返回文本内容'}
      </p>

      {message.rewritten_query && message.rewritten_query !== message.content ? (
        <p className="mt-3 break-words text-xs leading-5 text-neutral-500">
          检索问题：{message.rewritten_query}
        </p>
      ) : null}

      {!isUser ? <SourceSummary sources={message.sources} /> : null}

      {message.status === 'failed' ? (
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
          <p className="min-w-0 break-words text-xs text-red-600">
            {message.error || '生成失败，请重试'}
          </p>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => onRetry(message)}
            disabled={retrying}
          >
            <RotateCcw className="h-4 w-4" aria-hidden="true" />
            重试
          </Button>
        </div>
      ) : null}
    </article>
  )
}

export function MessageList({
  messages,
  loading,
  sending,
  topK,
  onTopKChange,
  onSend,
  onRetry,
}: {
  messages: MessageRecord[]
  loading: boolean
  sending: boolean
  topK: number
  onTopKChange: (topK: number) => void
  onSend: (content: string, topK: number) => Promise<void>
  onRetry: (message: MessageRecord) => Promise<void>
}) {
  const [content, setContent] = useState('')

  async function submit() {
    const value = content.trim()
    if (!value || sending) return
    await onSend(value, topK)
    setContent('')
  }

  return (
    <Section title="对话" className="flex min-h-[640px] flex-col">
      <div className="flex min-h-0 flex-1 flex-col gap-4">
        <div className="min-h-[420px] flex-1 overflow-y-auto pr-1">
          {loading ? (
            <div className="flex min-h-[320px] items-center justify-center">
              <Spinner />
            </div>
          ) : messages.length === 0 && !sending ? (
            <EmptyState icon={MessageCircle} label="输入实验方向开始追问" />
          ) : (
            <div className="grid gap-4">
              {messages.map((message) => (
                <MessageBubble
                  key={message.id}
                  message={message}
                  onRetry={(failedMessage) => {
                    void onRetry(failedMessage)
                  }}
                  retrying={sending}
                />
              ))}
              {sending && !messages.some((message) => message.status === 'pending') ? (
                <div className="mr-auto rounded-lg border border-neutral-200 bg-white px-4 py-3">
                  <Spinner />
                </div>
              ) : null}
            </div>
          )}
        </div>

        <form
          className="grid shrink-0 gap-3 border-t border-neutral-200 pt-4"
          onSubmit={(event) => {
            event.preventDefault()
            void submit()
          }}
        >
          <Textarea
            value={content}
            onChange={(event) => setContent(event.target.value)}
            placeholder="继续说明你的实验方向、资源或约束"
            aria-label="研究问题"
            className="min-h-24"
            disabled={sending}
          />

          <div className="flex flex-wrap items-end justify-between gap-3">
            <label className="grid gap-1 text-xs font-medium text-neutral-600">
              Top-K
              <Input
                type="number"
                min={1}
                max={10}
                value={topK}
                onChange={(event) => {
                  const next = Number(event.target.value)
                  onTopKChange(
                    Number.isFinite(next) ? Math.min(10, Math.max(1, next)) : 5,
                  )
                }}
                className="w-20"
                aria-label="Top-K"
              />
            </label>

            <Button type="submit" disabled={sending || !content.trim()}>
              <SendHorizontal className="h-4 w-4" aria-hidden="true" />
              {sending ? '生成中' : '发送追问'}
            </Button>
          </div>
        </form>
      </div>
    </Section>
  )
}

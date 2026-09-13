import { Check, MessageSquare, Pencil, Plus, Trash2, X } from 'lucide-react'
import { useState } from 'react'
import { Button, Input } from '@/components/ui'
import { EmptyState } from '@/components/EmptyState'
import { Section } from '@/components/Section'
import { Spinner } from '@/components/Spinner'
import type { ThreadRecord } from '@/types'

export function ThreadList({
  threads,
  activeThreadId,
  loading,
  busy,
  disabled,
  onSelect,
  onCreate,
  onRename,
  onDelete,
}: {
  threads: ThreadRecord[]
  activeThreadId: string | null
  loading: boolean
  busy: boolean
  disabled: boolean
  onSelect: (threadId: string) => void
  onCreate: () => void
  onRename: (threadId: string, title: string) => void
  onDelete: (threadId: string) => void
}) {
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editingTitle, setEditingTitle] = useState('')

  function beginRename(thread: ThreadRecord) {
    setEditingId(thread.id)
    setEditingTitle(thread.title)
  }

  function submitRename(threadId: string) {
    const title = editingTitle.trim()
    if (title) onRename(threadId, title)
    setEditingId(null)
  }

  return (
    <Section
      title="会话"
      action={
        <Button
          type="button"
          size="sm"
          onClick={onCreate}
          disabled={busy || disabled}
          aria-label="创建会话"
          title="创建会话"
        >
          <Plus className="h-4 w-4" aria-hidden="true" />
          新建
        </Button>
      }
    >
      {loading ? (
        <div className="flex min-h-32 items-center justify-center">
          <Spinner />
        </div>
      ) : threads.length === 0 ? (
        <EmptyState icon={MessageSquare} label="暂无会话" />
      ) : (
        <ul className="grid gap-2">
          {threads.map((thread) => {
            const active = thread.id === activeThreadId
            const editing = thread.id === editingId

            return (
              <li
                key={thread.id}
                className={[
                  'rounded-md border p-2 transition-colors',
                  active
                    ? 'border-indigo-300 bg-indigo-50'
                    : 'border-neutral-200 bg-white',
                ].join(' ')}
              >
                {editing ? (
                  <form
                    className="grid gap-2"
                    onSubmit={(event) => {
                      event.preventDefault()
                      submitRename(thread.id)
                    }}
                  >
                    <Input
                      value={editingTitle}
                      onChange={(event) => setEditingTitle(event.target.value)}
                      aria-label="会话标题"
                      autoFocus
                      disabled={busy || disabled}
                    />
                    <div className="flex justify-end gap-1">
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        onClick={() => setEditingId(null)}
                        aria-label="取消重命名"
                        title="取消"
                      >
                        <X className="h-4 w-4" aria-hidden="true" />
                      </Button>
                      <Button
                        type="submit"
                        size="icon"
                        aria-label="确认重命名"
                        title="确认"
                        disabled={!editingTitle.trim() || busy || disabled}
                      >
                        <Check className="h-4 w-4" aria-hidden="true" />
                      </Button>
                    </div>
                  </form>
                ) : (
                  <div className="flex min-w-0 items-center gap-1">
                    <button
                      type="button"
                      onClick={() => onSelect(thread.id)}
                      disabled={disabled}
                      className="min-w-0 flex-1 rounded px-2 py-2 text-left hover:bg-white/70"
                    >
                      <span className="block truncate text-sm font-medium text-neutral-900">
                        {thread.title || '未命名会话'}
                      </span>
                      <span className="mt-1 block text-xs text-neutral-500">
                        {thread.summary || '尚无记忆摘要'}
                      </span>
                    </button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon"
                      onClick={() => beginRename(thread)}
                      disabled={busy || disabled}
                      aria-label={`重命名 ${thread.title}`}
                      title="重命名"
                    >
                      <Pencil className="h-4 w-4" aria-hidden="true" />
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon"
                      onClick={() => onDelete(thread.id)}
                      disabled={busy || disabled}
                      aria-label={`删除 ${thread.title}`}
                      title="删除"
                      className="text-red-600 hover:bg-red-50 hover:text-red-700"
                    >
                      <Trash2 className="h-4 w-4" aria-hidden="true" />
                    </Button>
                  </div>
                )}
              </li>
            )
          })}
        </ul>
      )}
    </Section>
  )
}

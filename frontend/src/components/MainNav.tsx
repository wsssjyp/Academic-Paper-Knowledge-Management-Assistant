import { Bot, FlaskConical, Library, UserRound } from 'lucide-react'
import { clsx } from 'clsx'
import type { WorkspaceKey } from '@/types'

const items: Array<{
  key: WorkspaceKey
  label: string
  icon: typeof Library
}> = [
  { key: 'library', label: '论文库', icon: Library },
  { key: 'agent', label: 'Agent', icon: Bot },
  { key: 'recommendations', label: '实验建议', icon: FlaskConical },
  { key: 'research', label: '我的研究', icon: UserRound },
]

export function MainNav({
  activeWorkspace,
  onWorkspaceChange,
}: {
  activeWorkspace: WorkspaceKey
  onWorkspaceChange: (workspace: WorkspaceKey) => void
}) {
  return (
    <nav aria-label="工作区导航" className="flex min-w-0 items-center gap-1">
      {items.map((item) => {
        const Icon = item.icon
        const active = activeWorkspace === item.key

        return (
          <button
            key={item.key}
            type="button"
            aria-current={active ? 'page' : undefined}
            onClick={() => onWorkspaceChange(item.key)}
            className={clsx(
              'inline-flex h-9 items-center gap-2 rounded-md px-3 text-sm font-medium transition-colors',
              active
                ? 'bg-neutral-900 text-white'
                : 'text-neutral-600 hover:bg-neutral-100 hover:text-neutral-900',
            )}
          >
            <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{item.label}</span>
          </button>
        )
      })}
    </nav>
  )
}

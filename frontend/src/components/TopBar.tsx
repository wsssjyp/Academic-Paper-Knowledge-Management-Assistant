import { BookOpen } from 'lucide-react'
import { MainNav } from '@/components/MainNav'
import { StatusPill } from '@/components/StatusPill'
import type { WorkspaceKey } from '@/types'

const workspaceTitles: Record<WorkspaceKey, string> = {
  library: '论文库',
  agent: 'Agent',
  recommendations: '实验建议',
  research: '我的研究',
}

export function TopBar({
  backendOnline,
  activeWorkspace,
  onWorkspaceChange,
}: {
  backendOnline: boolean
  activeWorkspace: WorkspaceKey
  onWorkspaceChange: (workspace: WorkspaceKey) => void
}) {
  return (
    <header className="h-16 border-b border-neutral-200 bg-white px-4 sm:px-6">
      <div className="mx-auto flex h-full max-w-[1600px] items-center gap-5">
        <div className="flex shrink-0 items-center gap-3">
          <span className="inline-flex h-9 w-9 items-center justify-center rounded-md bg-indigo-600">
            <BookOpen className="h-5 w-5 text-white" aria-hidden="true" />
          </span>
          <div className="min-w-0">
            <p className="text-sm font-semibold text-neutral-900">
              {workspaceTitles[activeWorkspace]}
            </p>
            <p className="text-xs text-neutral-500">论文助手</p>
          </div>
        </div>

        <div className="min-w-0 flex-1 overflow-x-auto">
          <MainNav
            activeWorkspace={activeWorkspace}
            onWorkspaceChange={onWorkspaceChange}
          />
        </div>

        <div className="shrink-0">
          <StatusPill connected={backendOnline} />
        </div>
      </div>
    </header>
  )
}

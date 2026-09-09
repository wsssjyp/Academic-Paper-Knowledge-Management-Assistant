import { BookOpen } from 'lucide-react'
import { StatusPill } from '@/components/StatusPill'

export function TopBar({ backendOnline }: { backendOnline: boolean }) {
  return (
    <header className="h-16 border-b border-neutral-200 bg-white px-4 sm:px-6">
      <div className="mx-auto flex h-full max-w-7xl items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <span className="inline-flex h-9 w-9 items-center justify-center rounded-md bg-indigo-600">
            <BookOpen className="h-5 w-5 text-white" aria-hidden="true" />
          </span>
          <div className="min-w-0">
            <p className="text-sm font-semibold text-neutral-900">论文助手</p>
            <p className="text-xs text-neutral-500">实验方向与知识图谱</p>
          </div>
        </div>
        <StatusPill connected={backendOnline} />
      </div>
    </header>
  )
}

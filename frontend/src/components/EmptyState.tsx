import type { LucideIcon } from 'lucide-react'

export function EmptyState({
  icon: Icon,
  label,
}: {
  icon: LucideIcon
  label: string
}) {
  return (
    <div className="flex min-h-[280px] items-center justify-center px-6 py-8">
      <div className="flex flex-col items-center gap-3">
        <Icon className="h-10 w-10 text-neutral-400" aria-hidden="true" />
        <p className="text-sm text-neutral-500">{label}</p>
      </div>
    </div>
  )
}

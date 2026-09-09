import { HeartPulse } from 'lucide-react'
import { clsx } from 'clsx'

export function StatusPill({ connected }: { connected: boolean }) {
  const tone = connected
    ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
    : 'bg-red-50 text-red-700 border-red-200'

  return (
    <span
      aria-live="polite"
      className={clsx(
        'inline-flex h-8 items-center gap-2 rounded-md border px-3 text-xs font-medium',
        tone,
      )}
    >
      <HeartPulse className="h-4 w-4" aria-hidden="true" />
      {connected ? '在线' : '离线'}
    </span>
  )
}

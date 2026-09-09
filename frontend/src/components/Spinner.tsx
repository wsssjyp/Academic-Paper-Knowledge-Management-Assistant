import { Loader2 } from 'lucide-react'

export function Spinner() {
  return (
    <span className="inline-flex items-center gap-2 text-sm text-neutral-600">
      <Loader2 className="h-5 w-5 animate-spin" aria-hidden="true" />
      处理中
    </span>
  )
}

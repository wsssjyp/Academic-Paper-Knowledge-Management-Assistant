import { clsx } from 'clsx'
import { twMerge } from 'tailwind-merge'

type Tone = 'neutral' | 'brand' | 'accent'

const toneClass: Record<Tone, string> = {
  neutral: 'bg-neutral-100 text-neutral-700',
  brand: 'bg-indigo-50 text-indigo-700',
  accent: 'bg-emerald-50 text-emerald-700',
}

export function Badge({
  children,
  tone = 'neutral',
  className,
}: {
  children: React.ReactNode
  tone?: Tone
  className?: string
}) {
  return (
    <span
      className={twMerge(
        clsx(
          'inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs font-medium',
          toneClass[tone],
        ),
        className,
      )}
    >
      {children}
    </span>
  )
}

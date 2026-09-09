import { clsx } from 'clsx'
import { twMerge } from 'tailwind-merge'

export function Section({
  title,
  action,
  children,
  className,
}: {
  title: string
  action?: React.ReactNode
  children: React.ReactNode
  className?: string
}) {
  return (
    <section
      className={twMerge(
        clsx('border-b border-neutral-200 bg-white/70 px-6 py-5', className),
      )}
    >
      <div className="mb-4 flex h-8 items-center justify-between gap-4">
        <h2 className="text-sm font-semibold text-neutral-900">{title}</h2>
        {action}
      </div>
      <div className="min-w-0">{children}</div>
    </section>
  )
}

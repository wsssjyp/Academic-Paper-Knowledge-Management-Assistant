import { clsx } from 'clsx'
import { twMerge } from 'tailwind-merge'

export function Textarea({
  className,
  ...props
}: React.TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return (
    <textarea
      className={twMerge(
        clsx(
          'min-h-[104px] w-full rounded-md border border-neutral-300 bg-white p-3 text-sm text-neutral-900 placeholder:text-neutral-400 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500',
          className,
        ),
      )}
      {...props}
    />
  )
}

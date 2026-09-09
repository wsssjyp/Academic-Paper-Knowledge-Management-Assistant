import * as TabsPrimitive from '@radix-ui/react-tabs'
import { clsx } from 'clsx'
import { twMerge } from 'tailwind-merge'

export const Tabs = TabsPrimitive.Root

type TabsListProps = React.ComponentPropsWithoutRef<typeof TabsPrimitive.List>

export function TabsList({ className, ...props }: TabsListProps) {
  return (
    <TabsPrimitive.List
      className={twMerge(
        clsx('inline-flex h-10 items-center gap-1 rounded-md bg-neutral-100 p-1', className),
      )}
      {...props}
    />
  )
}

type TabsTriggerProps = React.ComponentPropsWithoutRef<typeof TabsPrimitive.Trigger>

export function TabsTrigger({ className, ...props }: TabsTriggerProps) {
  return (
    <TabsPrimitive.Trigger
      className={twMerge(
        clsx(
          'inline-flex h-8 items-center gap-2 rounded-md px-3 text-sm font-medium text-neutral-600 transition-colors hover:text-neutral-900 data-[state=active]:bg-white data-[state=active]:text-neutral-900 data-[state=active]:shadow-sm',
          className,
        ),
      )}
      {...props}
    />
  )
}

type TabsContentProps = React.ComponentPropsWithoutRef<typeof TabsPrimitive.Content>

export function TabsContent({ className, ...props }: TabsContentProps) {
  return (
    <TabsPrimitive.Content
      className={twMerge(clsx('focus-visible:outline-none', className))}
      {...props}
    />
  )
}

import { Check, Sparkles, X } from 'lucide-react'
import { Badge, Button } from '@/components/ui'
import { EmptyState } from '@/components/EmptyState'
import { Section } from '@/components/Section'
import type { ProfileSuggestion } from '@/types'

function formatSuggestionValue(value: unknown) {
  if (Array.isArray(value)) return value.join('、')
  if (typeof value === 'string') return value
  if (value === null || value === undefined) return '空值'
  if (typeof value === 'object') {
    try {
      return JSON.stringify(value)
    } catch {
      return '无法显示'
    }
  }
  return String(value)
}

export function ProfileSuggestionPanel({
  suggestions,
  busySuggestionId,
  onApply,
  onIgnore,
}: {
  suggestions: ProfileSuggestion[]
  busySuggestionId: string | null
  onApply: (suggestionId: string) => void
  onIgnore: (suggestionId: string) => void
}) {
  return (
    <Section title="待确认建议">
      {suggestions.length === 0 ? (
        <EmptyState icon={Sparkles} label="暂无待确认建议" />
      ) : (
        <ul className="grid gap-3">
          {suggestions.map((suggestion) => {
            const busy = busySuggestionId === suggestion.id
            const value = formatSuggestionValue(
              suggestion.value ?? suggestion.value_json,
            )

            return (
              <li
                key={suggestion.id}
                className="rounded-md border border-neutral-200 bg-white p-3"
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="min-w-0">
                    <Badge tone="brand">{suggestion.field_key}</Badge>
                    <p className="mt-2 break-words text-sm text-neutral-700">
                      {value}
                    </p>
                  </div>
                  <div className="flex shrink-0 gap-1">
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => onIgnore(suggestion.id)}
                      disabled={busy}
                    >
                      <X className="h-4 w-4" aria-hidden="true" />
                      忽略
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      onClick={() => onApply(suggestion.id)}
                      disabled={busy}
                    >
                      <Check className="h-4 w-4" aria-hidden="true" />
                      应用
                    </Button>
                  </div>
                </div>
              </li>
            )
          })}
        </ul>
      )}
    </Section>
  )
}

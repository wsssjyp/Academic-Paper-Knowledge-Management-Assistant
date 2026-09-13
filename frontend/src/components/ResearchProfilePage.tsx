import { Plus, RotateCcw, Save, Trash2 } from 'lucide-react'
import { useEffect, useState } from 'react'
import { ProfileSuggestionPanel } from '@/components/ProfileSuggestionPanel'
import { Button, Input, Textarea } from '@/components/ui'
import { Section } from '@/components/Section'
import { Spinner } from '@/components/Spinner'
import {
  applyProfileSuggestion,
  getResearchProfile,
  ignoreProfileSuggestion,
  listProfileSuggestions,
  resetResearchProfile,
  updateResearchProfile,
} from '@/services/api'
import type {
  ProfileSuggestion,
  ResearchProfile,
  ResearchProfilePatch,
} from '@/types'

const listFields: Array<{
  key: Exclude<keyof ResearchProfilePatch, 'custom_fields'>
  label: string
  placeholder: string
}> = [
  {
    key: 'research_directions',
    label: '研究方向',
    placeholder: '每行一个研究方向',
  },
  {
    key: 'resources',
    label: '可用资源',
    placeholder: '每行一项，例如 GPU、数据集、标注预算',
  },
  {
    key: 'data_constraints',
    label: '数据约束',
    placeholder: '每行一条数据规模、隐私或合规约束',
  },
  {
    key: 'method_preferences',
    label: '方法偏好',
    placeholder: '每行一种偏好的方法或技术路线',
  },
  {
    key: 'fixed_papers',
    label: '固定论文',
    placeholder: '每行一篇必须纳入的论文 ID 或标题',
  },
]

interface CustomFieldDraft {
  id: string
  key: string
  value: string
}

function toTextareaValue(values: string[]) {
  return values.join('\n')
}

function toListValue(value: string) {
  return value
    .split('\n')
    .map((item) => item.trim())
    .filter(Boolean)
}

function toCustomDrafts(values: Record<string, string>): CustomFieldDraft[] {
  return Object.entries(values).map(([key, value], index) => ({
    id: `${key}-${index}`,
    key,
    value,
  }))
}

function customDraftsToRecord(entries: CustomFieldDraft[]) {
  return Object.fromEntries(
    entries
      .map((entry) => [entry.key.trim(), entry.value.trim()] as const)
      .filter(([key]) => key.length > 0),
  )
}

export function ResearchProfilePage() {
  const [profile, setProfile] = useState<ResearchProfile | null>(null)
  const [customFields, setCustomFields] = useState<CustomFieldDraft[]>([])
  const [suggestions, setSuggestions] = useState<ProfileSuggestion[]>([])
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [busySuggestionId, setBusySuggestionId] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  function applyProfile(nextProfile: ResearchProfile) {
    setProfile(nextProfile)
    setCustomFields(toCustomDrafts(nextProfile.custom_fields ?? {}))
  }

  useEffect(() => {
    let cancelled = false
    setLoading(true)

    Promise.all([getResearchProfile(), listProfileSuggestions()])
      .then(([nextProfile, nextSuggestions]) => {
        if (cancelled) return
        applyProfile(nextProfile)
        setSuggestions(nextSuggestions)
      })
      .catch((requestError) => {
        if (!cancelled) {
          setError(
            requestError instanceof Error
              ? requestError.message
              : '加载研究画像失败',
          )
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })

    return () => {
      cancelled = true
    }
  }, [])

  function updateListField(
    key: Exclude<keyof ResearchProfilePatch, 'custom_fields'>,
    value: string,
  ) {
    setProfile((current) =>
      current ? { ...current, [key]: toListValue(value) } : current,
    )
  }

  function updateCustomField(
    id: string,
    field: 'key' | 'value',
    value: string,
  ) {
    setCustomFields((current) =>
      current.map((entry) =>
        entry.id === id ? { ...entry, [field]: value } : entry,
      ),
    )
  }

  async function handleSave() {
    if (!profile) return
    setSaving(true)
    setError(null)
    setMessage(null)

    try {
      const saved = await updateResearchProfile({
        research_directions: profile.research_directions,
        resources: profile.resources,
        data_constraints: profile.data_constraints,
        method_preferences: profile.method_preferences,
        fixed_papers: profile.fixed_papers,
        custom_fields: customDraftsToRecord(customFields),
      })
      applyProfile(saved)
      setMessage('研究画像已保存')
    } catch (requestError) {
      setError(
        requestError instanceof Error ? requestError.message : '保存研究画像失败',
      )
    } finally {
      setSaving(false)
    }
  }

  async function handleReset() {
    setSaving(true)
    setError(null)
    setMessage(null)
    try {
      const reset = await resetResearchProfile()
      applyProfile(reset)
      setMessage('研究画像已重置')
    } catch (requestError) {
      setError(
        requestError instanceof Error ? requestError.message : '重置研究画像失败',
      )
    } finally {
      setSaving(false)
    }
  }

  async function handleApplySuggestion(suggestionId: string) {
    setBusySuggestionId(suggestionId)
    setError(null)
    setMessage(null)
    try {
      await applyProfileSuggestion(suggestionId)
      const nextProfile = await getResearchProfile()
      applyProfile(nextProfile)
      setSuggestions((current) =>
        current.filter((suggestion) => suggestion.id !== suggestionId),
      )
      setMessage('建议已应用到研究画像')
    } catch (requestError) {
      setError(
        requestError instanceof Error ? requestError.message : '应用建议失败',
      )
    } finally {
      setBusySuggestionId(null)
    }
  }

  async function handleIgnoreSuggestion(suggestionId: string) {
    setBusySuggestionId(suggestionId)
    setError(null)
    setMessage(null)
    try {
      await ignoreProfileSuggestion(suggestionId)
      setSuggestions((current) =>
        current.filter((suggestion) => suggestion.id !== suggestionId),
      )
      setMessage('建议已忽略')
    } catch (requestError) {
      setError(
        requestError instanceof Error ? requestError.message : '忽略建议失败',
      )
    } finally {
      setBusySuggestionId(null)
    }
  }

  if (loading) {
    return (
      <div className="flex min-h-[60vh] items-center justify-center">
        <Spinner />
      </div>
    )
  }

  if (!profile) {
    return (
      <div className="mx-auto max-w-4xl px-4 py-6 sm:px-6">
        <p role="alert" className="text-sm text-red-600">
          {error || '无法加载研究画像'}
        </p>
      </div>
    )
  }

  return (
    <div className="mx-auto max-w-7xl px-4 py-6 sm:px-6">
      <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-neutral-900">我的研究</h1>
          <p className="mt-1 text-sm text-neutral-500">
            维护跨会话生效的研究方向、资源、约束和论文偏好。
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button
            type="button"
            variant="outline"
            onClick={() => {
              void handleReset()
            }}
            disabled={saving}
          >
            <RotateCcw className="h-4 w-4" aria-hidden="true" />
            重置
          </Button>
          <Button
            type="button"
            onClick={() => {
              void handleSave()
            }}
            disabled={saving}
          >
            <Save className="h-4 w-4" aria-hidden="true" />
            {saving ? '保存中' : '保存画像'}
          </Button>
        </div>
      </div>

      {error ? (
        <p role="alert" className="mb-4 text-sm text-red-600">
          {error}
        </p>
      ) : null}
      {message ? (
        <p className="mb-4 text-sm text-emerald-700">{message}</p>
      ) : null}

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr),420px]">
        <section className="rounded-lg border border-neutral-200 bg-white shadow-sm">
          <Section title="画像字段">
            <div className="grid gap-6">
              {listFields.map((field) => (
                <label key={field.key} className="grid gap-2">
                  <span className="text-sm font-medium text-neutral-800">
                    {field.label}
                  </span>
                  <Textarea
                    value={toTextareaValue(profile[field.key] ?? [])}
                    onChange={(event) =>
                      updateListField(field.key, event.target.value)
                    }
                    placeholder={field.placeholder}
                    aria-label={field.label}
                  />
                </label>
              ))}

              <div className="grid gap-3">
                <div className="flex items-center justify-between gap-3">
                  <div>
                    <h3 className="text-sm font-medium text-neutral-800">
                      自定义字段
                    </h3>
                    <p className="mt-1 text-xs text-neutral-500">
                      用自定义键值补充项目特有约束。
                    </p>
                  </div>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() =>
                      setCustomFields((current) => [
                        ...current,
                        {
                          id: `custom-${Date.now()}-${current.length}`,
                          key: '',
                          value: '',
                        },
                      ])
                    }
                  >
                    <Plus className="h-4 w-4" aria-hidden="true" />
                    添加字段
                  </Button>
                </div>

                {customFields.length === 0 ? (
                  <p className="text-sm text-neutral-500">暂无自定义字段</p>
                ) : (
                  <div className="grid gap-2">
                    {customFields.map((entry) => (
                      <div
                        key={entry.id}
                        className="grid gap-2 rounded-md border border-neutral-200 p-3 sm:grid-cols-[minmax(140px,0.4fr),minmax(0,1fr),auto]"
                      >
                        <Input
                          value={entry.key}
                          onChange={(event) =>
                            updateCustomField(entry.id, 'key', event.target.value)
                          }
                          placeholder="字段名"
                          aria-label="自定义字段名"
                        />
                        <Input
                          value={entry.value}
                          onChange={(event) =>
                            updateCustomField(entry.id, 'value', event.target.value)
                          }
                          placeholder="字段值"
                          aria-label="自定义字段值"
                        />
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon"
                          onClick={() =>
                            setCustomFields((current) =>
                              current.filter((item) => item.id !== entry.id),
                            )
                          }
                          aria-label={`删除自定义字段 ${entry.key || '未命名'}`}
                          title="删除字段"
                          className="text-red-600 hover:bg-red-50 hover:text-red-700"
                        >
                          <Trash2 className="h-4 w-4" aria-hidden="true" />
                        </Button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          </Section>
        </section>

        <aside className="min-w-0 self-start rounded-lg border border-neutral-200 bg-white shadow-sm">
          <ProfileSuggestionPanel
            suggestions={suggestions}
            busySuggestionId={busySuggestionId}
            onApply={(suggestionId) => {
              void handleApplySuggestion(suggestionId)
            }}
            onIgnore={(suggestionId) => {
              void handleIgnoreSuggestion(suggestionId)
            }}
          />
        </aside>
      </div>
    </div>
  )
}

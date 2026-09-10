import { Sparkles } from 'lucide-react'
import { useState } from 'react'
import { Badge, Button, Input, Textarea } from '@/components/ui'
import { EmptyState } from '@/components/EmptyState'
import { Section } from '@/components/Section'
import { Spinner } from '@/components/Spinner'
import { createRecommendations } from '@/services/api'
import type { RecommendationResponse } from '@/types'

export function RecommendationPanel() {
  const [query, setQuery] = useState('')
  const [topK, setTopK] = useState(5)
  const [result, setResult] = useState<RecommendationResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function submit() {
    if (!query.trim()) {
      setError('请输入研究问题')
      return
    }

    setLoading(true)
    setError(null)
    try {
      const response = await createRecommendations({
        query: query.trim(),
        top_k: Number(topK),
      })
      setResult(response)
    } catch (err) {
      setError(err instanceof Error ? err.message : '生成失败')
      setResult(null)
    } finally {
      setLoading(false)
    }
  }

  return (
    <Section
      title="实验建议"
      action={
        <Button onClick={submit} disabled={loading}>
          <Sparkles className="h-4 w-4" aria-hidden="true" />
          {loading ? '生成中' : '生成建议'}
        </Button>
      }
    >
      <div className="grid gap-5">
        <div className="grid gap-3 lg:grid-cols-[1fr_auto]">
          <Textarea
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="输入你的实验方向或研究问题"
          />
          <div className="flex items-end gap-3">
            <label className="text-xs font-medium text-neutral-600" htmlFor="top-k">
              Top-K
            </label>
            <Input
              id="top-k"
              type="number"
              min={1}
              max={20}
              value={topK}
              onChange={(event) => setTopK(Number(event.target.value))}
              className="w-20"
            />
          </div>
        </div>

        {error ? <p className="text-sm text-red-600">{error}</p> : null}

        {loading ? (
          <div className="flex min-h-[280px] items-center justify-center">
            <Spinner />
          </div>
        ) : result ? (
          <div className="grid gap-6">
            <div>
              <p className="text-xs font-medium text-neutral-500">综述</p>
              <p className="mt-2 text-sm leading-6 text-neutral-800">
                {result.report.summary}
              </p>
            </div>

            <section>
              <h3 className="mb-3 text-sm font-semibold text-neutral-900">实验方案</h3>
              <div className="grid gap-4">
                {result.report.experiments.map((experiment) => (
                  <article
                    key={experiment.title}
                    className="border-l-4 border-indigo-500 pl-4"
                  >
                    <p className="font-medium text-neutral-900">{experiment.title}</p>
                    <p className="mt-1 text-sm text-neutral-700">{experiment.objective}</p>
                    <p className="mt-2 text-sm text-neutral-600">{experiment.rationale}</p>
                    <div className="mt-3 flex flex-wrap gap-2">
                      {experiment.methods.map((method) => (
                        <Badge key={`${experiment.title}-${method}`} tone="brand">
                          {method}
                        </Badge>
                      ))}
                      {experiment.datasets.map((dataset) => (
                        <Badge key={`${experiment.title}-${dataset}`} tone="accent">
                          {dataset}
                        </Badge>
                      ))}
                    </div>
                  </article>
                ))}
              </div>
            </section>

            <section className="grid gap-4 sm:grid-cols-2">
              <div>
                <h3 className="text-sm font-semibold text-neutral-900">风险</h3>
                <ul className="mt-2 grid gap-2 text-sm text-neutral-700">
                  {result.report.risks.map((risk) => (
                    <li key={risk} className="flex gap-2">
                      <span className="mt-1 h-1.5 w-1.5 rounded-full bg-red-500" />
                      {risk}
                    </li>
                  ))}
                </ul>
              </div>
              <div>
                <h3 className="text-sm font-semibold text-neutral-900">下一步</h3>
                <ul className="mt-2 grid gap-2 text-sm text-neutral-700">
                  {result.report.next_steps.map((step) => (
                    <li key={step} className="flex gap-2">
                      <span className="mt-1 h-1.5 w-1.5 rounded-full bg-emerald-500" />
                      {step}
                    </li>
                  ))}
                </ul>
              </div>
            </section>

            <section>
              <h3 className="mb-3 text-sm font-semibold text-neutral-900">来源</h3>
              <ul className="grid gap-3 sm:grid-cols-2">
                {result.sources.map((source) => (
                  <li
                    key={source.paper_id}
                    className="border border-neutral-200 bg-neutral-50 p-3"
                  >
                    <p className="truncate text-sm font-medium text-neutral-900">
                      {source.title || '未命名论文'}
                    </p>
                    <p className="mt-1 text-xs text-neutral-500">
                      {source.paper_id} · 第 {source.rank} 名 · 综合分{' '}
                      {source.score.toFixed(4)}
                    </p>
                  </li>
                ))}
              </ul>
            </section>
          </div>
        ) : (
          <EmptyState icon={Sparkles} label="暂无建议结果" />
        )}
      </div>
    </Section>
  )
}

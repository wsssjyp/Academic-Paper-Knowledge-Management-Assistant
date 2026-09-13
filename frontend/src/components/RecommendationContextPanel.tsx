import { ExternalLink, Network, Paperclip, Sparkles } from 'lucide-react'
import { Badge, Button } from '@/components/ui'
import { EmptyState } from '@/components/EmptyState'
import { Section } from '@/components/Section'
import type {
  RecommendationReport,
  RecommendationSource,
} from '@/types'

function formatContextValue(value: unknown): string | null {
  if (typeof value === 'string') return value.trim() || null
  if (typeof value === 'number' || typeof value === 'boolean') {
    return String(value)
  }
  if (Array.isArray(value)) {
    const values = value
      .map((item) => formatContextValue(item))
      .filter((item): item is string => Boolean(item))
    return values.length > 0 ? values.join('、') : null
  }
  if (value && typeof value === 'object') {
    try {
      return JSON.stringify(value)
    } catch {
      return null
    }
  }
  return null
}

function SourceContext({ source }: { source: RecommendationSource }) {
  const entries = Object.entries({
    ...source.retrieval_context,
    ...source.context,
  })
    .map(([key, value]) => [key, formatContextValue(value)] as const)
    .filter((entry): entry is readonly [string, string] => Boolean(entry[1]))

  if (entries.length === 0) return null

  return (
    <dl className="mt-3 grid gap-2 rounded-md bg-neutral-50 p-3 text-xs">
      {entries.slice(0, 12).map(([key, value]) => (
        <div key={key} className="grid gap-1">
          <dt className="font-medium text-neutral-500">{key}</dt>
          <dd className="break-words leading-5 text-neutral-700">{value}</dd>
        </div>
      ))}
    </dl>
  )
}

function ReportDetails({ report }: { report: RecommendationReport | null }) {
  if (!report) return null

  return (
    <div className="grid gap-5">
      {report.summary ? (
        <div>
          <h3 className="text-xs font-semibold text-neutral-500">综述</h3>
          <p className="mt-2 break-words text-sm leading-6 text-neutral-700">
            {report.summary}
          </p>
        </div>
      ) : null}

      <div>
        <h3 className="text-xs font-semibold text-neutral-500">结构化实验方案</h3>
        <div className="mt-3 grid gap-4">
          {report.experiments.map((experiment) => (
            <article
              key={experiment.title}
              className="border-l-2 border-indigo-500 pl-3"
            >
              <p className="break-words text-sm font-semibold text-neutral-900">
                {experiment.title}
              </p>
              <p className="mt-1 break-words text-xs leading-5 text-neutral-700">
                {experiment.objective}
              </p>
              <p className="mt-2 break-words text-xs leading-5 text-neutral-600">
                {experiment.rationale}
              </p>
              <div className="mt-2 flex flex-wrap gap-1">
                {experiment.methods.map((method) => (
                  <Badge key={`${experiment.title}-method-${method}`} tone="brand">
                    {method}
                  </Badge>
                ))}
                {experiment.datasets.map((dataset) => (
                  <Badge key={`${experiment.title}-dataset-${dataset}`} tone="accent">
                    {dataset}
                  </Badge>
                ))}
              </div>
              {experiment.evaluation ? (
                <p className="mt-2 break-words text-xs leading-5 text-neutral-600">
                  评估：{experiment.evaluation}
                </p>
              ) : null}
              {experiment.related_papers.length > 0 ? (
                <p className="mt-2 break-words text-[11px] leading-5 text-neutral-500">
                  关联论文：{experiment.related_papers.join('、')}
                </p>
              ) : null}
            </article>
          ))}
        </div>
      </div>

      {report.risks.length > 0 ? (
        <div>
          <h3 className="text-xs font-semibold text-neutral-500">风险</h3>
          <ul className="mt-2 grid gap-1 text-xs leading-5 text-neutral-700">
            {report.risks.map((risk) => (
              <li key={risk} className="break-words">
                {risk}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {report.next_steps.length > 0 ? (
        <div>
          <h3 className="text-xs font-semibold text-neutral-500">下一步</h3>
          <ul className="mt-2 grid gap-1 text-xs leading-5 text-neutral-700">
            {report.next_steps.map((step) => (
              <li key={step} className="break-words">
                {step}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  )
}

export function RecommendationContextPanel({
  sources,
  report,
  onOpenPaper,
}: {
  sources: RecommendationSource[]
  report: RecommendationReport | null
  onOpenPaper?: (paperId: string) => void
}) {
  const hasGraphData = sources.some((source) => source.graph_context_available)
  const hasContent = sources.length > 0 || report

  return (
    <Section title="建议上下文">
      {!hasContent ? (
        <EmptyState icon={Sparkles} label="暂无建议上下文" />
      ) : (
        <div className="grid gap-6">
          <div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-xs font-semibold text-neutral-500">来源论文</h3>
              <Badge
                tone={hasGraphData ? 'accent' : 'neutral'}
                className={hasGraphData ? '' : 'bg-neutral-100 text-neutral-600'}
              >
                <Network className="h-3.5 w-3.5" aria-hidden="true" />
                {hasGraphData ? '图谱上下文可用' : '暂无图谱数据'}
              </Badge>
            </div>

            {sources.length === 0 ? (
              <p className="mt-3 text-sm text-neutral-500">暂无来源论文</p>
            ) : (
              <div className="mt-3 grid gap-3">
                {sources.map((source) => (
                  <details
                    key={`${source.paper_id}-${source.rank}`}
                    open
                    className="rounded-md border border-neutral-200 bg-white p-3"
                  >
                    <summary className="cursor-pointer list-none">
                      <span className="flex min-w-0 items-start gap-2">
                        <Paperclip
                          className="mt-0.5 h-4 w-4 shrink-0 text-neutral-500"
                          aria-hidden="true"
                        />
                        <span className="min-w-0 flex-1">
                          <span className="block break-words text-sm font-medium text-neutral-900">
                            {source.title || '未命名论文'}
                          </span>
                          <span className="mt-1 block text-xs text-neutral-500">
                            第 {source.rank} 名 · 综合分 {source.score.toFixed(4)}
                          </span>
                        </span>
                      </span>
                    </summary>

                    {source.abstract ? (
                      <p className="mt-3 break-words text-xs leading-5 text-neutral-600">
                        {source.abstract}
                      </p>
                    ) : null}

                    <div className="mt-3">
                      <Badge
                        tone={source.graph_context_available ? 'accent' : 'neutral'}
                        className={
                          source.graph_context_available
                            ? ''
                            : 'bg-neutral-100 text-neutral-600'
                        }
                      >
                        {source.graph_context_available
                          ? '图谱上下文可用'
                          : '暂无图谱数据'}
                      </Badge>
                    </div>

                    <SourceContext source={source} />

                    {onOpenPaper ? (
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        className="mt-3"
                        onClick={() => onOpenPaper(source.paper_id)}
                      >
                        <ExternalLink className="h-4 w-4" aria-hidden="true" />
                        在论文库打开
                      </Button>
                    ) : null}
                  </details>
                ))}
              </div>
            )}
          </div>

          <ReportDetails report={report} />
        </div>
      )}
    </Section>
  )
}

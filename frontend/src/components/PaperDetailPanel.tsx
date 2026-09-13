import { BookOpen } from 'lucide-react'
import { Badge } from '@/components/ui'
import { EmptyState } from '@/components/EmptyState'
import { Section } from '@/components/Section'
import type { ResultItem, UploadedPaper } from '@/types'

function formatResultSummary(result: ResultItem) {
  return [result.dataset, result.metric_name, result.value]
    .filter((part) => part.trim().length > 0)
    .join(' | ')
}

export function PaperDetailPanel({ paper }: { paper: UploadedPaper | null }) {
  if (!paper) {
    return (
      <Section title="论文详情">
        <EmptyState icon={BookOpen} label="暂未选择论文" />
      </Section>
    )
  }

  const resultSummaries = paper.tags?.result_summaries?.length
    ? paper.tags.result_summaries
    : (paper.tags?.results ?? [])
        .map(formatResultSummary)
        .filter((summary) => summary.length > 0)

  return (
    <Section title="论文详情">
      <div className="grid gap-5">
        <div>
          <p className="break-words text-lg font-semibold text-neutral-900">
            {paper.title}
          </p>
          <p className="mt-2 break-words text-sm text-neutral-600">
            {paper.authors.length > 0 ? paper.authors.join(', ') : '暂无作者'}
          </p>
        </div>

        <div className="grid gap-3 sm:grid-cols-2">
          <div>
            <p className="text-xs font-medium text-neutral-500">年份</p>
            <p className="mt-1 text-sm text-neutral-900">{paper.year ?? '—'}</p>
          </div>
          <div>
            <p className="text-xs font-medium text-neutral-500">arXiv</p>
            <p className="mt-1 text-sm text-neutral-900">{paper.arxiv_id ?? '—'}</p>
          </div>
        </div>

        <div className="grid gap-3">
          {paper.tags?.directions?.length ? (
            <div>
              <p className="text-xs font-medium text-neutral-500">方向</p>
              <div className="mt-2 flex flex-wrap gap-2">
                {paper.tags.directions.map((direction) => (
                  <Badge
                    key={direction}
                    tone="brand"
                    className="max-w-full whitespace-normal break-words"
                  >
                    {direction}
                  </Badge>
                ))}
              </div>
            </div>
          ) : null}

          {paper.tags?.proposed_methods?.length ? (
            <div>
              <p className="text-xs font-medium text-neutral-500">提出方法</p>
              <div className="mt-2 flex flex-wrap gap-2">
                {paper.tags.proposed_methods.map((method) => (
                  <Badge
                    key={method}
                    tone="accent"
                    className="max-w-full whitespace-normal break-words"
                  >
                    {method}
                  </Badge>
                ))}
              </div>
            </div>
          ) : null}

          {paper.tags?.compared_methods?.length ? (
            <div>
              <p className="text-xs font-medium text-neutral-500">对比方法</p>
              <div className="mt-2 flex flex-wrap gap-2">
                {paper.tags.compared_methods.map((method) => (
                  <Badge
                    key={method}
                    className="max-w-full whitespace-normal break-words"
                  >
                    {method}
                  </Badge>
                ))}
              </div>
            </div>
          ) : null}

          {paper.tags?.datasets?.length ? (
            <div>
              <p className="text-xs font-medium text-neutral-500">数据集</p>
              <div className="mt-2 flex flex-wrap gap-2">
                {paper.tags.datasets.map((dataset) => (
                  <Badge
                    key={dataset}
                    className="max-w-full whitespace-normal break-words"
                  >
                    {dataset}
                  </Badge>
                ))}
              </div>
            </div>
          ) : null}

          {paper.tags?.innovations?.length ? (
            <div>
              <p className="text-xs font-medium text-neutral-500">创新点</p>
              <ul className="mt-2 grid gap-2 text-sm leading-6 text-neutral-700">
                {paper.tags.innovations.map((innovation) => (
                  <li key={innovation} className="flex min-w-0 gap-2">
                    <span className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-indigo-500" />
                    <span className="min-w-0 break-words">{innovation}</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          {resultSummaries.length ? (
            <div>
              <p className="text-xs font-medium text-neutral-500">结果</p>
              <ul className="mt-2 grid gap-2 text-sm leading-6 text-neutral-700">
                {resultSummaries.map((summary) => (
                  <li
                    key={summary}
                    className="min-w-0 break-words rounded-md bg-neutral-50 px-3 py-2"
                  >
                    {summary}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>

        {paper.abstract ? (
          <div>
            <p className="text-xs font-medium text-neutral-500">摘要</p>
            <p className="mt-2 break-words text-sm leading-6 text-neutral-700">
              {paper.abstract}
            </p>
          </div>
        ) : null}
      </div>
    </Section>
  )
}

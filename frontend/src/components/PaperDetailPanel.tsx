import { BookOpen } from 'lucide-react'
import { Badge } from '@/components/ui'
import { EmptyState } from '@/components/EmptyState'
import { Section } from '@/components/Section'
import type { UploadedPaper } from '@/types'

export function PaperDetailPanel({ paper }: { paper: UploadedPaper | null }) {
  if (!paper) {
    return (
      <Section title="论文详情">
        <EmptyState icon={BookOpen} label="暂未选择论文" />
      </Section>
    )
  }

  return (
    <Section title="论文详情">
      <div className="grid gap-5">
        <div>
          <p className="text-lg font-semibold text-neutral-900">{paper.title}</p>
          <p className="mt-2 text-sm text-neutral-600">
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
                  <Badge key={direction} tone="brand">
                    {direction}
                  </Badge>
                ))}
              </div>
            </div>
          ) : null}

          {paper.tags?.proposed_methods?.length ? (
            <div>
              <p className="text-xs font-medium text-neutral-500">方法</p>
              <div className="mt-2 flex flex-wrap gap-2">
                {paper.tags.proposed_methods.map((method) => (
                  <Badge key={method} tone="accent">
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
                  <Badge key={dataset}>{dataset}</Badge>
                ))}
              </div>
            </div>
          ) : null}
        </div>

        {paper.abstract ? (
          <div>
            <p className="text-xs font-medium text-neutral-500">摘要</p>
            <p className="mt-2 text-sm leading-6 text-neutral-700">{paper.abstract}</p>
          </div>
        ) : null}
      </div>
    </Section>
  )
}

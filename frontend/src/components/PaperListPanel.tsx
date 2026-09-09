import { FileText, Upload } from 'lucide-react'
import { useRef } from 'react'
import { Badge, Button } from '@/components/ui'
import { Section } from '@/components/Section'
import type { UploadedPaper } from '@/types'

export function PaperListPanel({
  papers,
  selectedPaper,
  onSelectPaper,
  onUpload,
  uploading,
  uploadError,
}: {
  papers: UploadedPaper[]
  selectedPaper: UploadedPaper | null
  onSelectPaper: (paper: UploadedPaper) => void
  onUpload: (file: File) => void
  uploading: boolean
  uploadError: string | null
}) {
  const inputRef = useRef<HTMLInputElement | null>(null)

  return (
    <Section
      title="论文库"
      action={
        <div className="flex items-center gap-2">
          <input
            ref={inputRef}
            type="file"
            accept="application/pdf"
            className="hidden"
            onChange={(event) => {
              const file = event.target.files?.[0]
              if (file) onUpload(file)
            }}
          />
          <Button
            variant="primary"
            size="sm"
            onClick={() => inputRef.current?.click()}
            disabled={uploading}
          >
            <Upload className="h-4 w-4" aria-hidden="true" />
            {uploading ? '上传中' : '上传 PDF'}
          </Button>
        </div>
      }
    >
      {uploadError ? (
        <p className="mb-4 text-sm text-red-600">{uploadError}</p>
      ) : null}

      {papers.length === 0 ? (
        <p className="text-sm text-neutral-500">暂无论文</p>
      ) : (
        <ul className="grid gap-3">
          {papers.map((paper) => {
            const selected = paper.paper_id === selectedPaper?.paper_id
            return (
              <li key={paper.paper_id}>
                <button
                  type="button"
                  onClick={() => onSelectPaper(paper)}
                  className={[
                    'flex w-full items-start gap-3 rounded-md border p-3 text-left transition-colors',
                    selected
                      ? 'border-indigo-300 bg-indigo-50'
                      : 'border-neutral-200 bg-white hover:bg-neutral-50',
                  ].join(' ')}
                >
                  <FileText
                    className="mt-0.5 h-5 w-5 shrink-0 text-neutral-500"
                    aria-hidden="true"
                  />
                  <div className="min-w-0">
                    <p className="truncate text-sm font-medium text-neutral-900">
                      {paper.title}
                    </p>
                    <p className="mt-1 text-xs text-neutral-500">
                      {[paper.year, paper.arxiv_id].filter(Boolean).join(' · ')}
                    </p>
                    {paper.tags?.directions?.length ? (
                      <div className="mt-2 flex flex-wrap gap-1">
                        {paper.tags.directions.slice(0, 3).map((direction) => (
                          <Badge key={direction} tone="brand">
                            {direction}
                          </Badge>
                        ))}
                      </div>
                    ) : null}
                  </div>
                </button>
              </li>
            )
          })}
        </ul>
      )}
    </Section>
  )
}

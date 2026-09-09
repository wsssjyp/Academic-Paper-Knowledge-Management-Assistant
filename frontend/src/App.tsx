import { useEffect, useMemo, useState } from 'react'
import { GraphPanel } from '@/components/GraphPanel'
import { PaperDetailPanel } from '@/components/PaperDetailPanel'
import { PaperListPanel } from '@/components/PaperListPanel'
import { RecommendationPanel } from '@/components/RecommendationPanel'
import { TopBar } from '@/components/TopBar'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui'
import { healthCheck, listPapers, uploadPaper } from '@/services/api'
import type { UploadedPaper } from '@/types'

export default function App() {
  const [papers, setPapers] = useState<UploadedPaper[]>([])
  const [selectedPaper, setSelectedPaper] = useState<UploadedPaper | null>(null)
  const [uploading, setUploading] = useState(false)
  const [uploadError, setUploadError] = useState<string | null>(null)
  const [backendOnline, setBackendOnline] = useState(false)

  useEffect(() => {
    let cancelled = false

    async function checkBackend() {
      try {
        await healthCheck()
        if (!cancelled) setBackendOnline(true)
      } catch {
        if (!cancelled) setBackendOnline(false)
      }
    }

    void checkBackend()
    const timer = window.setInterval(checkBackend, 10_000)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [])

  useEffect(() => {
    let cancelled = false

    listPapers()
      .then((loadedPapers) => {
        if (!cancelled) setPapers(loadedPapers)
      })
      .catch(() => {
        if (!cancelled) setPapers([])
      })
    return () => {
      cancelled = true
    }
  }, [])

  const selectedPaperId = useMemo(() => selectedPaper?.paper_id ?? null, [selectedPaper])

  async function handleUpload(file: File) {
    setUploading(true)
    setUploadError(null)
    try {
      const paper = await uploadPaper(file)
      setPapers((current) => [paper, ...current])
      setSelectedPaper(paper)
    } catch (error) {
      setUploadError(error instanceof Error ? error.message : '上传失败')
    } finally {
      setUploading(false)
    }
  }

  return (
    <div className="min-h-screen bg-neutral-50 text-neutral-900">
      <TopBar backendOnline={backendOnline} />

      <main className="mx-auto grid max-w-7xl gap-6 px-4 py-6 sm:px-6 lg:grid-cols-[360px,minmax(0,1fr)]">
        <aside className="min-w-0 rounded-lg border border-neutral-200 bg-white shadow-sm">
          <PaperListPanel
            papers={papers}
            selectedPaper={selectedPaper}
            onSelectPaper={setSelectedPaper}
            onUpload={handleUpload}
            uploading={uploading}
            uploadError={uploadError}
          />
          <PaperDetailPanel paper={selectedPaper} />
        </aside>

        <section className="min-w-0 rounded-lg border border-neutral-200 bg-white shadow-sm">
          <Tabs defaultValue="graph" className="grid">
            <div className="border-b border-neutral-200 px-6 py-4">
              <TabsList>
                <TabsTrigger value="graph">知识图谱</TabsTrigger>
                <TabsTrigger value="recommendations">实验建议</TabsTrigger>
              </TabsList>
            </div>
            <TabsContent value="graph">
              <GraphPanel paperId={selectedPaperId} />
            </TabsContent>
            <TabsContent value="recommendations">
              <RecommendationPanel />
            </TabsContent>
          </Tabs>
        </section>
      </main>
    </div>
  )
}

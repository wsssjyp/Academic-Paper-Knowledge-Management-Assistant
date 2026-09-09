import '@xyflow/react/dist/style.css'
import { Network } from 'lucide-react'
import { Background, Controls, MiniMap, ReactFlow } from '@xyflow/react'
import type { Edge, Node } from '@xyflow/react'
import { useEffect, useMemo, useState } from 'react'
import { getSubgraph } from '@/services/api'
import type { SubgraphResponse } from '@/types'
import { EmptyState } from '@/components/EmptyState'
import { Section } from '@/components/Section'
import { Spinner } from '@/components/Spinner'

const relationColors: Record<string, string> = {
  BELONGS_TO: '#4f46e5',
  PROPOSES: '#7c3aed',
  COMPARES_WITH: '#f97316',
  EVALUATED_ON: '#059669',
  HAS_INNOVATION: '#0d9488',
  ACHIEVES: '#db2777',
  ON_DATASET: '#dc2626',
  IMPROVES_ON: '#0284c7',
}

function targetLabel(target: Record<string, unknown>) {
  if (typeof target.name === 'string') return target.name
  if (typeof target.summary === 'string') return target.summary
  if (typeof target.metric_name === 'string') {
    const value = typeof target.value === 'string' ? `：${target.value}` : ''
    return `${target.metric_name}${value}`
  }
  return '节点'
}

function targetBackground(target: Record<string, unknown>) {
  if ('metric_name' in target) return '#fdf2f8'
  if ('summary' in target) return '#f0fdfa'
  if (typeof target.name === 'string') return '#eef2ff'
  return '#f8fafc'
}

export function GraphPanel({ paperId }: { paperId: string | null }) {
  const [subgraph, setSubgraph] = useState<SubgraphResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!paperId) {
      setSubgraph(null)
      setError(null)
      return
    }

    let cancelled = false
    setLoading(true)
    setError(null)
    getSubgraph(paperId)
      .then((result) => {
        if (!cancelled) setSubgraph(result)
      })
      .catch(() => {
        if (!cancelled) setError('无法加载图谱数据')
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })

    return () => {
      cancelled = true
    }
  }, [paperId])

  const nodes = useMemo<Node[]>(() => {
    if (!subgraph?.paper) return []

    const paperNode: Node = {
      id: 'paper',
      type: 'input',
      position: { x: 0, y: 0 },
      data: { label: subgraph.paper.title },
      style: {
        background: '#e0e7ff',
        border: '1px solid #6366f1',
        color: '#312e81',
        borderRadius: 8,
        fontWeight: 600,
        width: 220,
      },
    }

    const targetNodes: Node[] = subgraph.edges.map((edge, index) => {
      const angle = (Math.PI * 2 * index) / Math.max(subgraph.edges.length, 1)
      const radius = 300
      return {
        id: `target-${index}`,
        type: 'default',
        position: {
          x: Math.cos(angle) * radius,
          y: Math.sin(angle) * radius,
        },
        data: { label: targetLabel(edge.target) },
        style: {
          background: targetBackground(edge.target),
          border: '1px solid #cbd5e1',
          color: '#0f172a',
          borderRadius: 8,
          width: 190,
        },
      }
    })

    return [paperNode, ...targetNodes]
  }, [subgraph])

  const edges = useMemo<Edge[]>(() => {
    if (!subgraph?.paper) return []
    return subgraph.edges.map((edge, index) => {
      const color = relationColors[edge.type] ?? '#64748b'
      return {
        id: `edge-${index}`,
        source: 'paper',
        target: `target-${index}`,
        label: edge.type,
        type: 'smoothstep',
        style: { stroke: color, strokeWidth: 2 },
      }
    })
  }, [subgraph])

  return (
    <Section title="知识图谱">
      {loading ? (
        <div className="flex h-[420px] items-center justify-center">
          <Spinner />
        </div>
      ) : error ? (
        <p className="text-sm text-red-600">{error}</p>
      ) : !paperId ? (
        <EmptyState icon={Network} label="请选择论文" />
      ) : !subgraph?.paper ? (
        <EmptyState icon={Network} label="暂无图谱数据" />
      ) : (
        <div className="h-[560px] w-full">
          <ReactFlow nodes={nodes} edges={edges} fitView>
            <Background color="#e2e8f0" gap={18} />
            <Controls />
            <MiniMap pannable zoomable />
          </ReactFlow>
        </div>
      )}
    </Section>
  )
}

import '@xyflow/react/dist/style.css'
import { Network } from 'lucide-react'
import { Background, Controls, MiniMap, ReactFlow } from '@xyflow/react'
import type { Edge, Node } from '@xyflow/react'
import { useEffect, useMemo, useState } from 'react'
import { getSubgraph } from '@/services/api'
import type {
  GraphEdge,
  GraphRelationType,
  SubgraphResponse,
} from '@/types'
import { EmptyState } from '@/components/EmptyState'
import { Section } from '@/components/Section'
import { Spinner } from '@/components/Spinner'

const relationColors: Record<GraphRelationType, string> = {
  BELONGS_TO: '#4f46e5',
  PROPOSES: '#7c3aed',
  COMPARES_WITH: '#f97316',
  IMPROVES_ON: '#0284c7',
}

const allowedRelations = new Set<GraphRelationType>([
  'BELONGS_TO',
  'PROPOSES',
  'COMPARES_WITH',
  'IMPROVES_ON',
])

function isVisibleEdge(edge: GraphEdge) {
  return allowedRelations.has(edge.type)
}

function columnPosition(index: number, count: number, x: number) {
  const gap = 104
  return {
    x,
    y: (index - (count - 1) / 2) * gap,
  }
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

  const graph = useMemo<{ nodes: Node[]; edges: Edge[] }>(() => {
    if (!subgraph?.paper) return { nodes: [], edges: [] }

    const paperNode: Node = {
      id: 'paper',
      type: 'input',
      position: { x: 0, y: 0 },
      data: {
        label: (
          <span className="block max-w-[190px] break-words text-center font-semibold">
            {subgraph.paper.title}
          </span>
        ),
      },
      style: {
        background: '#e0e7ff',
        border: '1px solid #6366f1',
        color: '#312e81',
        borderRadius: 8,
        width: 230,
      },
    }

    const visibleEdges = subgraph.edges.filter(isVisibleEdge)
    const directionEdges = visibleEdges
      .filter((edge) => edge.type === 'BELONGS_TO')
      .slice(0, 5)
    const methodEdges = visibleEdges
      .filter((edge) => edge.type !== 'BELONGS_TO')
      .slice(0, 4)
    const layoutEdges = [...directionEdges, ...methodEdges]

    const targetNodes: Node[] = layoutEdges.map((edge, index) => {
      const directionIndex = directionEdges.indexOf(edge)
      const methodIndex = methodEdges.indexOf(edge)
      const isDirection = directionIndex >= 0
      const position = isDirection
        ? columnPosition(directionIndex, directionEdges.length, -360)
        : columnPosition(methodIndex, methodEdges.length, 360)

      return {
        id: `target-${index}`,
        type: 'default',
        position,
        data: {
          label: (
            <span className="block max-w-[190px] break-words text-center">
              <span className="block">{edge.target.name}</span>
              {!isDirection ? (
                <span className="mt-1 block text-[11px] font-normal text-neutral-500">
                  引用 {edge.target.paper_count ?? 0} 篇
                </span>
              ) : null}
            </span>
          ),
        },
        style: {
          background: isDirection ? '#eef2ff' : '#f8fafc',
          border: `1px solid ${relationColors[edge.type]}`,
          color: '#0f172a',
          borderRadius: 8,
          width: 220,
        },
      }
    })

    const edges: Edge[] = layoutEdges.map((edge, index) => {
      return {
        id: `edge-${index}`,
        source: 'paper',
        target: `target-${index}`,
        label: edge.type,
        type: 'straight',
        style: { stroke: relationColors[edge.type], strokeWidth: 2 },
        labelStyle: { fill: '#475569', fontSize: 11, fontWeight: 600 },
        labelBgStyle: { fill: '#ffffff', fillOpacity: 0.9 },
      }
    })

    return {
      nodes: [paperNode, ...targetNodes],
      edges,
    }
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
          <ReactFlow
            nodes={graph.nodes}
            edges={graph.edges}
            fitView
            fitViewOptions={{ padding: 0.2 }}
            nodesDraggable={false}
            nodesConnectable={false}
            minZoom={0.4}
            maxZoom={1.2}
          >
            <Background color="#e2e8f0" gap={18} />
            <Controls />
            <MiniMap pannable zoomable />
          </ReactFlow>
        </div>
      )}
    </Section>
  )
}

import dagre from '@dagrejs/dagre'
import { Background, Controls, Handle, MarkerType, Position, ReactFlow, type Edge, type Node, type NodeProps } from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import clsx from 'clsx'
import { useMemo } from 'react'
import type { Plan, PlanNode } from '../api'
import { KIND_META, SourceIcon, fmtBytes, fmtInt, fmtMs, qError } from './ui'

const W = 250
const H = 92

type Data = { node: PlanNode; analyzed: boolean; selected: boolean }

function OpNode({ data }: NodeProps<Node<Data>>) {
  const n = data.node
  const kind = n.op === 'Fragment' ? n.details.source_kind : 'engine'
  const m = KIND_META[kind]
  const q = data.analyzed ? qError(n.est_rows, n.act_rows) : null
  return (
    <div className={clsx('rounded-lg border bg-panel2 px-3 py-2 text-left shadow-lg transition', m.border, data.selected && 'ring-2 ring-accent')}
      style={{ width: W, height: H }}>
      <Handle type="target" position={Position.Bottom} className="!border-0 !bg-zinc-600" />
      <div className="flex items-center gap-1.5">
        <SourceIcon kind={kind} size={13} />
        <span className={clsx('text-xs font-semibold', m.text)}>{n.op === 'Fragment' ? n.details.source : n.op}</span>
        {n.op === 'HashJoin' && <span className="ml-auto rounded bg-zinc-800 px-1 text-[10px] text-zinc-400">build {n.details.build_side}</span>}
      </div>
      <div className="mt-1 line-clamp-2 font-mono text-[10.5px] leading-snug text-zinc-300" title={n.label}>
        {n.op === 'Fragment' ? (n.details.tables as string[]).join(' ⋈ ') : n.label.replace(/^\w+ /, '')}
      </div>
      <div className="mt-1 flex items-center gap-2 text-[10.5px] tabular-nums text-zinc-500">
        <span title="estimated rows">est {fmtInt(n.est_rows)}</span>
        {data.analyzed && <span title="actual rows" className="text-zinc-300">act {fmtInt(n.act_rows)}</span>}
        {q != null && <span title="q-error: how far the estimate was off" className={clsx('rounded px-1', q < 2 ? 'bg-emerald-950 text-emerald-400' : q < 10 ? 'bg-amber-950 text-amber-400' : 'bg-red-950 text-red-400')}>×{q.toFixed(q < 10 ? 1 : 0)}</span>}
        {data.analyzed && n.op === 'Fragment' && <span className="ml-auto">{fmtBytes(n.details.bytes)}</span>}
        {data.analyzed && n.op !== 'Fragment' && <span className="ml-auto">{fmtMs(n.time_ms)}</span>}
      </div>
      <Handle type="source" position={Position.Top} className="!border-0 !bg-zinc-600" />
    </div>
  )
}

const nodeTypes = { op: OpNode }

export default function PlanGraph({ plan, analyzed, selected, onSelect }: { plan: Plan; analyzed: boolean; selected?: string; onSelect?: (n: PlanNode) => void }) {
  const { nodes, edges } = useMemo(() => {
    const g = new dagre.graphlib.Graph()
    g.setGraph({ rankdir: 'TB', nodesep: 24, ranksep: 46 })
    g.setDefaultEdgeLabel(() => ({}))
    const all: PlanNode[] = []
    const es: Edge[] = []
    const walk = (n: PlanNode) => {
      all.push(n)
      g.setNode(n.id, { width: W, height: H })
      for (const c of n.children) {
        walk(c)
        g.setEdge(n.id, c.id)
        const rows = analyzed ? c.act_rows : c.est_rows ?? 0
        es.push({
          id: `${c.id}-${n.id}`, source: c.id, target: n.id, animated: analyzed,
          label: `${fmtInt(rows)} rows`, labelStyle: { fill: '#a1a1aa', fontSize: 10 }, labelBgStyle: { fill: '#09090b' },
          style: { stroke: '#52525b', strokeWidth: Math.min(1 + Math.log10(Math.max(rows, 1)) * 0.9, 6) },
          markerEnd: { type: MarkerType.ArrowClosed, color: '#52525b' },
        })
      }
    }
    walk(plan.root)
    dagre.layout(g)
    const ns: Node<Data>[] = all.map((n) => {
      const p = g.node(n.id)
      return { id: n.id, type: 'op', position: { x: p.x - W / 2, y: p.y - H / 2 }, data: { node: n, analyzed, selected: selected === n.id } }
    })
    return { nodes: ns, edges: es }
  }, [plan, analyzed, selected])

  return (
    <ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} fitView minZoom={0.2} nodesDraggable={false} nodesConnectable={false}
      onNodeClick={(_, n) => onSelect?.((n.data as Data).node)} proOptions={{ hideAttribution: true }}>
      <Background color="#27272a" gap={20} />
      <Controls showInteractive={false} />
    </ReactFlow>
  )
}

export function QueryGraph({ plan }: { plan: Plan }) {
  const { nodes, edges } = useMemo(() => {
    const qg = plan.query_graph
    const n = qg.nodes.length
    const r = Math.max(140, n * 34)
    const ns: Node[] = qg.nodes.map((t, i) => {
      const a = (2 * Math.PI * i) / n - Math.PI / 2
      const m = KIND_META[t.source_kind]
      return {
        id: t.alias, position: { x: r + r * Math.cos(a) - 80, y: r + r * Math.sin(a) - 28 },
        data: { label: <div><div className="flex items-center justify-center gap-1 font-semibold" style={{ color: m.color }}><SourceIcon kind={t.source_kind} size={12} />{t.alias}</div>
          <div className="text-[10px] text-zinc-400">{t.table} · {fmtInt(t.rows)} rows</div>
          {t.local_predicates.length > 0 && <div className="mt-0.5 truncate text-[9.5px] text-zinc-500" title={t.local_predicates.join(' AND ')}>{t.local_predicates.join(' AND ')}</div>}</div> },
        style: { width: 160, background: '#18181b', border: `1px solid ${m.color}66`, borderRadius: 10, color: '#e4e4e7', fontSize: 12, padding: 6 },
        sourcePosition: Position.Right, targetPosition: Position.Left,
      }
    })
    const es: Edge[] = qg.edges.map((e, i) => ({
      id: `e${i}`, source: e.left, target: e.right, type: 'straight', label: e.on,
      labelStyle: { fill: '#a1a1aa', fontSize: 9.5 }, labelBgStyle: { fill: '#09090b' }, style: { stroke: '#71717a' },
    }))
    return { nodes: ns, edges: es }
  }, [plan])
  return (
    <ReactFlow nodes={nodes} edges={edges} fitView nodesConnectable={false} proOptions={{ hideAttribution: true }}>
      <Background color="#27272a" gap={20} />
    </ReactFlow>
  )
}

import clsx from 'clsx'
import { Download } from 'lucide-react'
import { useState } from 'react'
import { api, type Metrics, type Plan, type PlanNode, type QueryResult } from '../api'
import { Button, Empty, KIND_META, KindBadge, SourceIcon, Stat, fmtBytes, fmtCell, fmtInt, fmtMs } from './ui'

export function ResultGrid({ result }: { result: QueryResult }) {
  const [rows, setRows] = useState(result.rows)
  const [loading, setLoading] = useState(false)
  const more = async () => {
    setLoading(true)
    try {
      const page = await api.rows(result.id, rows.length)
      setRows([...rows, ...page.rows])
    } finally {
      setLoading(false)
    }
  }
  if (result.row_count === 0) return <Empty>The query returned no rows.</Empty>
  return (
    <div className="flex h-full flex-col">
      <div className="min-h-0 flex-1 overflow-auto">
        <table className="w-full text-xs">
          <thead className="sticky top-0 z-10 bg-panel2 text-left">
            <tr>
              <th className="w-10 px-3 py-2 text-right font-normal text-zinc-600">#</th>
              {result.columns.map((c) => (
                <th key={c.name} className="whitespace-nowrap px-3 py-2 font-medium text-zinc-300">
                  {c.name} <span className="font-normal text-zinc-600">{c.type}</span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i} className="border-t border-line/60 hover:bg-zinc-900">
                <td className="px-3 py-1.5 text-right tabular-nums text-zinc-600">{i + 1}</td>
                {r.map((v, j) => (
                  <td key={j} className={clsx('max-w-80 truncate whitespace-nowrap px-3 py-1.5 font-mono', typeof v === 'number' ? 'text-right tabular-nums text-zinc-200' : 'text-zinc-300')}>{fmtCell(v)}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="flex items-center gap-3 border-t border-line px-3 py-2 text-xs text-zinc-500">
        Showing {fmtInt(rows.length)} of {fmtInt(result.row_count)} rows
        {rows.length < result.row_count && <Button variant="ghost" className="text-xs" loading={loading} onClick={more}>Load more</Button>}
        <div className="ml-auto flex gap-1">
          <a href={`/api/query/${result.id}/export?format=csv`}><Button variant="ghost" className="text-xs"><Download size={12} /> CSV</Button></a>
          <a href={`/api/query/${result.id}/export?format=json`}><Button variant="ghost" className="text-xs"><Download size={12} /> JSON</Button></a>
        </div>
      </div>
    </div>
  )
}

export function Fragments({ plan, analyzed }: { plan: Plan; analyzed: boolean }) {
  return (
    <div className="space-y-3 p-4">
      {plan.notes.length > 0 && (
        <div className="rounded-lg border border-engine/30 bg-engine/5 p-3 text-xs text-zinc-300">
          <div className="mb-1 font-medium text-engine">Planner decisions</div>
          <ul className="list-disc space-y-0.5 pl-4">{plan.notes.map((n, i) => <li key={i}>{n}</li>)}</ul>
        </div>
      )}
      {plan.fragments.map((f) => <FragmentCard key={f.id} f={f} analyzed={analyzed} />)}
    </div>
  )
}

export function FragmentCard({ f, analyzed }: { f: PlanNode; analyzed: boolean }) {
  const d = f.details
  const m = KIND_META[d.source_kind]
  return (
    <div className={clsx('rounded-lg border bg-panel2', m.border)}>
      <div className="flex flex-wrap items-center gap-3 border-b border-line px-3 py-2">
        <KindBadge kind={d.source_kind} name={d.source} />
        <span className="text-sm text-zinc-200">{(d.tables as string[]).join(' ⋈ ')}</span>
        <span className="text-xs text-zinc-500">{d.fragment_id}</span>
        <div className="ml-auto flex gap-4 text-xs tabular-nums text-zinc-400">
          <span>est {fmtInt(f.est_rows)} rows</span>
          {analyzed && <><span className="text-zinc-200">{fmtInt(d.rows)} rows</span><span>{fmtBytes(d.bytes)}</span>
            <span>{fmtMs(d.time_ms)}{d.network_ms ? ` (net ${fmtMs(d.network_ms)})` : ''}</span></>}
        </div>
      </div>
      <pre className="max-h-64 overflow-auto px-3 py-2 font-mono text-[11.5px] leading-relaxed text-zinc-300">{d.native}</pre>
    </div>
  )
}

export function Timeline({ plan }: { plan: Plan }) {
  const tl = plan.timeline ?? []
  if (!tl.length) return <Empty>Run the query to see when each fragment was fetched.</Empty>
  const end = Math.max(...tl.map((t) => t.end_ms), 1)
  const workers = [...new Set(tl.map((t) => t.worker))].sort((a, b) => a - b)
  return (
    <div className="p-4">
      <div className="mb-3 text-xs text-zinc-500">Fragments run in parallel on {workers.length} worker{workers.length > 1 ? 's' : ''}, ordered by a priority queue. Bars show when each source was being read.</div>
      <div className="space-y-2">
        {workers.map((w) => (
          <div key={w} className="flex items-center gap-3">
            <div className="w-16 shrink-0 text-xs text-zinc-500">worker {w}</div>
            <div className="relative h-8 flex-1 rounded bg-zinc-900">
              {tl.filter((t) => t.worker === w).map((t) => (
                <div key={t.fragment} title={`${t.fragment} · ${t.source} · ${fmtInt(t.rows)} rows · ${fmtMs(t.end_ms - t.start_ms)}`}
                  className="absolute top-1 flex h-6 items-center gap-1 overflow-hidden rounded px-1.5 text-[10px] font-medium text-zinc-950"
                  style={{ left: `${(t.start_ms / end) * 100}%`, width: `max(${((t.end_ms - t.start_ms) / end) * 100}%, 3px)`, background: KIND_META[t.source_kind].color }}>
                  <SourceIcon kind={t.source_kind} size={10} className="!text-zinc-950" />{t.fragment}
                </div>
              ))}
            </div>
          </div>
        ))}
      </div>
      <div className="ml-19 mt-1 flex justify-between pl-0 text-[10px] text-zinc-600"><span>0</span><span>{fmtMs(end)}</span></div>
    </div>
  )
}

export function MetricsPanel({ m, plan }: { m: Metrics; plan: Plan }) {
  const phases = [
    { label: 'Parse & bind', v: m.bind_ms, c: '#71717a' },
    { label: 'Optimise', v: m.plan_ms, c: '#a78bfa' },
    { label: 'Fetch from sources', v: m.fetch_ms, c: '#60a5fa' },
    { label: 'Join & aggregate', v: m.execute_ms, c: '#34d399' },
  ]
  const total = phases.reduce((a, p) => a + p.v, 0) || 1
  return (
    <div className="space-y-4 p-4">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Total time" value={fmtMs(m.total_ms)} hint={m.network_ms ? `${fmtMs(m.network_ms)} simulated network` : 'no network simulation'} />
        <Stat label="Rows transferred" value={fmtInt(m.rows_transferred)} hint={`${m.fragments.length} fragments`} />
        <Stat label="Data transferred" value={fmtBytes(m.bytes_transferred)} />
        <Stat label="Estimated memory" value={fmtBytes(m.memory_estimate_bytes)} hint="fetched rows + hash tables" />
        <Stat label="Largest intermediate" value={`${fmtInt(m.intermediate_rows_max)} rows`} hint={`${fmtInt(m.intermediate_rows_sum)} rows in total`} />
        <Stat label="Optimiser" value={fmtMs(m.optimizer_ms)} hint={`${plan.optimizer.algorithm} · ${fmtInt(m.plans_considered)} plans considered`} />
        <Stat label="Result" value={`${fmtInt(m.result_rows)} rows`} />
        <Stat label="Workers" value={m.workers} hint={`policy: ${m.policy}`} />
      </div>
      <div>
        <div className="mb-2 text-xs text-zinc-500">Where the time went</div>
        <div className="flex h-3 overflow-hidden rounded-full">
          {phases.map((p) => <div key={p.label} style={{ width: `${(p.v / total) * 100}%`, background: p.c }} title={`${p.label}: ${fmtMs(p.v)}`} />)}
        </div>
        <div className="mt-2 flex flex-wrap gap-4 text-xs text-zinc-400">
          {phases.map((p) => <span key={p.label} className="flex items-center gap-1.5"><span className="h-2 w-2 rounded-full" style={{ background: p.c }} />{p.label} {fmtMs(p.v)}</span>)}
        </div>
      </div>
    </div>
  )
}

import { sql as sqlLang, PostgreSQL } from '@codemirror/lang-sql'
import { useMutation, useQuery } from '@tanstack/react-query'
import CodeMirror from '@uiw/react-codemirror'
import clsx from 'clsx'
import { CircleCheck, CircleX, GitCompare } from 'lucide-react'
import { useMemo, useState } from 'react'
import { Bar, BarChart, CartesianGrid, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { api, type QueryResult, type RunOptions } from '../api'
import PlanGraph from '../components/PlanGraph'
import { Fragments } from '../components/QueryViews'
import { Button, Card, ErrorBox, PageHeader, Tabs, fmtBytes, fmtInt, fmtMs } from '../components/ui'
import { DEFAULT_OPTIONS, OptionsBar, useSchema } from './Workspace'

const COLORS: Record<string, string> = { baseline_full: '#f87171', baseline_pushdown: '#fbbf24', optimized: '#34d399' }
const SHORT: Record<string, string> = { baseline_full: 'Baseline 1', baseline_pushdown: 'Baseline 2', optimized: 'Optimised' }

const METRICS: { key: string; label: string; get: (r: QueryResult) => number; fmt: (n: number) => string }[] = [
  { key: 'bytes', label: 'Data transferred', get: (r) => r.metrics.bytes_transferred, fmt: fmtBytes },
  { key: 'rows', label: 'Rows transferred', get: (r) => r.metrics.rows_transferred, fmt: fmtInt },
  { key: 'time', label: 'Total time', get: (r) => r.metrics.total_ms, fmt: fmtMs },
  { key: 'inter', label: 'Largest intermediate result', get: (r) => r.metrics.intermediate_rows_max, fmt: fmtInt },
  { key: 'mem', label: 'Estimated memory', get: (r) => r.metrics.memory_estimate_bytes, fmt: fmtBytes },
  { key: 'opt', label: 'Optimiser time', get: (r) => r.metrics.optimizer_ms, fmt: fmtMs },
]

export default function Compare() {
  const [sql, setSql] = useState<string>(() => localStorage.getItem('fedq.sql') ?? '')
  const [opts, setOpts] = useState<RunOptions>(DEFAULT_OPTIONS)
  const [planTab, setPlanTab] = useState('optimized')
  const schema = useSchema()
  const saved = useQuery({ queryKey: ['saved'], queryFn: api.saved })
  const cmp = useMutation({ mutationFn: () => api.compare(sql, opts) })
  const ext = useMemo(() => [sqlLang({ dialect: PostgreSQL, schema, upperCaseKeywords: true })], [schema])
  const runs = cmp.data?.runs ?? []
  const allAgree = runs.every((r) => r.agrees_with_first)
  const plan = runs.find((r) => r.strategy === planTab)

  return (
    <div className="mx-auto max-w-7xl p-8">
      <PageHeader title="Compare strategies" subtitle="Run one query three ways and see how much work each strategy does — and check they all give the same answer." />
      <Card className="mb-6">
        <div className="flex flex-wrap items-center gap-3 border-b border-line px-4 py-2.5">
          <select className="max-w-72 rounded-md border border-line bg-bg px-2 py-1 text-xs text-zinc-200" value=""
            onChange={(e) => { const q = saved.data?.find((s) => s.id === Number(e.target.value)); if (q) setSql(q.sql) }}>
            <option value="">Load a saved query…</option>
            {saved.data?.map((q) => <option key={q.id} value={q.id}>{q.name}</option>)}
          </select>
          <OptionsBar opts={opts} setOpts={setOpts} />
          <Button variant="primary" className="ml-auto" loading={cmp.isPending} disabled={!sql.trim()} onClick={() => cmp.mutate()}><GitCompare size={14} /> Compare</Button>
        </div>
        <div className="max-h-64 overflow-auto"><CodeMirror value={sql} onChange={setSql} theme="dark" extensions={ext} basicSetup={{ foldGutter: false }} /></div>
      </Card>
      <ErrorBox error={cmp.error} className="mb-6" />

      {runs.length > 0 && (
        <>
          <div className={clsx('mb-6 flex flex-wrap items-center gap-4 rounded-xl border px-4 py-3 text-sm',
            allAgree && cmp.data?.oracle?.status !== 'mismatch' ? 'border-emerald-900 bg-emerald-950/30 text-emerald-200' : 'border-red-900 bg-red-950/30 text-red-200')}>
            {allAgree ? <CircleCheck size={18} /> : <CircleX size={18} />}
            <span>{allAgree ? `All ${runs.length} strategies returned the same ${fmtInt(runs[0].row_count)} rows.` : 'Strategies disagree! ' + runs.filter((r) => !r.agrees_with_first).map((r) => `${SHORT[r.strategy]}: ${r.agreement_message}`).join('; ')}</span>
            {cmp.data?.oracle && <span className="text-xs opacity-80">DuckDB oracle: {cmp.data.oracle.status} — {cmp.data.oracle.message}</span>}
          </div>

          <div className="mb-6 grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            {METRICS.map((m) => {
              const data = runs.map((r) => ({ name: SHORT[r.strategy], strategy: r.strategy, v: m.get(r) }))
              const base = data[0]?.v || 0
              const best = data[data.length - 1]?.v ?? 0
              return (
                <Card key={m.key} className="p-4">
                  <div className="mb-1 flex items-baseline justify-between">
                    <div className="text-sm text-zinc-300">{m.label}</div>
                    {base > 0 && best > 0 && base / best >= 1.05 && <div className="text-xs text-emerald-400">{(base / best).toFixed(base / best < 10 ? 1 : 0)}× less than Baseline 1</div>}
                  </div>
                  <ResponsiveContainer width="100%" height={150}>
                    <BarChart data={data} layout="vertical" margin={{ left: 8, right: 56 }}>
                      <CartesianGrid horizontal={false} stroke="#27272a" />
                      <XAxis type="number" hide />
                      <YAxis type="category" dataKey="name" width={80} tick={{ fontSize: 11, fill: '#a1a1aa' }} />
                      <Tooltip cursor={{ fill: '#ffffff08' }} contentStyle={{ background: '#18181b', border: '1px solid #27272a', fontSize: 12 }} formatter={(v) => [m.fmt(Number(v)), m.label]} />
                      <Bar dataKey="v" radius={[0, 4, 4, 0]} label={{ position: 'right', fill: '#d4d4d8', fontSize: 11, formatter: (v: unknown) => m.fmt(Number(v)) }}>
                        {data.map((d) => <Cell key={d.strategy} fill={COLORS[d.strategy]} />)}
                      </Bar>
                    </BarChart>
                  </ResponsiveContainer>
                </Card>
              )
            })}
          </div>

          <Card>
            <Tabs value={planTab} onChange={setPlanTab} tabs={runs.map((r) => ({ id: r.strategy, label: <span style={{ color: COLORS[r.strategy] }}>{SHORT[r.strategy]} plan</span> }))} />
            {plan && (
              <div className="grid lg:grid-cols-2">
                <div className="h-[520px] border-r border-line"><PlanGraph plan={plan.plan} analyzed /></div>
                <div className="h-[520px] overflow-auto"><Fragments plan={plan.plan} analyzed /></div>
              </div>
            )}
          </Card>
        </>
      )}
    </div>
  )
}

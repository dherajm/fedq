import { sql as sqlLang, PostgreSQL } from '@codemirror/lang-sql'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { keymap } from '@codemirror/view'
import CodeMirror from '@uiw/react-codemirror'
import clsx from 'clsx'
import { BookMarked, CircleCheck, CircleX, FileSearch, Play, Save, Square, X } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { api, type Plan, type PlanNode, type QueryResult, type RunOptions } from '../api'
import AskPanel from '../components/AskPanel'
import PlanGraph, { QueryGraph } from '../components/PlanGraph'
import { FragmentCard, Fragments, MetricsPanel, ResultGrid, Timeline } from '../components/QueryViews'
import { Button, Empty, ErrorBox, KindBadge, Tabs, fmtBytes, fmtInt, fmtMs } from '../components/ui'

type Tab = 'results' | 'plan' | 'fragments' | 'graph' | 'timeline' | 'metrics'

const DEFAULT_SQL = `-- Revenue from local suppliers per Asian country in 2022:
-- customers & suppliers live in PostgreSQL, orders & order items in MongoDB.
SELECT co.name AS country, SUM(i.gross_amount * (1 - i.discount)) AS revenue
FROM customers c, orders o, order_items i, suppliers s, countries co, regions r
WHERE c.customer_id = o.customer_id
  AND i.order_id = o.order_id
  AND i.supplier_id = s.supplier_id
  AND c.country_id = s.country_id
  AND s.country_id = co.country_id
  AND co.region_id = r.region_id
  AND r.name = 'Asia'
  AND o.order_date >= DATE '2022-01-01'
  AND o.order_date < DATE '2023-01-01'
GROUP BY co.name
ORDER BY revenue DESC;`

export const DEFAULT_OPTIONS: RunOptions = { workers: 4, policy: 'lpt', network: true, timeout_s: 300, join_algorithm: null, semijoin: true }

export function useSchema() {
  const cat = useQuery({ queryKey: ['catalog'], queryFn: api.catalog })
  return useMemo(() => {
    const schema: Record<string, string[]> = {}
    for (const t of cat.data ?? []) schema[t.name] = t.columns.filter((c) => !c.hidden).map((c) => c.name)
    return schema
  }, [cat.data])
}

export function OptionsBar({ opts, setOpts, strategy, setStrategy }: {
  opts: RunOptions; setOpts: (o: RunOptions) => void; strategy?: string; setStrategy?: (s: string) => void
}) {
  const meta = useQuery({ queryKey: ['meta'], queryFn: api.meta })
  const sel = 'rounded-md border border-line bg-bg px-2 py-1 text-xs text-zinc-200'
  return (
    <div className="flex flex-wrap items-center gap-3 text-xs text-zinc-400">
      {setStrategy && (
        <select className={sel} value={strategy} onChange={(e) => setStrategy(e.target.value)}>
          {meta.data?.strategies.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
        </select>
      )}
      <label className="flex items-center gap-1.5">join order
        <select className={sel} value={opts.join_algorithm ?? ''} onChange={(e) => setOpts({ ...opts, join_algorithm: e.target.value || null })}>
          <option value="">strategy default</option>
          {meta.data?.join_algorithms.map((a) => <option key={a}>{a}</option>)}
        </select>
      </label>
      <label className="flex items-center gap-1.5">workers
        <select className={sel} value={opts.workers} onChange={(e) => setOpts({ ...opts, workers: Number(e.target.value) })}>
          {[1, 2, 4, 8].map((w) => <option key={w}>{w}</option>)}
        </select>
      </label>
      <label className="flex items-center gap-1.5">schedule
        <select className={sel} value={opts.policy} onChange={(e) => setOpts({ ...opts, policy: e.target.value })}>
          {meta.data?.policies.map((p) => <option key={p}>{p}</option>)}
        </select>
      </label>
      <label className="flex items-center gap-1.5">
        <input type="checkbox" checked={opts.network} onChange={(e) => setOpts({ ...opts, network: e.target.checked })} /> simulate network
      </label>
    </div>
  )
}

export default function Workspace() {
  const location = useLocation()
  const qc = useQueryClient()
  const [sql, setSql] = useState<string>(() => (location.state as { sql?: string } | null)?.sql ?? localStorage.getItem('fedq.sql.v2') ?? DEFAULT_SQL)
  const [strategy, setStrategy] = useState('optimized')
  const [opts, setOpts] = useState<RunOptions>(DEFAULT_OPTIONS)
  const [oracle, setOracle] = useState(true)
  const [tab, setTab] = useState<Tab>('results')
  const [result, setResult] = useState<QueryResult | null>(null)
  const [plan, setPlan] = useState<Plan | null>(null)
  const [selected, setSelected] = useState<PlanNode | null>(null)
  const [showSaved, setShowSaved] = useState(false)
  const clientId = useRef('')
  const schema = useSchema()

  useEffect(() => localStorage.setItem('fedq.sql.v2', sql), [sql])

  const run = useMutation({
    mutationFn: (text?: string) => {
      clientId.current = crypto.randomUUID()
      return api.query(text ?? sql, strategy, opts, clientId.current, oracle)
    },
    onSuccess: (r) => { setResult(r); setPlan(r.plan); setSelected(null); qc.invalidateQueries({ queryKey: ['overview'] }) },
  })
  const explain = useMutation({
    mutationFn: () => api.explain(sql, strategy, opts),
    onSuccess: (p) => { setPlan(p); setResult(null); setSelected(null); setTab('plan') },
  })
  const runRef = useRef(run)
  runRef.current = run

  const extensions = useMemo(() => [
    sqlLang({ dialect: PostgreSQL, schema, upperCaseKeywords: true }),
    keymap.of([{ key: 'Mod-Enter', run: () => { runRef.current.mutate(); return true } }]),
  ], [schema])

  const error = run.error || explain.error
  const analyzed = !!result && plan === result.plan
  const busy = run.isPending || explain.isPending

  return (
    <div className="flex h-full">
      {showSaved && <SavedPanel onPick={(s) => { setSql(s); setShowSaved(false) }} onClose={() => setShowSaved(false)} current={sql} />}
      <div className="flex min-w-0 flex-1 flex-col">
        <div className="border-b border-line">
          <div className="flex flex-wrap items-center gap-2 px-4 py-2.5">
            <Button variant="ghost" onClick={() => setShowSaved(!showSaved)}><BookMarked size={14} /> Saved</Button>
            <div className="mx-1 h-5 w-px bg-line" />
            <OptionsBar opts={opts} setOpts={setOpts} strategy={strategy} setStrategy={setStrategy} />
            <label className="flex items-center gap-1.5 text-xs text-zinc-400">
              <input type="checkbox" checked={oracle} onChange={(e) => setOracle(e.target.checked)} /> check vs oracle
            </label>
            <div className="ml-auto flex gap-2">
              <Button onClick={() => explain.mutate()} loading={explain.isPending} disabled={busy}><FileSearch size={14} /> Explain</Button>
              {run.isPending
                ? <Button variant="danger" onClick={() => api.cancel(clientId.current)}><Square size={12} /> Cancel</Button>
                : <Button variant="primary" onClick={() => run.mutate(undefined)} disabled={busy}><Play size={14} /> Run <span className="text-[10px] opacity-60">⌘↵</span></Button>}
            </div>
          </div>
        </div>
        <AskPanel onApprove={(q) => { setSql(q); setTab('results'); run.mutate(q) }} onEdit={setSql} />
        <div className="h-[34%] min-h-40 shrink-0 overflow-auto border-b border-line">
          <CodeMirror value={sql} onChange={setSql} theme="dark" height="100%" extensions={extensions}
            basicSetup={{ foldGutter: false, highlightActiveLine: true }} style={{ height: '100%' }} />
        </div>

        <div className="flex min-h-0 flex-1 flex-col">
          {error && <ErrorBox error={error} className="m-3" />}
          {result && <ResultSummary r={result} />}
          {plan ? (
            <>
              <Tabs<Tab> value={tab} onChange={setTab} tabs={[
                { id: 'results', label: result ? `Results (${fmtInt(result.row_count)})` : 'Results' },
                { id: 'plan', label: 'Plan' }, { id: 'fragments', label: `Source queries (${plan.fragments.length})` },
                { id: 'graph', label: 'Query graph' }, { id: 'timeline', label: 'Timeline' }, { id: 'metrics', label: 'Metrics' },
              ]} />
              <div className="min-h-0 flex-1 overflow-auto">
                {tab === 'results' && (result ? <ResultGrid key={result.id} result={result} /> : <Empty>Explain only shows the plan. Click Run to execute it.</Empty>)}
                {tab === 'plan' && (
                  <div className="flex h-full">
                    <div className="min-w-0 flex-1"><PlanGraph plan={plan} analyzed={analyzed} selected={selected?.id} onSelect={setSelected} /></div>
                    <div className="w-96 shrink-0 overflow-auto border-l border-line">
                      <PlanSide plan={plan} node={selected} analyzed={analyzed} />
                    </div>
                  </div>
                )}
                {tab === 'fragments' && <Fragments plan={plan} analyzed={analyzed} />}
                {tab === 'graph' && <div className="h-full"><QueryGraph plan={plan} /></div>}
                {tab === 'timeline' && (analyzed ? <Timeline plan={plan} /> : <Empty>Run the query to see the fetch timeline.</Empty>)}
                {tab === 'metrics' && (result ? <MetricsPanel m={result.metrics} plan={result.plan} /> : <Empty>Run the query to collect metrics.</Empty>)}
              </div>
            </>
          ) : !error && <Empty>Write a query and press Run (⌘↵). Explain shows the plan without running it.</Empty>}
        </div>
      </div>
    </div>
  )
}

function ResultSummary({ r }: { r: QueryResult }) {
  const o = r.oracle
  return (
    <div className="flex flex-wrap items-center gap-x-5 gap-y-1 border-b border-line bg-panel px-4 py-2 text-xs text-zinc-400">
      <span className="font-medium text-zinc-200">{r.plan.strategy_label}</span>
      <span>{fmtMs(r.metrics.total_ms)}</span>
      <span>{fmtInt(r.metrics.rows_transferred)} rows · {fmtBytes(r.metrics.bytes_transferred)} moved from sources</span>
      <span>join order: {r.plan.optimizer.algorithm}</span>
      {o && o.status === 'match' && <span className="flex items-center gap-1 text-emerald-400"><CircleCheck size={13} /> matches DuckDB oracle</span>}
      {o && o.status === 'mismatch' && <span className="flex items-center gap-1 text-red-400"><CircleX size={13} /> differs from oracle: {o.message}</span>}
      {o && o.status === 'unavailable' && <span className="text-zinc-600" title={o.message}>oracle n/a</span>}
    </div>
  )
}

function PlanSide({ plan, node, analyzed }: { plan: Plan; node: PlanNode | null; analyzed: boolean }) {
  if (!node) {
    const o = plan.optimizer
    return (
      <div className="space-y-3 p-4 text-sm">
        <div className="font-medium text-zinc-200">{plan.strategy_label}</div>
        <dl className="space-y-1.5 text-xs">
          {[['Join-order algorithm', o.algorithm], ['Tables', o.tables], ['Plans considered', fmtInt(o.plans_considered)],
            ['Optimiser time', fmtMs(o.time_ms)], ['Estimated cost', o.estimated_cost]].map(([k, v]) => (
            <div key={k as string} className="flex justify-between"><dt className="text-zinc-500">{k}</dt><dd className="tabular-nums text-zinc-300">{v}</dd></div>
          ))}
        </dl>
        <div className="rounded-lg bg-zinc-900 p-2 font-mono text-[11px] text-zinc-300">{o.shape}</div>
        {plan.notes.map((n, i) => <p key={i} className="text-xs text-zinc-400">• {n}</p>)}
        <p className="text-xs text-zinc-500">Click a node to see its details. Numbers on edges are rows flowing upwards; thicker = more rows.</p>
      </div>
    )
  }
  if (node.op === 'Fragment') return <div className="p-3"><FragmentCard f={node} analyzed={analyzed} /></div>
  return (
    <div className="space-y-3 p-4 text-sm">
      <div className="flex items-center gap-2"><KindBadge kind="engine" name={node.op} /></div>
      <div className="font-mono text-xs text-zinc-300">{node.label}</div>
      <dl className="space-y-1.5 text-xs">
        <div className="flex justify-between"><dt className="text-zinc-500">Estimated rows</dt><dd>{fmtInt(node.est_rows)}</dd></div>
        {analyzed && <><div className="flex justify-between"><dt className="text-zinc-500">Actual rows</dt><dd>{fmtInt(node.act_rows)}</dd></div>
          <div className="flex justify-between"><dt className="text-zinc-500">Time (incl. inputs)</dt><dd>{fmtMs(node.time_ms)}</dd></div>
          {node.peak_bytes > 0 && <div className="flex justify-between"><dt className="text-zinc-500">Memory held</dt><dd>{fmtBytes(node.peak_bytes)}</dd></div>}</>}
        {Object.entries(node.details).map(([k, v]) => (
          <div key={k} className="flex justify-between gap-4"><dt className="text-zinc-500">{k.replace(/_/g, ' ')}</dt><dd className="truncate text-right font-mono text-zinc-300">{Array.isArray(v) ? v.map((x) => (Array.isArray(x) ? x.join(' = ') : x)).join(', ') : String(v)}</dd></div>
        ))}
      </dl>
    </div>
  )
}

function SavedPanel({ onPick, onClose, current }: { onPick: (sql: string) => void; onClose: () => void; current: string }) {
  const qc = useQueryClient()
  const saved = useQuery({ queryKey: ['saved'], queryFn: api.saved })
  const [name, setName] = useState('')
  const save = useMutation({ mutationFn: () => api.save(name, current), onSuccess: () => { setName(''); qc.invalidateQueries({ queryKey: ['saved'] }) } })
  const del = useMutation({ mutationFn: (id: number) => api.deleteSaved(id), onSuccess: () => qc.invalidateQueries({ queryKey: ['saved'] }) })
  return (
    <div className="flex w-72 shrink-0 flex-col border-r border-line bg-panel">
      <div className="flex items-center justify-between border-b border-line px-3 py-2.5 text-sm font-medium">
        Saved queries <button onClick={onClose} className="text-zinc-500 hover:text-zinc-200"><X size={16} /></button>
      </div>
      <div className="flex gap-1 border-b border-line p-2">
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Name this query"
          className="min-w-0 flex-1 rounded-md border border-line bg-bg px-2 py-1 text-xs outline-none" />
        <Button className="text-xs" disabled={!name.trim()} loading={save.isPending} onClick={() => save.mutate()}><Save size={12} /></Button>
      </div>
      <div className="flex-1 overflow-auto p-2">
        {saved.data?.map((q) => (
          <div key={q.id} className="group flex items-start gap-1 rounded-md hover:bg-zinc-800">
            <button onClick={() => onPick(q.sql)} className="min-w-0 flex-1 px-2 py-1.5 text-left">
              <div className="truncate text-xs text-zinc-200">{q.name}</div>
              {q.tags && <div className="text-[10px] text-zinc-500">{q.tags}</div>}
            </button>
            <button onClick={() => del.mutate(q.id)} className={clsx('p-1.5 text-zinc-600 opacity-0 hover:text-red-400 group-hover:opacity-100')}><X size={12} /></button>
          </div>
        ))}
      </div>
    </div>
  )
}

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import clsx from 'clsx'
import { CircleCheck, CircleMinus, CircleX, Download, FlaskConical, Square } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { api, type BenchCell, type BenchResult } from '../api'
import DatasetPicker from '../components/DatasetPicker'
import { Button, Card, Empty, ErrorBox, PageHeader, Spinner, Stat, Tabs, fmtAgo, fmtBytes, fmtInt, fmtMs } from '../components/ui'

const VARIANT_COLORS: Record<string, string> = {
  baseline_full: '#f87171',
  baseline_pushdown: '#fbbf24',
  optimized: '#34d399',
  opt_no_semijoin: '#60a5fa',
  opt_no_aggregate: '#a78bfa',
  opt_greedy: '#2dd4bf',
}
const title = (t: string) => t.replace(/^Q\d+\s*(\(TPC-H Q\d+\))?[:.]?\s*/i, '')
const SHORT: Record<string, string> = {
  baseline_full: 'Baseline 1',
  baseline_pushdown: 'Baseline 2',
  optimized: 'Optimised',
  opt_no_semijoin: 'No semi-joins',
  opt_no_aggregate: 'No GROUP BY pushdown',
  opt_greedy: 'Greedy order',
}

type MetricKey = 'time' | 'bytes' | 'rows' | 'memory'
const METRICS: Record<MetricKey, { label: string; get: (c: BenchCell) => number; fmt: (n: number) => string; log: boolean }> = {
  time: { label: 'Median time', get: (c) => c.median_ms, fmt: fmtMs, log: false },
  bytes: { label: 'Data transferred', get: (c) => c.bytes_transferred, fmt: fmtBytes, log: true },
  rows: { label: 'Rows transferred', get: (c) => c.rows_transferred, fmt: fmtInt, log: true },
  memory: { label: 'Estimated engine memory', get: (c) => c.memory_estimate_bytes, fmt: fmtBytes, log: true },
}

export default function Benchmark() {
  const qc = useQueryClient()
  const options = useQuery({ queryKey: ['bench-options'], queryFn: api.benchOptions })
  const results = useQuery({ queryKey: ['bench-results'], queryFn: api.benchResults })
  const [queries, setQueries] = useState<string[] | null>(null)
  const [variants, setVariants] = useState<string[] | null>(null)
  const [profile, setProfile] = useState('lan')
  const [reps, setReps] = useState(3)
  const [warmup, setWarmup] = useState(1)
  const [jobId, setJobId] = useState<string | null>(null)
  const [selected, setSelected] = useState<string | null>(null)

  const allQueries = options.data?.queries.map((q) => q.id) ?? []
  const qSel = queries ?? allQueries
  const vSel = variants ?? options.data?.variants.filter((v) => v.default).map((v) => v.id) ?? []

  const start = useMutation({
    mutationFn: () => api.benchRun({ queries: qSel, variants: vSel, profile, repetitions: reps, warmup }),
    onSuccess: (p) => { setJobId(p.id); setSelected(null) },
  })
  const job = useQuery({
    queryKey: ['bench-job', jobId],
    queryFn: () => api.benchJob(jobId!),
    enabled: !!jobId,
    refetchInterval: (q) => (q.state.data && q.state.data.status !== 'running' ? false : 800),
  })
  const running = job.data?.status === 'running'
  useEffect(() => {
    if (job.data && job.data.status !== 'running') qc.invalidateQueries({ queryKey: ['bench-results'] })
  }, [job.data?.status, qc]) // eslint-disable-line react-hooks/exhaustive-deps

  const savedId = selected ?? (jobId ? null : results.data?.[0]?.id ?? null)
  const saved = useQuery({ queryKey: ['bench-result', savedId], queryFn: () => api.benchResult(savedId!), enabled: !!savedId })
  const shown: BenchResult | undefined = (jobId && !selected ? job.data?.result : undefined) ?? saved.data

  const cells = shown?.cells ?? []
  const estimate = qSel.length * vSel.length * (warmup + reps)

  return (
    <div className="mx-auto max-w-7xl p-8">
      <PageHeader
        title="Benchmark Lab"
        subtitle="Run the whole workload under each strategy, repeat it to smooth out noise, and check every answer against the DuckDB oracle."
      />

      <Card className="mb-6" title="Set up a run" action={
        running
          ? <Button variant="danger" onClick={() => jobId && api.benchCancel(jobId)}><Square size={13} /> Stop</Button>
          : <Button variant="primary" loading={start.isPending} disabled={!qSel.length || !vSel.length} onClick={() => start.mutate()}><FlaskConical size={14} /> Run benchmark</Button>
      }>
        {options.isLoading ? <Spinner /> : (
          <div className="grid gap-5 p-4 lg:grid-cols-[1.4fr_1fr]">
            <div>
              <div className="mb-2 flex items-center justify-between text-xs text-zinc-400">
                <span>Queries ({qSel.length}/{allQueries.length})</span>
                <span className="space-x-2">
                  <button className="hover:text-zinc-200" onClick={() => setQueries(allQueries)}>all</button>
                  <button className="hover:text-zinc-200" onClick={() => setQueries([])}>none</button>
                </span>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {options.data?.queries.map((q) => {
                  const on = qSel.includes(q.id)
                  return (
                    <button key={q.id} title={q.title} onClick={() => setQueries(on ? qSel.filter((x) => x !== q.id) : [...qSel, q.id].sort())}
                      className={clsx('rounded-md border px-2 py-1 text-xs transition', on ? 'border-emerald-700 bg-emerald-950/40 text-emerald-200' : 'border-line text-zinc-500 hover:text-zinc-300')}>
                      {q.id.toUpperCase()} <span className="text-zinc-500">· {title(q.title).slice(0, 38)}</span>
                    </button>
                  )
                })}
              </div>
            </div>
            <div className="space-y-4">
              <DatasetPicker disabled={running} />
              <div>
                <div className="mb-2 text-xs text-zinc-400">Strategies and ablations</div>
                <div className="grid grid-cols-2 gap-1.5">
                  {options.data?.variants.map((v) => {
                    const on = vSel.includes(v.id)
                    return (
                      <label key={v.id} className={clsx('flex cursor-pointer items-center gap-2 rounded-md border px-2 py-1.5 text-xs', on ? 'border-zinc-600 text-zinc-200' : 'border-line text-zinc-500')}>
                        <input type="checkbox" className="accent-emerald-400" checked={on}
                          onChange={() => setVariants(on ? vSel.filter((x) => x !== v.id) : [...vSel, v.id])} />
                        <span className="h-2 w-2 rounded-full" style={{ background: VARIANT_COLORS[v.id] }} />
                        {v.label}
                      </label>
                    )
                  })}
                </div>
              </div>
              <div className="flex flex-wrap items-end gap-3 text-xs text-zinc-400">
                <label className="flex flex-col gap-1">Network
                  <select className="rounded-md border border-line bg-bg px-2 py-1 text-zinc-200" value={profile} onChange={(e) => setProfile(e.target.value)}>
                    {Object.entries(options.data?.profiles ?? {}).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
                  </select>
                </label>
                <label className="flex flex-col gap-1">Measured runs
                  <input type="number" min={1} max={20} value={reps} onChange={(e) => setReps(Math.max(1, Number(e.target.value)))} className="w-20 rounded-md border border-line bg-bg px-2 py-1 text-zinc-200" />
                </label>
                <label className="flex flex-col gap-1">Warm-up runs
                  <input type="number" min={0} max={5} value={warmup} onChange={(e) => setWarmup(Math.max(0, Number(e.target.value)))} className="w-20 rounded-md border border-line bg-bg px-2 py-1 text-zinc-200" />
                </label>
                <span className="pb-1.5 text-zinc-500">{fmtInt(estimate)} query executions</span>
              </div>
            </div>
          </div>
        )}
        {job.data && (running || job.data.status === 'cancelled' || job.data.status === 'error') && (
          <div className="border-t border-line px-4 py-3">
            <div className="mb-1.5 flex justify-between text-xs text-zinc-400">
              <span>{running ? `Running ${job.data.current ?? '…'}` : job.data.status === 'cancelled' ? 'Stopped — partial results below' : job.data.error}</span>
              <span className="tabular-nums">{job.data.done} / {job.data.total}</span>
            </div>
            <div className="h-1.5 overflow-hidden rounded-full bg-zinc-800">
              <div className="h-full bg-accent transition-all" style={{ width: `${(100 * job.data.done) / Math.max(job.data.total, 1)}%` }} />
            </div>
          </div>
        )}
      </Card>
      <ErrorBox error={start.error ?? job.error ?? saved.error} className="mb-6" />

      <div className="mb-3 flex flex-wrap items-center gap-3">
        <h2 className="text-lg font-semibold text-zinc-100">Results</h2>
        <select className="rounded-md border border-line bg-bg px-2 py-1 text-xs text-zinc-200" value={jobId && !selected ? '__live' : savedId ?? ''}
          onChange={(e) => setSelected(e.target.value === '__live' ? null : e.target.value)}>
          {jobId && <option value="__live">This run{running ? ' (in progress)' : ''}</option>}
          {results.data?.map((r) => (
            <option key={r.id} value={r.id}>{new Date(r.started_at * 1000).toLocaleString()} · {r.dataset ?? `SF ${r.scale_factor ?? '?'}`} · {r.profile} · {r.variants.length} variants × {r.queries} queries</option>
          ))}
        </select>
        {shown && (
          <span className="text-xs text-zinc-500">
            {shown.environment.dataset ?? `SF ${shown.environment.scale_factor ?? '?'}`} · {shown.environment.network} · {shown.config.warmup} warm-up + {shown.config.repetitions} measured runs · {fmtAgo(shown.started_at)}
          </span>
        )}
        {shown && shown.status !== 'running' && (
          <a className="ml-auto inline-flex items-center gap-1 text-xs text-zinc-400 hover:text-zinc-200" href={`/api/bench/results/${shown.id}`} download={`${shown.id}.json`}>
            <Download size={13} /> JSON
          </a>
        )}
      </div>

      {!shown ? (
        <Card><Empty>{results.isLoading ? 'Loading…' : 'No benchmark runs yet. Pick queries and strategies above and press Run benchmark.'}</Empty></Card>
      ) : (
        <Results result={shown} cells={cells} />
      )}
    </div>
  )
}

function Results({ result, cells }: { result: BenchResult; cells: BenchCell[] }) {
  const [metric, setMetric] = useState<MetricKey>('time')
  const variants = Object.keys(result.variants)
  const queries = Object.keys(result.queries)
  const m = METRICS[metric]
  const byKey = useMemo(() => new Map(cells.map((c) => [`${c.query}|${c.variant}`, c])), [cells])

  const data = queries
    .filter((q) => variants.some((v) => byKey.has(`${q}|${v}`)))
    .map((q) => {
      const row: Record<string, string | number> = { query: q.toUpperCase() }
      for (const v of variants) {
        const c = byKey.get(`${q}|${v}`)
        if (c && !c.error) row[v] = m.log ? Math.max(m.get(c), 1) : m.get(c)
      }
      return row
    })

  return (
    <>
      <div className="mb-6 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
        {variants.map((v) => {
          const s = result.summary[v]
          if (!s) return null
          const waiting = s.queries + s.errors === 0
          const allOk = s.correct === s.queries && s.errors === 0
          return (
            <div key={v} className="rounded-xl border border-line bg-panel p-4" style={{ borderTopColor: VARIANT_COLORS[v], borderTopWidth: 3 }}>
              <div className="mb-3 flex items-center justify-between">
                <span className="text-sm font-medium text-zinc-200">{result.variants[v]}</span>
                {waiting ? <span className="text-xs text-zinc-500">waiting…</span> : (
                  <span className={clsx('flex items-center gap-1 text-xs', allOk ? 'text-emerald-400' : 'text-red-400')}>
                    {allOk ? <CircleCheck size={13} /> : <CircleX size={13} />} {s.correct}/{s.queries + s.errors} correct
                  </span>
                )}
              </div>
              <div className="grid grid-cols-2 gap-3">
                <Stat className="border-0 bg-panel2 px-3 py-2" label="Total median time" value={fmtMs(s.total_ms)}
                  hint={s.geomean_speedup && v !== 'baseline_full' ? `${s.geomean_speedup.toFixed(1)}× faster (geo-mean)` : undefined} />
                <Stat className="border-0 bg-panel2 px-3 py-2" label="Data transferred" value={fmtBytes(s.bytes_transferred)}
                  hint={s.geomean_bytes_reduction && v !== 'baseline_full' ? `${s.geomean_bytes_reduction.toFixed(0)}× less (geo-mean)` : undefined} />
              </div>
            </div>
          )
        })}
      </div>

      <Card className="mb-6">
        <Tabs value={metric} onChange={setMetric} tabs={(Object.keys(METRICS) as MetricKey[]).map((k) => ({ id: k, label: METRICS[k].label }))} />
        <div className="p-4">
          {m.log && <div className="mb-2 text-xs text-zinc-500">Log scale: each grid line is ten times the one below.</div>}
          <ResponsiveContainer width="100%" height={340}>
            <BarChart data={data} margin={{ left: 8, right: 8, top: 8 }} barCategoryGap="18%">
              <CartesianGrid vertical={false} stroke="#27272a" />
              <XAxis dataKey="query" tick={{ fontSize: 11, fill: '#a1a1aa' }} />
              <YAxis scale={m.log ? 'log' : 'auto'} domain={m.log ? [1, 'auto'] : [0, 'auto']} allowDataOverflow
                tick={{ fontSize: 11, fill: '#71717a' }} tickFormatter={(v) => m.fmt(Number(v))} width={72} />
              <Tooltip cursor={{ fill: '#ffffff08' }} contentStyle={{ background: '#18181b', border: '1px solid #27272a', fontSize: 12 }}
                formatter={(v, name) => [m.fmt(Number(v)), SHORT[String(name)] ?? name]} />
              <Legend itemSorter={null} formatter={(v) => <span className="text-xs text-zinc-300">{SHORT[v] ?? v}</span>} />
              {variants.map((v) => <Bar key={v} dataKey={v} fill={VARIANT_COLORS[v]} radius={[3, 3, 0, 0]} />)}
            </BarChart>
          </ResponsiveContainer>
        </div>
      </Card>

      <Card title="Every query, every variant" className="overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead className="bg-panel2 text-zinc-400">
              <tr>
                <th className="px-3 py-2 text-left font-medium">Query</th>
                {variants.map((v) => (
                  <th key={v} className="px-3 py-2 text-right font-medium">
                    <span className="mr-1.5 inline-block h-2 w-2 rounded-full" style={{ background: VARIANT_COLORS[v] }} />{SHORT[v] ?? v}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {queries.map((q) => {
                const row = variants.map((v) => byKey.get(`${q}|${v}`))
                if (row.every((c) => !c)) return null
                const times = row.filter((c): c is BenchCell => !!c && !c.error).map((c) => c.median_ms)
                const best = Math.min(...times)
                return (
                  <tr key={q} className="border-t border-line align-top">
                    <td className="px-3 py-2">
                      <div className="font-medium text-zinc-200">{q.toUpperCase()}</div>
                      <div className="max-w-64 text-zinc-500">{title(result.queries[q])}</div>
                    </td>
                    {row.map((c, i) => <CellView key={variants[i]} c={c} best={c ? c.median_ms === best : false} />)}
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </Card>
    </>
  )
}

function CellView({ c, best }: { c: BenchCell | undefined; best: boolean }) {
  if (!c) return <td className="px-3 py-2 text-right text-zinc-600">—</td>
  if (c.error) return <td className="px-3 py-2 text-right text-red-400" title={c.error}>error</td>
  const Icon = c.correct === true ? CircleCheck : c.correct === false ? CircleX : CircleMinus
  const tip = [
    `runs: ${c.runs_ms.map((x) => fmtMs(x)).join(', ')}`,
    `fetch ${fmtMs(c.fetch_ms)} · network ${fmtMs(c.network_ms)} · engine ${fmtMs(c.execute_ms)} · optimiser ${fmtMs(c.optimizer_ms)}`,
    c.semijoins ? `${c.semijoins} semi-join(s), ${fmtBytes(c.semijoin_bytes_sent)} of keys sent` : '',
    c.check ? `oracle: ${c.check}` : '',
    ...(c.notes ?? []),
  ].filter(Boolean).join('\n')
  return (
    <td className="px-3 py-2 text-right tabular-nums" title={tip}>
      <div className={clsx('flex items-center justify-end gap-1', best ? 'font-semibold text-emerald-300' : 'text-zinc-200')}>
        {fmtMs(c.median_ms)}
        <Icon size={12} className={c.correct === true ? 'text-emerald-500' : c.correct === false ? 'text-red-400' : 'text-zinc-600'} />
      </div>
      <div className="text-zinc-500">±{fmtMs(c.stdev_ms)} · {fmtBytes(c.bytes_transferred)}</div>
      <div className="text-zinc-600">{fmtInt(c.rows_transferred)} rows</div>
    </td>
  )
}

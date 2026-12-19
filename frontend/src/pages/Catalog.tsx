import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import clsx from 'clsx'
import { Eye, EyeOff, Pencil, Play, Search } from 'lucide-react'
import { useMemo, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { Bar, BarChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { api, type Column, type Table } from '../api'
import { Button, Card, Empty, ErrorBox, KIND_META, KindBadge, SourceIcon, Spinner, Tabs, fmtAgo, fmtBytes, fmtCell, fmtInt } from '../components/ui'

type Tab = 'columns' | 'stats' | 'preview'

export default function Catalog() {
  const params = useParams()
  const nav = useNavigate()
  const { data, isLoading, error } = useQuery({ queryKey: ['catalog'], queryFn: api.catalog })
  const [filter, setFilter] = useState('')
  const selected = data?.find((t) => t.id === Number(params.id)) ?? data?.[0]

  const grouped = useMemo(() => {
    const g = new Map<string, Table[]>()
    for (const t of data ?? []) {
      if (filter && !t.name.includes(filter.toLowerCase()) && !t.columns.some((c) => c.name.includes(filter.toLowerCase()))) continue
      g.set(t.source, [...(g.get(t.source) ?? []), t])
    }
    return g
  }, [data, filter])

  if (isLoading) return <Spinner />
  if (error) return <div className="p-8"><ErrorBox error={error} /></div>

  return (
    <div className="flex h-full">
      <div className="flex w-72 shrink-0 flex-col border-r border-line">
        <div className="border-b border-line p-3">
          <div className="flex items-center gap-2 rounded-lg border border-line bg-bg px-2.5 py-1.5">
            <Search size={14} className="text-zinc-500" />
            <input value={filter} onChange={(e) => setFilter(e.target.value)} placeholder="Find a table or column"
              className="w-full bg-transparent text-sm outline-none placeholder:text-zinc-600" />
          </div>
        </div>
        <div className="flex-1 overflow-auto p-2">
          {[...grouped.entries()].map(([source, tables]) => (
            <div key={source} className="mb-3">
              <div className="flex items-center gap-1.5 px-2 py-1 text-xs font-medium text-zinc-400">
                <SourceIcon kind={tables[0].source_kind} size={12} /> {source}
              </div>
              {tables.map((t) => (
                <button key={t.id} onClick={() => nav(`/catalog/${t.id}`)}
                  className={clsx('flex w-full items-center justify-between rounded-md px-3 py-1.5 text-left text-sm',
                    selected?.id === t.id ? 'bg-zinc-800 text-zinc-50' : 'text-zinc-300 hover:bg-zinc-800/50')}>
                  <span>{t.name}</span>
                  <span className="text-xs tabular-nums text-zinc-500">{fmtInt(t.row_count)}</span>
                </button>
              ))}
            </div>
          ))}
          {grouped.size === 0 && <Empty>No tables match.</Empty>}
        </div>
      </div>
      <div className="min-w-0 flex-1 overflow-auto">{selected ? <TableDetail key={selected.id} t={selected} /> : <Empty>No tables in the catalogue yet.</Empty>}</div>
    </div>
  )
}

function TableDetail({ t }: { t: Table }) {
  const [tab, setTab] = useState<Tab>('columns')
  const nav = useNavigate()
  const qc = useQueryClient()
  const [renaming, setRenaming] = useState<string | null>(null)
  const rename = useMutation({ mutationFn: (n: string) => api.renameTable(t.id, n), onSuccess: () => { setRenaming(null); qc.invalidateQueries() } })
  const cols = t.columns.filter((c) => !c.hidden)

  return (
    <div className="p-6">
      <div className="mb-5 flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="flex items-center gap-3">
            {renaming === null ? (
              <h1 className="text-2xl font-semibold text-zinc-50">{t.name}</h1>
            ) : (
              <input autoFocus value={renaming} onChange={(e) => setRenaming(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && rename.mutate(renaming)}
                className="rounded-lg border border-line bg-bg px-2 py-1 text-xl font-semibold" />
            )}
            <button onClick={() => (renaming === null ? setRenaming(t.name) : rename.mutate(renaming))} className="text-zinc-500 hover:text-zinc-200" title="Rename (global name)"><Pencil size={14} /></button>
            <KindBadge kind={t.source_kind} name={t.source} />
          </div>
          <div className="mt-1 text-sm text-zinc-500">
            native: <span className="font-mono">{t.native_name}</span> · {fmtInt(t.row_count)} rows
            {t.avg_row_bytes ? ` · ~${fmtBytes(t.avg_row_bytes)} per row` : ''} · statistics {fmtAgo(t.analyzed_at)}
          </div>
          <ErrorBox error={rename.error} className="mt-2" />
        </div>
        <Button onClick={() => nav('/query', { state: { sql: `SELECT *\nFROM ${t.name}\nLIMIT 100;` } })}><Play size={14} /> Query this table</Button>
      </div>

      <Card>
        <Tabs<Tab> value={tab} onChange={setTab} tabs={[{ id: 'columns', label: `Columns (${cols.length})` }, { id: 'stats', label: 'Statistics' }, { id: 'preview', label: 'Preview' }]} />
        {tab === 'columns' && <Columns t={t} />}
        {tab === 'stats' && <Stats t={t} />}
        {tab === 'preview' && <Preview t={t} />}
      </Card>
    </div>
  )
}

const TYPES = ['int', 'float', 'text', 'date', 'timestamp', 'bool', 'json']

function Columns({ t }: { t: Table }) {
  const qc = useQueryClient()
  const patch = useMutation({ mutationFn: (a: { id: number; b: Parameters<typeof api.patchColumn>[1] }) => api.patchColumn(a.id, a.b), onSuccess: () => qc.invalidateQueries({ queryKey: ['catalog'] }) })
  const [edit, setEdit] = useState<{ id: number; name: string } | null>(null)
  return (
    <div>
      <ErrorBox error={patch.error} className="m-3" />
      <table className="w-full text-sm">
        <thead className="text-left text-xs text-zinc-500">
          <tr><th className="px-4 py-2 font-normal">Global column</th><th className="px-4 py-2 font-normal">Native path</th><th className="px-4 py-2 font-normal">Type</th>
            {t.source_kind === 'mongodb' && <th className="px-4 py-2 font-normal">Present in</th>}
            <th className="px-4 py-2 font-normal">Indexed</th>
            <th className="px-4 py-2 font-normal" title="Business meaning; shown to the English-to-SQL assistant">Description</th>
            <th className="px-4 py-2 font-normal"></th></tr>
        </thead>
        <tbody>
          {t.columns.map((c) => (
            <tr key={c.id} className={clsx('border-t border-line', c.hidden && 'opacity-40')}>
              <td className="px-4 py-1.5">
                {edit?.id === c.id ? (
                  <input autoFocus value={edit.name} onChange={(e) => setEdit({ ...edit, name: e.target.value })}
                    onBlur={() => { if (edit.name !== c.name) patch.mutate({ id: c.id, b: { name: edit.name } }); setEdit(null) }}
                    onKeyDown={(e) => e.key === 'Enter' && (e.target as HTMLInputElement).blur()}
                    className="rounded border border-line bg-bg px-1.5 py-0.5 font-mono text-sm" />
                ) : (
                  <button onClick={() => setEdit({ id: c.id, name: c.name })} className="font-mono text-zinc-100 hover:underline">{c.name}</button>
                )}
              </td>
              <td className="px-4 py-1.5 font-mono text-xs text-zinc-500">{c.native_path}</td>
              <td className="px-4 py-1.5">
                <select value={c.type} onChange={(e) => patch.mutate({ id: c.id, b: { type: e.target.value } })}
                  className="rounded border border-line bg-bg px-1.5 py-0.5 text-xs text-zinc-300">
                  {TYPES.map((x) => <option key={x}>{x}</option>)}
                </select>
              </td>
              {t.source_kind === 'mongodb' && <td className="px-4 py-1.5 text-xs tabular-nums text-zinc-400">{c.presence != null ? `${(c.presence * 100).toFixed(0)}%` : '—'}</td>}
              <td className="px-4 py-1.5 text-xs text-zinc-400">{t.indexes.some((i) => i.columns[0] === c.name) ? 'yes' : ''}</td>
              <td className="px-4 py-1.5">
                <input key={c.description ?? ''} defaultValue={c.description ?? ''} placeholder="add a description"
                  onBlur={(e) => { if (e.target.value !== (c.description ?? '')) patch.mutate({ id: c.id, b: { description: e.target.value } }) }}
                  onKeyDown={(e) => e.key === 'Enter' && (e.target as HTMLInputElement).blur()}
                  className="w-full min-w-48 rounded border border-transparent bg-transparent px-1.5 py-0.5 text-xs text-zinc-300 placeholder:text-zinc-700 hover:border-line focus:border-line focus:bg-bg focus:outline-none" />
              </td>
              <td className="px-4 py-1.5 text-right">
                <button title={c.hidden ? 'Show column' : 'Hide column from queries'} onClick={() => patch.mutate({ id: c.id, b: { hidden: !c.hidden } })} className="text-zinc-500 hover:text-zinc-200">
                  {c.hidden ? <EyeOff size={14} /> : <Eye size={14} />}
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="border-t border-line px-4 py-2 text-xs text-zinc-500">Click a column name to rename it in the global schema, change its type, hide it, or describe what it means (descriptions help the English-to-SQL assistant). The source itself is never changed.</p>
    </div>
  )
}

function Stats({ t }: { t: Table }) {
  const cols = t.columns.filter((c) => !c.hidden)
  const [sel, setSel] = useState<Column | undefined>(cols.find((c) => c.stats?.histogram))
  if (!t.analyzed_at) return <Empty>No statistics yet. Open the source and click <b>Analyze statistics</b>. The optimiser uses them to estimate row counts.</Empty>
  return (
    <div className="grid gap-0 lg:grid-cols-2">
      <div className="min-w-0 overflow-x-auto">
      <table className="w-full text-sm">
        <thead className="text-left text-xs text-zinc-500">
          <tr><th className="px-4 py-2 font-normal">Column</th><th className="px-4 py-2 text-right font-normal">Distinct</th><th className="px-4 py-2 text-right font-normal">Nulls</th><th className="px-4 py-2 font-normal">Min → Max</th><th className="px-4 py-2 font-normal" title="Most common values and their share of rows">Most common</th></tr>
        </thead>
        <tbody>
          {cols.map((c) => (
            <tr key={c.id} onClick={() => c.stats?.histogram && setSel(c)}
              className={clsx('border-t border-line', c.stats?.histogram && 'cursor-pointer hover:bg-zinc-900', sel?.id === c.id && 'bg-zinc-800/60')}>
              <td className="px-4 py-1.5 font-mono">{c.name}</td>
              <td className="px-4 py-1.5 text-right tabular-nums">{fmtInt(c.stats?.ndv)}</td>
              <td className="px-4 py-1.5 text-right tabular-nums text-zinc-400">{c.stats?.null_frac != null ? `${(c.stats.null_frac * 100).toFixed(1)}%` : '—'}</td>
              <td className="max-w-56 truncate px-4 py-1.5 text-xs text-zinc-400">{c.stats?.min != null ? `${fmtCell(c.stats.min)} → ${fmtCell(c.stats.max)}` : '—'}</td>
              <td className="max-w-72 truncate px-4 py-1.5 text-xs text-zinc-400"
                title={c.stats?.mcv?.map(([v, f]) => `${fmtCell(v)} ${(f * 100).toFixed(1)}%`).join('\n')}>
                {c.stats?.mcv?.length ? c.stats.mcv.slice(0, 3).map(([v, f]) => `${fmtCell(v)} (${(f * 100).toFixed(0)}%)`).join(', ') + (c.stats.mcv.length > 3 ? ` +${c.stats.mcv.length - 3}` : '') : '—'}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      </div>
      <div className="min-w-0 border-l border-line p-4">
        {sel?.stats?.histogram ? <Histogram c={sel} rows={t.row_count ?? 0} kind={t.source_kind} /> : <Empty>Pick a numeric or date column to see its histogram.</Empty>}
      </div>
    </div>
  )
}

function Histogram({ c, rows, kind }: { c: Column; rows: number; kind: string }) {
  const h = c.stats!.histogram!
  const n = h.length - 1
  const isNum = typeof h[0] === 'number'
  const data = Array.from({ length: n }, (_, i) => {
    const lo = h[i] as number | string, hi = h[i + 1] as number | string
    const width = isNum ? Math.max((hi as number) - (lo as number), 1e-9) : Math.max((Date.parse(hi as string) - Date.parse(lo as string)) / 864e5, 1)
    return { bucket: `${fmtCell(lo)}`, density: rows / n / width, lo, hi }
  })
  return (
    <div>
      <div className="mb-1 text-sm text-zinc-200">Equi-depth histogram · <span className="font-mono">{c.name}</span></div>
      <div className="mb-3 text-xs text-zinc-500">{n} buckets, each holding ~{fmtInt(rows / n)} rows. Narrow buckets = dense values. Used to estimate range filters.</div>
      <ResponsiveContainer width="100%" height={220}>
        <BarChart data={data} margin={{ left: 0, right: 8 }}>
          <XAxis dataKey="bucket" tick={{ fontSize: 10, fill: '#71717a' }} interval={Math.ceil(n / 6)} />
          <YAxis tick={{ fontSize: 10, fill: '#71717a' }} width={48} />
          <Tooltip contentStyle={{ background: '#18181b', border: '1px solid #27272a', fontSize: 12 }}
            formatter={(v) => [Number(v).toFixed(2), 'rows per unit']} labelFormatter={(_, p) => p?.[0] ? `${fmtCell(p[0].payload.lo)} – ${fmtCell(p[0].payload.hi)}` : ''} />
          <Bar dataKey="density" fill={KIND_META[kind].color} radius={[3, 3, 0, 0]} />
        </BarChart>
      </ResponsiveContainer>
    </div>
  )
}

function Preview({ t }: { t: Table }) {
  const { data, isLoading, error } = useQuery({ queryKey: ['preview', t.id], queryFn: () => api.preview(t.id) })
  if (isLoading) return <Spinner label="Reading from source…" />
  if (error) return <ErrorBox error={error} className="m-4" />
  return (
    <div className="max-h-[60vh] overflow-auto">
      <table className="w-full text-xs">
        <thead className="sticky top-0 bg-panel2 text-left text-zinc-400">
          <tr>{data!.columns.map((c) => <th key={c} className="whitespace-nowrap px-3 py-2 font-medium">{c}</th>)}</tr>
        </thead>
        <tbody>
          {data!.rows.map((r, i) => (
            <tr key={i} className="border-t border-line">{r.map((v, j) => <td key={j} className="max-w-64 truncate whitespace-nowrap px-3 py-1.5 font-mono text-zinc-300">{fmtCell(v)}</td>)}</tr>
          ))}
        </tbody>
      </table>
      <div className="border-t border-line px-3 py-2 text-xs text-zinc-500">First {data!.rows.length} rows, read directly from <Link className="underline" to={`/sources/${t.source_id}`}>{t.source}</Link>.</div>
    </div>
  )
}

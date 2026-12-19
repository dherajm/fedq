import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import clsx from 'clsx'
import { ArrowDown, Monitor, Play, Plus, Sparkles } from 'lucide-react'
import { Link, useNavigate } from 'react-router-dom'
import { api } from '../api'
import { Button, Card, Empty, ErrorBox, KIND_META, PageHeader, SourceIcon, Spinner, Stat, fmtAgo, fmtBytes, fmtInt, fmtMs } from '../components/ui'

export default function Overview() {
  const qc = useQueryClient()
  const nav = useNavigate()
  const { data, isLoading, error } = useQuery({ queryKey: ['overview'], queryFn: api.overview })
  const demo = useMutation({ mutationFn: api.registerDemo, onSuccess: () => qc.invalidateQueries() })

  if (isLoading) return <Spinner />
  if (error) return <div className="p-8"><ErrorBox error={error} /></div>
  const sources = data!.sources
  const enabled = sources.filter((s) => s.enabled)

  return (
    <div className="mx-auto max-w-6xl p-8">
      <PageHeader
        title="Federated Query Engine"
        subtitle="One SQL query (or a plain-English question) over PostgreSQL, MongoDB, CSV and XML — without moving the data into one place."
        action={
          <div className="flex gap-2">
            <Button onClick={() => nav('/sources?add=1')}><Plus size={14} /> Add source</Button>
            <Button variant="primary" onClick={() => nav('/query')}><Play size={14} /> Open workspace</Button>
          </div>
        }
      />

      <div className="mb-6 grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Sources enabled" value={`${enabled.length} / ${sources.length}`} />
        <Stat label="Global tables" value={fmtInt(data!.tables)} />
        <Stat label="Rows across sources" value={fmtInt(data!.rows)} />
        <Stat label="Last query" value={data!.recent[0] ? fmtMs(data!.recent[0].duration_ms) : '—'}
          hint={data!.recent[0] ? `${fmtBytes(data!.recent[0].bytes_transferred)} moved · ${fmtAgo(data!.recent[0].started_at)}` : 'no queries yet'} />
      </div>

      <Card className="mb-6 p-8">
        {sources.length === 0 ? (
          <div className="flex flex-col items-center gap-3 py-6 text-center">
            <Sparkles className="text-accent" />
            <div className="text-zinc-300">No sources registered yet.</div>
            <div className="max-w-md text-sm text-zinc-500">
              Load the demo: Ironleaf Hardware, a wholesaler whose customers and suppliers live in PostgreSQL, orders in MongoDB, product catalogue in CSV and supplier price lists in XML.
            </div>
            <Button variant="primary" loading={demo.isPending} onClick={() => demo.mutate()}>Register demo sources</Button>
            <ErrorBox error={demo.error} />
          </div>
        ) : (
          <div className="flex flex-col items-center">
            <div className="grid w-full gap-4" style={{ gridTemplateColumns: `repeat(${Math.min(enabled.length || 1, 4)}, minmax(0, 1fr))` }}>
              {enabled.map((s) => (
                <Link key={s.id} to={`/sources/${s.id}`}
                  className={clsx('group flex flex-col items-center rounded-xl border p-4 transition hover:bg-zinc-900', KIND_META[s.kind].border)}>
                  <SourceIcon kind={s.kind} size={28} />
                  <div className="mt-2 font-semibold text-zinc-100">{KIND_META[s.kind].label}</div>
                  <div className="text-sm text-zinc-400">{s.name}</div>
                  <div className="mt-2 text-xs text-zinc-500">{s.table_count} tables · {fmtInt(s.total_rows)} rows</div>
                </Link>
              ))}
            </div>
            <ArrowDown className="my-4 text-zinc-500" />
            <div className="w-full max-w-2xl rounded-xl border border-accent/50 bg-accent/5 px-6 py-5 text-center">
              <div className="text-lg font-semibold text-zinc-50">Federated Query Engine</div>
              <div className="mt-1 text-sm text-zinc-400">Connect · Translate · Optimise · Execute · Combine</div>
            </div>
            <ArrowDown className="my-4 text-zinc-500" />
            <Monitor className="text-zinc-300" />
            <div className="mt-2 font-semibold text-zinc-100">Unified query results</div>
            <div className="text-sm text-zinc-500">One interface to query information from all sources</div>
          </div>
        )}
      </Card>

      <Card title="Recent queries" action={<Link to="/history" className="text-xs text-zinc-400 hover:text-zinc-200">All history →</Link>}>
        {data!.recent.length === 0 ? <Empty>No queries yet — try one in the workspace.</Empty> : (
          <table className="w-full text-sm">
            <tbody>
              {data!.recent.map((q) => (
                <tr key={q.id} className="border-t border-line first:border-0">
                  <td className="max-w-md truncate px-4 py-2 font-mono text-xs text-zinc-300">{q.sql.replace(/--.*\n/g, '').replace(/\s+/g, ' ').trim()}</td>
                  <td className="px-4 py-2 text-xs text-zinc-500">{q.strategy}</td>
                  <td className={clsx('px-4 py-2 text-xs', q.status === 'ok' ? 'text-emerald-400' : 'text-red-400')}>{q.status}</td>
                  <td className="px-4 py-2 text-right text-xs tabular-nums text-zinc-400">{fmtMs(q.duration_ms)}</td>
                  <td className="px-4 py-2 text-right text-xs tabular-nums text-zinc-500">{fmtBytes(q.bytes_transferred)}</td>
                  <td className="px-4 py-2 text-right text-xs text-zinc-500">{fmtAgo(q.started_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </div>
  )
}

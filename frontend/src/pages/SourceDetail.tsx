import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import clsx from 'clsx'
import { ArrowLeft, Check, Minus, RefreshCw, Trash2, Wrench } from 'lucide-react'
import { useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api } from '../api'
import { Button, Card, ErrorBox, KIND_META, KindBadge, PageHeader, Spinner, fmtAgo, fmtInt } from '../components/ui'

const LEVEL = {
  source: { icon: Check, label: 'Done by the database', cls: 'text-emerald-400 bg-emerald-950/50 border-emerald-900' },
  connector: { icon: Wrench, label: 'Done by FedQ’s connector while reading', cls: 'text-amber-300 bg-amber-950/40 border-amber-900' },
  none: { icon: Minus, label: 'Done by the FedQ engine after transfer', cls: 'text-zinc-500 bg-zinc-900 border-line' },
}

export default function SourceDetail() {
  const id = Number(useParams().id)
  const nav = useNavigate()
  const qc = useQueryClient()
  const src = useQuery({ queryKey: ['source', id], queryFn: () => api.source(id) })
  const meta = useQuery({ queryKey: ['meta'], queryFn: api.meta })
  const health = useQuery({ queryKey: ['health', id], queryFn: () => api.sourceHealth(id) })
  const refresh = () => qc.invalidateQueries()
  const discover = useMutation({ mutationFn: () => api.discover(id), onSuccess: refresh })
  const analyze = useMutation({ mutationFn: () => api.analyze(id), onSuccess: refresh })
  const del = useMutation({ mutationFn: () => api.deleteSource(id), onSuccess: () => { refresh(); nav('/sources') } })
  const [lat, setLat] = useState<string | null>(null)
  const [bw, setBw] = useState<string | null>(null)
  const save = useMutation({
    mutationFn: () => api.patchSource(id, { latency_ms: Number(lat ?? s.latency_ms), bandwidth_mbps: Number(bw ?? s.bandwidth_mbps) }),
    onSuccess: () => { setLat(null); setBw(null); refresh() },
  })

  if (src.isLoading) return <Spinner />
  if (src.error) return <div className="p-8"><ErrorBox error={src.error} /></div>
  const s = src.data!

  return (
    <div className="mx-auto max-w-6xl p-8">
      <Link to="/sources" className="mb-4 inline-flex items-center gap-1 text-sm text-zinc-500 hover:text-zinc-300"><ArrowLeft size={14} /> Sources</Link>
      <PageHeader
        title={s.name}
        subtitle={<span className="flex items-center gap-2"><KindBadge kind={s.kind} />
          {health.data?.ok ? <span className="text-emerald-400">● {health.data.version} · {health.data.latency_ms} ms</span>
            : health.data ? <span className="text-red-400">● unreachable</span> : null}</span>}
        action={
          <div className="flex gap-2">
            <Button loading={discover.isPending} onClick={() => discover.mutate()}><RefreshCw size={14} /> Rediscover schema</Button>
            <Button loading={analyze.isPending} onClick={() => analyze.mutate()}>Analyze statistics</Button>
            <Button variant="danger" loading={del.isPending} onClick={() => confirm(`Remove source ${s.name} from FedQ? The database itself is not touched.`) && del.mutate()}><Trash2 size={14} /></Button>
          </div>
        }
      />
      <ErrorBox error={discover.error || analyze.error || health.data?.message} className="mb-4" />

      <div className="grid gap-6 lg:grid-cols-5">
        <Card title="What this source can do" className="lg:col-span-3">
          <div className="divide-y divide-line">
            {meta.data && Object.entries(meta.data.capability_labels).map(([cap, label]) => {
              const lvl = LEVEL[(s.capabilities[cap] ?? 'none') as keyof typeof LEVEL]
              const Icon = lvl.icon
              return (
                <div key={cap} className="flex items-center gap-3 px-4 py-2.5">
                  <span className={clsx('grid h-6 w-6 shrink-0 place-items-center rounded-md border', lvl.cls)}><Icon size={13} /></span>
                  <div className="flex-1 text-sm text-zinc-200">{label}</div>
                  <div className="text-xs text-zinc-500">{lvl.label}</div>
                </div>
              )
            })}
          </div>
        </Card>

        <div className="space-y-6 lg:col-span-2">
          <Card title="Connection">
            <dl className="space-y-2 p-4 text-sm">
              {Object.entries(s.config).map(([k, v]) => (
                <div key={k} className="flex justify-between gap-4"><dt className="text-zinc-500">{k}</dt><dd className="truncate font-mono text-xs text-zinc-300">{v}</dd></div>
              ))}
            </dl>
          </Card>
          <Card title="Simulated network for this source">
            <div className="grid grid-cols-2 gap-3 p-4">
              <label className="text-xs text-zinc-400">Latency (ms per request)
                <input type="number" min={0} value={lat ?? s.latency_ms} onChange={(e) => setLat(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-line bg-bg px-2 py-1.5 text-sm text-zinc-100" /></label>
              <label className="text-xs text-zinc-400">Bandwidth (MB/s, 0 = unlimited)
                <input type="number" min={0} value={bw ?? s.bandwidth_mbps} onChange={(e) => setBw(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-line bg-bg px-2 py-1.5 text-sm text-zinc-100" /></label>
              <Button className="col-span-2" disabled={lat === null && bw === null} loading={save.isPending} onClick={() => save.mutate()}>Save</Button>
            </div>
          </Card>
        </div>
      </div>

      <Card title={`Tables (${s.tables?.length ?? 0})`} className="mt-6">
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-zinc-500">
            <tr><th className="px-4 py-2 font-normal">Global name</th><th className="px-4 py-2 font-normal">Native name</th>
              <th className="px-4 py-2 text-right font-normal">Rows</th><th className="px-4 py-2 text-right font-normal">Columns</th>
              <th className="px-4 py-2 font-normal">Indexes</th><th className="px-4 py-2 font-normal">Statistics</th></tr>
          </thead>
          <tbody>
            {s.tables?.map((t) => (
              <tr key={t.id} className="border-t border-line hover:bg-zinc-900/60">
                <td className="px-4 py-2"><Link to={`/catalog/${t.id}`} className={clsx('font-medium hover:underline', KIND_META[s.kind].text)}>{t.name}</Link></td>
                <td className="px-4 py-2 font-mono text-xs text-zinc-400">{t.native_name}</td>
                <td className="px-4 py-2 text-right tabular-nums">{fmtInt(t.row_count)}</td>
                <td className="px-4 py-2 text-right tabular-nums">{t.columns.filter((c) => !c.hidden).length}</td>
                <td className="px-4 py-2 text-xs text-zinc-400">{t.indexes.map((i) => i.columns.join('+') + (i.unique ? ' (unique)' : '')).join(', ') || '—'}</td>
                <td className="px-4 py-2 text-xs text-zinc-500">{fmtAgo(t.analyzed_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </div>
  )
}

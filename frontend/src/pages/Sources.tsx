import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import clsx from 'clsx'
import { Check, Plus, RefreshCw, X } from 'lucide-react'
import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api, type Source } from '../api'
import { Button, Card, ErrorBox, KIND_META, PageHeader, SourceIcon, Spinner, fmtInt } from '../components/ui'

export default function Sources() {
  const qc = useQueryClient()
  const [params, setParams] = useSearchParams()
  const sources = useQuery({ queryKey: ['sources'], queryFn: api.sources })
  const meta = useQuery({ queryKey: ['meta'], queryFn: api.meta })
  const profile = useMutation({ mutationFn: api.networkProfile, onSuccess: () => qc.invalidateQueries({ queryKey: ['sources'] }) })
  const demo = useMutation({ mutationFn: api.registerDemo, onSuccess: () => qc.invalidateQueries() })
  const adding = params.get('add') === '1'

  return (
    <div className="mx-auto max-w-6xl p-8">
      <PageHeader
        title="Sources"
        subtitle="Independent databases and files FedQ can query. Each source keeps its own data; FedQ only reads it."
        action={<Button variant="primary" onClick={() => setParams({ add: '1' })}><Plus size={14} /> Add source</Button>}
      />

      <Card className="mb-6 flex flex-wrap items-center gap-3 px-4 py-3">
        <div className="text-sm text-zinc-300">Simulated network</div>
        <div className="text-xs text-zinc-500">Everything runs on one machine, so FedQ can add latency and bandwidth limits per source to make data transfer costs visible.</div>
        <div className="ml-auto flex gap-1">
          {meta.data && Object.entries(meta.data.network_profiles).map(([id, label]) => (
            <Button key={id} variant="ghost" className="text-xs" title={label} loading={profile.isPending && profile.variables === id}
              onClick={() => profile.mutate(id)}>{id}</Button>
          ))}
        </div>
      </Card>

      {sources.isLoading && <Spinner />}
      <ErrorBox error={sources.error || demo.error} />
      {sources.data && sources.data.length === 0 && (
        <Card className="p-8 text-center text-sm text-zinc-400">
          No sources yet. <Button className="ml-2" loading={demo.isPending} onClick={() => demo.mutate()}>Register demo sources</Button>
        </Card>
      )}
      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        {sources.data?.map((s) => <SourceCard key={s.id} s={s} />)}
      </div>
      {adding && <AddSource onClose={() => setParams({})} />}
    </div>
  )
}

function SourceCard({ s }: { s: Source }) {
  const qc = useQueryClient()
  const toggle = useMutation({ mutationFn: () => api.patchSource(s.id, { enabled: !s.enabled }), onSuccess: () => qc.invalidateQueries() })
  const analyze = useMutation({ mutationFn: () => api.analyze(s.id), onSuccess: () => qc.invalidateQueries() })
  const pushes = Object.values(s.capabilities).filter((v) => v === 'source').length
  return (
    <Card className={clsx('flex flex-col p-4 transition', !s.enabled && 'opacity-60')}>
      <div className="flex items-start gap-3">
        <div className={clsx('grid h-10 w-10 place-items-center rounded-lg border', KIND_META[s.kind].bg, KIND_META[s.kind].border)}>
          <SourceIcon kind={s.kind} size={20} />
        </div>
        <div className="min-w-0 flex-1">
          <Link to={`/sources/${s.id}`} className="font-semibold text-zinc-100 hover:underline">{s.name}</Link>
          <div className="text-xs text-zinc-500">{KIND_META[s.kind].label}</div>
        </div>
        <button onClick={() => toggle.mutate()} title={s.enabled ? 'Disable' : 'Enable'}
          className={clsx('relative h-5 w-9 rounded-full transition', s.enabled ? 'bg-accent' : 'bg-zinc-700')}>
          <span className={clsx('absolute top-0.5 h-4 w-4 rounded-full bg-white transition', s.enabled ? 'left-4.5' : 'left-0.5')} />
        </button>
      </div>
      <div className="mt-4 grid grid-cols-3 gap-2 text-center">
        <div><div className="text-lg font-semibold tabular-nums">{s.table_count}</div><div className="text-[11px] text-zinc-500">tables</div></div>
        <div><div className="text-lg font-semibold tabular-nums">{fmtInt(s.total_rows)}</div><div className="text-[11px] text-zinc-500">rows</div></div>
        <div><div className="text-lg font-semibold tabular-nums">{pushes}</div><div className="text-[11px] text-zinc-500">pushdowns</div></div>
      </div>
      <div className="mt-3 flex flex-wrap gap-2 text-[11px] text-zinc-500">
        <span className="rounded bg-zinc-800 px-1.5 py-0.5">{s.latency_ms ? `${s.latency_ms} ms` : 'no added latency'}</span>
        <span className="rounded bg-zinc-800 px-1.5 py-0.5">{s.bandwidth_mbps ? `${s.bandwidth_mbps} MB/s` : 'unlimited bandwidth'}</span>
        <span className={clsx('rounded px-1.5 py-0.5', s.analyzed ? 'bg-emerald-950 text-emerald-400' : 'bg-amber-950 text-amber-400')}>
          {s.analyzed ? 'statistics ready' : 'no statistics'}
        </span>
      </div>
      <div className="mt-4 flex gap-2">
        <Button className="flex-1 text-xs" loading={analyze.isPending} onClick={() => analyze.mutate()}><RefreshCw size={12} /> Analyze</Button>
        <Link to={`/sources/${s.id}`} className="flex-1"><Button className="w-full text-xs">Details</Button></Link>
      </div>
      <ErrorBox error={analyze.error || toggle.error} className="mt-2" />
    </Card>
  )
}

function AddSource({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient()
  const meta = useQuery({ queryKey: ['meta'], queryFn: api.meta })
  const [kind, setKind] = useState<'postgres' | 'mongodb' | 'csv' | 'xml'>('postgres')
  const [name, setName] = useState('')
  const [config, setConfig] = useState<Record<string, string>>({})
  const test = useMutation({ mutationFn: () => api.testSource(kind, clean(config)) })
  const add = useMutation({
    mutationFn: () => api.addSource({ name, kind, config: clean(config) }),
    onSuccess: () => { qc.invalidateQueries(); onClose() },
  })
  const fields = meta.data?.config_fields[kind] ?? []

  return (
    <div className="fixed inset-0 z-50 grid place-items-center bg-black/70 p-4" onClick={onClose}>
      <div className="w-full max-w-lg rounded-xl border border-line bg-panel shadow-2xl" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-between border-b border-line px-5 py-4">
          <h2 className="font-semibold">Add a source</h2>
          <button onClick={onClose} className="text-zinc-500 hover:text-zinc-200"><X size={18} /></button>
        </div>
        <div className="space-y-4 p-5">
          <div className="grid grid-cols-3 gap-2">
            {(['postgres', 'mongodb', 'csv', 'xml'] as const).map((k) => (
              <button key={k} onClick={() => { setKind(k); setConfig({}); test.reset() }}
                className={clsx('flex flex-col items-center gap-1 rounded-lg border p-3 text-sm transition',
                  kind === k ? `${KIND_META[k].border} ${KIND_META[k].bg}` : 'border-line hover:bg-zinc-800')}>
                <SourceIcon kind={k} size={20} />{KIND_META[k].label}
              </button>
            ))}
          </div>
          <Field label="Source name" value={name} onChange={setName} placeholder="e.g. crm_pg" />
          {fields.map((f) => (
            <Field key={f.key} label={f.label} placeholder={f.placeholder} value={config[f.key] ?? ''}
              onChange={(v) => setConfig({ ...config, [f.key]: v })} />
          ))}
          {test.data && (test.data.ok ? (
            <div className="rounded-lg border border-emerald-900 bg-emerald-950/30 p-3 text-sm text-emerald-200">
              <div className="flex items-center gap-2"><Check size={14} /> Connected to {test.data.version} in {test.data.latency_ms} ms</div>
              <div className="mt-1 text-xs text-emerald-300/70">Found: {test.data.tables?.map((t) => `${t.name} (${fmtInt(t.rows)})`).join(', ') || 'no tables'}</div>
            </div>
          ) : <ErrorBox error={test.data.message} />)}
          <ErrorBox error={add.error} />
        </div>
        <div className="flex justify-end gap-2 border-t border-line px-5 py-4">
          <Button onClick={() => test.mutate()} loading={test.isPending}>Test connection</Button>
          <Button variant="primary" disabled={!name.trim()} loading={add.isPending} onClick={() => add.mutate()}>Add & discover tables</Button>
        </div>
      </div>
    </div>
  )
}

function clean(c: Record<string, string>) {
  return Object.fromEntries(Object.entries(c).filter(([, v]) => v.trim() !== '').map(([k, v]) => [k, v.trim()]))
}

function Field({ label, value, onChange, placeholder }: { label: string; value: string; onChange: (v: string) => void; placeholder?: string }) {
  return (
    <label className="block">
      <span className="mb-1 block text-xs text-zinc-400">{label}</span>
      <input value={value} placeholder={placeholder} onChange={(e) => onChange(e.target.value)}
        className="w-full rounded-lg border border-line bg-bg px-3 py-2 text-sm text-zinc-100 outline-none placeholder:text-zinc-600 focus:border-zinc-500" />
    </label>
  )
}

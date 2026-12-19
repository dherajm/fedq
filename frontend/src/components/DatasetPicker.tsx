import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Database, LoaderCircle } from 'lucide-react'
import { useEffect } from 'react'
import { api, type Dataset } from '../api'
import { ErrorBox, fmtInt } from './ui'

export function datasetLabel(d: Pick<Dataset, 'sf' | 'skew'>) {
  return `SF ${d.sf}${d.skew ? ` · skewed (a = ${d.skew})` : ''}`
}

/** Shows the loaded Ironleaf datasets and switches the active one (rediscover + ANALYZE on the server). */
export default function DatasetPicker({ disabled }: { disabled?: boolean }) {
  const qc = useQueryClient()
  const state = useQuery({
    queryKey: ['datasets'],
    queryFn: api.datasets,
    refetchInterval: (q) => (q.state.data?.switch.status === 'running' ? 700 : false),
  })
  const activate = useMutation({ mutationFn: api.activateDataset, onSuccess: () => qc.invalidateQueries({ queryKey: ['datasets'] }) })
  const sw = state.data?.switch
  const running = sw?.status === 'running'
  useEffect(() => {
    if (sw?.status === 'done') qc.invalidateQueries() // catalogue, statistics and results all changed
  }, [sw?.status, qc]) // eslint-disable-line react-hooks/exhaustive-deps

  const sets = state.data?.available ?? []
  return (
    <div>
      <div className="mb-2 flex items-center gap-1.5 text-xs text-zinc-400"><Database size={12} /> Dataset</div>
      <div className="flex flex-wrap gap-1.5">
        {sets.map((d) => {
          const on = d.id === state.data?.active
          return (
            <button key={d.id} disabled={disabled || running || on} onClick={() => activate.mutate(d.id)}
              title={`${fmtInt(d.total_rows)} rows · order_items ${fmtInt(d.rows.order_items)}`}
              className={on ? 'rounded-md border border-emerald-700 bg-emerald-950/40 px-2 py-1 text-xs text-emerald-200'
                : 'rounded-md border border-line px-2 py-1 text-xs text-zinc-400 hover:text-zinc-200 disabled:opacity-50'}>
              {datasetLabel(d)} <span className="text-zinc-500">· {fmtInt(d.total_rows)} rows</span>
            </button>
          )
        })}
        {!sets.length && !state.isLoading && <span className="text-xs text-zinc-500">No datasets loaded — run bench/load_data.py --sf 0.01</span>}
      </div>
      {running && (
        <div className="mt-2 flex items-center gap-2 text-xs text-zinc-400">
          <LoaderCircle size={12} className="animate-spin" /> Switching to {sw?.dataset}: {sw?.log?.at(-1) ?? 'discovering tables…'}
        </div>
      )}
      {sw?.status === 'error' && <ErrorBox className="mt-2" error={new Error(sw.error)} />}
      <ErrorBox className="mt-2" error={activate.error} />
    </div>
  )
}

export function ActiveDataset() {
  const state = useQuery({ queryKey: ['datasets'], queryFn: api.datasets })
  const d = state.data?.available.find((x) => x.id === state.data?.active)
  return d ? <span>{datasetLabel(d)} · {fmtInt(d.total_rows)} rows</span> : null
}

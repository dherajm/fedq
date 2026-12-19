import { useQuery } from '@tanstack/react-query'
import clsx from 'clsx'
import { SquareTerminal } from 'lucide-react'
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api'
import PlanGraph from '../components/PlanGraph'
import { MetricsPanel } from '../components/QueryViews'
import { Button, Empty, ErrorBox, PageHeader, Spinner, fmtAgo, fmtBytes, fmtInt, fmtMs } from '../components/ui'

export default function HistoryPage() {
  const list = useQuery({ queryKey: ['history'], queryFn: api.history })
  const [sel, setSel] = useState<string | null>(null)
  const item = useQuery({ queryKey: ['history', sel], queryFn: () => api.historyItem(sel!), enabled: !!sel })
  const nav = useNavigate()

  return (
    <div className="flex h-full">
      <div className="flex w-[44%] min-w-96 flex-col border-r border-line">
        <div className="p-6 pb-3"><PageHeader title="Query history" subtitle="Every query FedQ ran, with its plan and measurements." /></div>
        {list.isLoading && <Spinner />}
        <ErrorBox error={list.error} className="mx-6" />
        <div className="flex-1 overflow-auto">
          {list.data?.length === 0 && <Empty>No queries yet.</Empty>}
          {list.data?.map((q) => (
            <button key={q.id} onClick={() => setSel(q.id)}
              className={clsx('block w-full border-t border-line px-6 py-3 text-left hover:bg-zinc-900', sel === q.id && 'bg-zinc-800/70')}>
              <div className="truncate font-mono text-xs text-zinc-200">{q.sql.replace(/--.*\n/g, '').replace(/\s+/g, ' ').trim()}</div>
              <div className="mt-1 flex gap-3 text-[11px] text-zinc-500">
                <span className={q.status === 'ok' ? 'text-emerald-400' : 'text-red-400'}>{q.status}</span>
                <span>{q.strategy}</span><span>{fmtMs(q.duration_ms)}</span>
                {q.status === 'ok' && <><span>{fmtInt(q.row_count)} rows</span><span>{fmtBytes(q.bytes_transferred)} moved</span></>}
                <span className="ml-auto">{fmtAgo(q.started_at)}</span>
              </div>
              {q.error && <div className="mt-1 truncate text-[11px] text-red-300">{q.error}</div>}
            </button>
          ))}
        </div>
      </div>
      <div className="flex min-w-0 flex-1 flex-col">
        {!sel && <Empty>Select a query to see its plan and metrics.</Empty>}
        {item.isLoading && <Spinner />}
        {item.data && (
          <>
            <div className="flex items-center gap-3 border-b border-line px-4 py-3">
              <div className="text-sm text-zinc-300">{item.data.strategy}</div>
              <Button className="ml-auto" onClick={() => nav('/query', { state: { sql: item.data!.sql } })}><SquareTerminal size={14} /> Open in workspace</Button>
            </div>
            {item.data.error && <ErrorBox error={item.data.error} className="m-4" />}
            {item.data.metrics && item.data.plan && <MetricsPanel m={item.data.metrics} plan={item.data.plan} />}
            {item.data.plan && <div className="min-h-80 flex-1 border-t border-line"><PlanGraph plan={item.data.plan} analyzed={!!item.data.metrics} /></div>}
          </>
        )}
      </div>
    </div>
  )
}

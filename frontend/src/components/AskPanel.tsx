import { sql as sqlLang, PostgreSQL } from '@codemirror/lang-sql'
import { useMutation, useQuery } from '@tanstack/react-query'
import CodeMirror from '@uiw/react-codemirror'
import { CircleCheck, CircleX, Pencil, Play, Sparkles, X } from 'lucide-react'
import { useEffect, useState } from 'react'
import { api, type Suggestion } from '../api'
import { Button, ErrorBox, fmtMs } from './ui'

const EXAMPLES = [
  'Which customers from India placed urgent orders?',
  'Top 10 brands by units sold',
  'Total units in stock per supplier country',
  'Net revenue per product category from customers in Europe',
]

/** Ask a question in English; a local model proposes SQL; nothing runs until the user approves it. */
export default function AskPanel({ onApprove, onEdit }: { onApprove: (sql: string) => void; onEdit: (sql: string) => void }) {
  const status = useQuery({ queryKey: ['assistant'], queryFn: api.assistantStatus, staleTime: 30_000 })
  const [question, setQuestion] = useState('')
  const [model, setModel] = useState<string | null>(null)
  const [proposal, setProposal] = useState<Suggestion | null>(null)
  const chosen = model ?? status.data?.default_model ?? null

  // load the model into memory while the user is typing, so the first answer is quick
  useEffect(() => {
    if (status.data?.available && chosen) api.assistantWarm(chosen).catch(() => {})
  }, [status.data?.available, chosen])

  const ask = useMutation({
    mutationFn: (q: string) => api.askSql(q, chosen),
    onSuccess: setProposal,
  })
  const submit = (q = question) => {
    if (!q.trim()) return
    setQuestion(q)
    setProposal(null)
    ask.mutate(q)
  }

  const available = status.data?.available
  return (
    <div className="border-b border-line bg-panel/60">
      <form className="flex items-center gap-2 px-4 py-2" onSubmit={(e) => { e.preventDefault(); submit() }}>
        <Sparkles size={15} className="shrink-0 text-accent" />
        <input value={question} onChange={(e) => setQuestion(e.target.value)} disabled={!available}
          placeholder={available ? 'Ask in plain English, e.g. “Which customers from India placed urgent orders?”' : 'Ask in plain English (needs a local model, see below)'}
          className="min-w-0 flex-1 rounded-md border border-line bg-bg px-3 py-1.5 text-sm text-zinc-100 outline-none placeholder:text-zinc-600 focus:border-accent/60" />
        {available && status.data!.models.length > 1 && (
          <select value={chosen ?? ''} onChange={(e) => setModel(e.target.value)}
            className="rounded-md border border-line bg-bg px-2 py-1.5 text-xs text-zinc-300" title="Local model">
            {status.data!.models.map((m) => <option key={m.name} value={m.name}>{m.name}</option>)}
          </select>
        )}
        <Button type="submit" disabled={!available || !question.trim()} loading={ask.isPending}>Write SQL</Button>
      </form>

      {status.data && !available && (
        <div className="px-4 pb-2 text-xs text-zinc-500">
          English questions use a free model running on this computer through Ollama. {status.data.error}.
          Start it with <code className="text-zinc-300">ollama serve</code> and pull a model with{' '}
          <code className="text-zinc-300">ollama pull {status.data.default_model ?? 'qwen2.5-coder:3b'}</code>.
        </div>
      )}
      {available && !proposal && !ask.isPending && !ask.error && (
        <div className="flex flex-wrap gap-1.5 px-4 pb-2">
          {EXAMPLES.map((q) => (
            <button key={q} onClick={() => submit(q)}
              className="rounded-full border border-line px-2.5 py-0.5 text-[11px] text-zinc-400 hover:border-accent/50 hover:text-zinc-200">{q}</button>
          ))}
        </div>
      )}
      {ask.error && <ErrorBox error={ask.error} className="mx-4 mb-2" />}

      {proposal && (
        <div className="mx-4 mb-3 overflow-hidden rounded-lg border border-line bg-bg">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-line px-3 py-1.5 text-xs text-zinc-400">
            <span className="font-medium text-zinc-200">Proposed SQL — review before running</span>
            {proposal.valid
              ? <span className="flex items-center gap-1 text-emerald-400"><CircleCheck size={13} /> checked against the catalogue</span>
              : <span className="flex items-center gap-1 text-red-400"><CircleX size={13} /> {proposal.error}</span>}
            <span>{proposal.model} · {fmtMs(proposal.ms)}{proposal.attempts > 1 ? ` · fixed after ${proposal.attempts - 1} retry` : ''}</span>
            <button onClick={() => setProposal(null)} className="ml-auto text-zinc-500 hover:text-zinc-200" title="Discard"><X size={14} /></button>
          </div>
          <CodeMirror value={proposal.sql} editable={false} theme="dark" maxHeight="180px"
            extensions={[sqlLang({ dialect: PostgreSQL })]} basicSetup={{ lineNumbers: false, foldGutter: false, highlightActiveLine: false }} />
          <div className="flex gap-2 border-t border-line px-3 py-2">
            <Button variant="primary" disabled={!proposal.valid} onClick={() => { onApprove(proposal.sql); setProposal(null) }}>
              <Play size={13} /> Approve &amp; run
            </Button>
            <Button onClick={() => { onEdit(proposal.sql); setProposal(null) }}><Pencil size={13} /> Edit in editor</Button>
            <Button variant="ghost" onClick={() => setProposal(null)}>Discard</Button>
          </div>
        </div>
      )}
    </div>
  )
}

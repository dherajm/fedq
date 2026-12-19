import clsx from 'clsx'
import { CircleAlert, Cpu, Database, FileCode2, FileSpreadsheet, Leaf, LoaderCircle } from 'lucide-react'
import type { ButtonHTMLAttributes, ReactNode } from 'react'

export const KIND_META: Record<string, { label: string; color: string; text: string; bg: string; border: string }> = {
  postgres: { label: 'PostgreSQL', color: '#60a5fa', text: 'text-pg', bg: 'bg-pg/10', border: 'border-pg/40' },
  mongodb: { label: 'MongoDB', color: '#4ade80', text: 'text-mongo', bg: 'bg-mongo/10', border: 'border-mongo/40' },
  csv: { label: 'CSV', color: '#fbbf24', text: 'text-csv', bg: 'bg-csv/10', border: 'border-csv/40' },
  xml: { label: 'XML', color: '#f472b6', text: 'text-xml', bg: 'bg-xml/10', border: 'border-xml/40' },
  engine: { label: 'FedQ engine', color: '#a78bfa', text: 'text-engine', bg: 'bg-engine/10', border: 'border-engine/40' },
}

export function SourceIcon({ kind, size = 16, className }: { kind: string; size?: number; className?: string }) {
  const cls = clsx(KIND_META[kind]?.text, className)
  if (kind === 'mongodb') return <Leaf size={size} className={cls} />
  if (kind === 'csv') return <FileSpreadsheet size={size} className={cls} />
  if (kind === 'xml') return <FileCode2 size={size} className={cls} />
  if (kind === 'engine') return <Cpu size={size} className={cls} />
  return <Database size={size} className={cls} />
}

export function KindBadge({ kind, name }: { kind: string; name?: string }) {
  const m = KIND_META[kind] ?? KIND_META.engine
  return (
    <span className={clsx('inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 text-xs font-medium', m.bg, m.border, m.text)}>
      <SourceIcon kind={kind} size={12} />
      {name ?? m.label}
    </span>
  )
}

export function Card({ children, className, title, action }: { children: ReactNode; className?: string; title?: ReactNode; action?: ReactNode }) {
  return (
    <section className={clsx('rounded-xl border border-line bg-panel', className)}>
      {(title || action) && (
        <header className="flex items-center justify-between gap-3 border-b border-line px-4 py-3">
          <h3 className="text-sm font-semibold text-zinc-200">{title}</h3>
          {action}
        </header>
      )}
      {children}
    </section>
  )
}

type Variant = 'primary' | 'secondary' | 'ghost' | 'danger'
export function Button({ variant = 'secondary', className, loading, children, ...rest }:
  ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; loading?: boolean }) {
  return (
    <button
      {...rest}
      disabled={rest.disabled || loading}
      className={clsx(
        'inline-flex items-center justify-center gap-1.5 rounded-lg px-3 py-1.5 text-sm font-medium transition disabled:cursor-not-allowed disabled:opacity-50',
        variant === 'primary' && 'bg-accent text-zinc-950 hover:bg-emerald-300',
        variant === 'secondary' && 'border border-line bg-panel2 text-zinc-200 hover:border-zinc-600 hover:bg-zinc-800',
        variant === 'ghost' && 'text-zinc-400 hover:bg-zinc-800 hover:text-zinc-100',
        variant === 'danger' && 'border border-red-900 bg-red-950/40 text-red-300 hover:bg-red-950',
        className,
      )}
    >
      {loading && <LoaderCircle size={14} className="animate-spin" />}
      {children}
    </button>
  )
}

export function Spinner({ label }: { label?: string }) {
  return (
    <div className="flex items-center gap-2 p-6 text-sm text-zinc-400">
      <LoaderCircle size={16} className="animate-spin" /> {label ?? 'Loading…'}
    </div>
  )
}

export function ErrorBox({ error, className }: { error: unknown; className?: string }) {
  if (!error) return null
  const msg = error instanceof Error ? error.message : String(error)
  const kind = (error as { kind?: string }).kind
  return (
    <div className={clsx('flex items-start gap-2 rounded-lg border border-red-900/70 bg-red-950/30 px-3 py-2 text-sm text-red-200', className)}>
      <CircleAlert size={16} className="mt-0.5 shrink-0 text-red-400" />
      <div>
        {kind && kind !== 'network' && <span className="mr-2 rounded bg-red-900/60 px-1.5 py-0.5 text-[11px] uppercase tracking-wide">{kind}</span>}
        {msg}
      </div>
    </div>
  )
}

export function Stat({ label, value, hint, className }: { label: string; value: ReactNode; hint?: ReactNode; className?: string }) {
  return (
    <div className={clsx('rounded-xl border border-line bg-panel px-4 py-3', className)}>
      <div className="text-xs text-zinc-500">{label}</div>
      <div className="mt-1 text-xl font-semibold tabular-nums text-zinc-100">{value}</div>
      {hint && <div className="mt-0.5 text-xs text-zinc-500">{hint}</div>}
    </div>
  )
}

export function Tabs<T extends string>({ tabs, value, onChange }: { tabs: { id: T; label: ReactNode }[]; value: T; onChange: (t: T) => void }) {
  return (
    <div className="flex gap-1 border-b border-line px-2">
      {tabs.map((t) => (
        <button
          key={t.id}
          onClick={() => onChange(t.id)}
          className={clsx(
            '-mb-px border-b-2 px-3 py-2 text-sm transition',
            value === t.id ? 'border-accent text-zinc-100' : 'border-transparent text-zinc-500 hover:text-zinc-300',
          )}
        >
          {t.label}
        </button>
      ))}
    </div>
  )
}

export function PageHeader({ title, subtitle, action }: { title: string; subtitle?: ReactNode; action?: ReactNode }) {
  return (
    <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-zinc-50">{title}</h1>
        {subtitle && <p className="mt-1 text-sm text-zinc-400">{subtitle}</p>}
      </div>
      {action}
    </div>
  )
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="p-8 text-center text-sm text-zinc-500">{children}</div>
}

// ------------------------------------------------------------------ formatting
export const fmtInt = (n: number | null | undefined) => (n == null ? '—' : Math.round(n).toLocaleString())
export function fmtBytes(n: number | null | undefined) {
  if (n == null) return '—'
  if (n < 1024) return `${Math.round(n)} B`
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`
  return `${(n / 1024 ** 3).toFixed(2)} GB`
}
export function fmtMs(n: number | null | undefined) {
  if (n == null) return '—'
  if (n < 1) return `${n.toFixed(2)} ms`
  if (n < 1000) return `${n.toFixed(n < 10 ? 1 : 0)} ms`
  return `${(n / 1000).toFixed(2)} s`
}
export function fmtAgo(ts: number | null | undefined) {
  if (!ts) return 'never'
  const s = Date.now() / 1000 - ts
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)} min ago`
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`
  return `${Math.floor(s / 86400)} d ago`
}
export function fmtCell(v: unknown) {
  if (v === null || v === undefined) return <span className="text-zinc-600">NULL</span>
  if (typeof v === 'number') return Number.isInteger(v) ? v.toLocaleString() : v.toLocaleString(undefined, { maximumFractionDigits: 4 })
  if (typeof v === 'boolean') return v ? 'true' : 'false'
  return String(v)
}
export function qError(est: number | null, act: number) {
  if (est == null) return null
  const e = Math.max(est, 1)
  const a = Math.max(act, 1)
  return Math.max(e / a, a / e)
}

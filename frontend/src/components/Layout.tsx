import clsx from 'clsx'
import { BookOpen, FlaskConical, GitCompare, History, LayoutDashboard, Network, SquareTerminal, Table2 } from 'lucide-react'
import { NavLink, Outlet } from 'react-router-dom'
import { ActiveDataset } from './DatasetPicker'

const NAV = [
  { to: '/', label: 'Overview', icon: LayoutDashboard, end: true },
  { to: '/sources', label: 'Sources', icon: Network },
  { to: '/catalog', label: 'Catalogue', icon: Table2 },
  { to: '/query', label: 'Query workspace', icon: SquareTerminal },
  { to: '/compare', label: 'Compare strategies', icon: GitCompare },
  { to: '/benchmark', label: 'Benchmark Lab', icon: FlaskConical },
  { to: '/history', label: 'History', icon: History },
]

export default function Layout() {
  return (
    <div className="flex h-full">
      <aside className="flex w-56 shrink-0 flex-col border-r border-line bg-panel">
        <div className="flex items-center gap-2.5 px-5 py-5">
          <div className="grid h-8 w-8 place-items-center rounded-lg bg-accent/15 text-accent">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <ellipse cx="12" cy="5" rx="9" ry="3" />
              <path d="M3 5v14a9 3 0 0 0 18 0V5" />
              <path d="M3 12a9 3 0 0 0 18 0" />
            </svg>
          </div>
          <div>
            <div className="text-sm font-semibold text-zinc-100">FedQ</div>
            <div className="text-[11px] text-zinc-500">Federated query engine</div>
          </div>
        </div>
        <nav className="flex flex-1 flex-col gap-0.5 px-3">
          {NAV.map(({ to, label, icon: Icon, end }) => (
            <NavLink
              key={to}
              to={to}
              end={end}
              className={({ isActive }) =>
                clsx(
                  'flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm transition',
                  isActive ? 'bg-zinc-800 text-zinc-50' : 'text-zinc-400 hover:bg-zinc-800/60 hover:text-zinc-200',
                )
              }
            >
              <Icon size={16} />
              {label}
            </NavLink>
          ))}
        </nav>
        <div className="m-3 rounded-lg border border-line p-3 text-[11px] leading-relaxed text-zinc-500">
          <div className="mb-1 flex items-center gap-1.5 font-medium text-zinc-400"><BookOpen size={12} /> ADSA + ADBMS project</div>
          PostgreSQL · MongoDB · CSV · XML
          <div className="mt-1 text-zinc-400"><ActiveDataset /></div>
        </div>
      </aside>
      <main className="min-w-0 flex-1 overflow-auto">
        <Outlet />
      </main>
    </div>
  )
}

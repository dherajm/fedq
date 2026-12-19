export type Capabilities = Record<string, 'source' | 'connector' | 'none'>

export interface Source {
  id: number
  name: string
  kind: 'postgres' | 'mongodb' | 'csv' | 'xml'
  config: Record<string, string>
  enabled: boolean
  latency_ms: number
  bandwidth_mbps: number
  created_at: number
  table_count: number
  total_rows: number
  analyzed: boolean
  capabilities: Capabilities
  tables?: Table[]
}

export interface AssistantStatus {
  available: boolean
  error: string | null
  models: { name: string; size_gb: number; params: string | null }[]
  default_model: string | null
  url: string
}

export interface Suggestion {
  sql: string
  valid: boolean
  error: string | null
  model: string
  attempts: number
  ms: number
  model_ms: number[]
  prompt_tokens: number
  output_tokens: number
}

export interface ColumnStats {
  ndv: number | null
  null_frac: number | null
  min: unknown
  max: unknown
  histogram: unknown[] | null
  mcv?: [unknown, number][] | null
}

export interface Column {
  id: number
  name: string
  native_path: string
  type: string
  nullable: boolean
  presence: number | null
  hidden: boolean
  description?: string | null
  stats?: ColumnStats | null
}

export interface Table {
  id: number
  name: string
  native_name: string
  source_id: number
  source: string
  source_kind: Source['kind']
  row_count: number | null
  avg_row_bytes: number | null
  analyzed_at: number | null
  indexes: { columns: string[]; unique: boolean }[]
  columns: Column[]
}

export interface PlanNode {
  id: string
  op: string
  label: string
  details: Record<string, any>
  est_rows: number | null
  est_cost: number | null
  act_rows: number
  time_ms: number
  peak_bytes: number
  children: PlanNode[]
}

export interface TimelineEntry {
  fragment: string
  source: string
  source_kind: Source['kind']
  worker: number
  start_ms: number
  end_ms: number
  rows: number
  bytes: number
}

export interface Plan {
  strategy: string
  strategy_label: string
  optimizer: Record<string, any>
  notes: string[]
  fragments: PlanNode[]
  root: PlanNode
  query_graph: {
    nodes: { alias: string; table: string; source: string; source_kind: Source['kind']; rows: number; local_predicates: string[] }[]
    edges: { left: string; right: string; on: string }[]
  }
  timeline?: TimelineEntry[]
  timings?: Record<string, number>
}

export interface Metrics {
  bind_ms: number
  plan_ms: number
  fetch_ms: number
  execute_ms: number
  total_ms: number
  network_ms: number
  rows_transferred: number
  bytes_transferred: number
  intermediate_rows_max: number
  intermediate_rows_sum: number
  memory_estimate_bytes: number
  optimizer_ms: number
  plans_considered: number
  result_rows: number
  workers: number
  policy: string
  fragments: Record<string, any>[]
}

export interface Oracle {
  status: 'match' | 'mismatch' | 'unavailable'
  message: string
  expected_rows?: number
}

export interface QueryResult {
  id: string
  strategy: string
  columns: { name: string; type: string }[]
  row_count: number
  rows: unknown[][]
  offset: number
  plan: Plan
  metrics: Metrics
  options: Record<string, unknown>
  oracle?: Oracle
  agrees_with_first?: boolean
  agreement_message?: string
}

export interface RunOptions {
  workers: number
  policy: string
  network: boolean
  timeout_s: number
  join_algorithm: string | null
  semijoin: boolean
}

export interface Meta {
  kinds: string[]
  config_fields: Record<string, { key: string; label: string; placeholder: string }[]>
  capability_labels: Record<string, string>
  strategies: { id: string; label: string }[]
  join_algorithms: string[]
  policies: string[]
  network_profiles: Record<string, string>
}

export interface HistoryItem {
  id: string
  sql: string
  strategy: string
  status: string
  error: string | null
  row_count: number | null
  duration_ms: number | null
  started_at: number
  rows_transferred: number | null
  bytes_transferred: number | null
}

export interface SavedQuery {
  id: number
  name: string
  sql: string
  tags: string
}

export interface BenchCell {
  query: string
  variant: string
  strategy: string
  median_ms: number
  min_ms: number
  max_ms: number
  p90_ms: number
  stdev_ms: number
  fetch_ms: number
  network_ms: number
  execute_ms: number
  optimizer_ms: number
  rows_transferred: number
  bytes_transferred: number
  semijoin_bytes_sent: number
  memory_estimate_bytes: number
  intermediate_rows_max: number
  fragments: number
  result_rows: number
  runs_ms: number[]
  correct: boolean | null
  check?: string
  error?: string
  semijoins?: number
  join_algorithm?: string
  notes?: string[]
}

export interface BenchSummary {
  queries: number
  correct: number
  errors: number
  total_ms: number
  rows_transferred: number
  bytes_transferred: number
  geomean_speedup: number | null
  geomean_bytes_reduction: number | null
}

export interface BenchResult {
  id: string
  status: 'pending' | 'running' | 'done' | 'cancelled' | 'error'
  error: string | null
  started_at: number
  finished_at: number | null
  config: { queries: string[]; variants: string[]; profile: string; repetitions: number; warmup: number }
  environment: { python: string; machine: string; system: string; scale_factor: number | null; network: string; dataset?: string | null; skew?: number; calibrated?: boolean }
  queries: Record<string, string>
  variants: Record<string, string>
  cells: BenchCell[]
  summary: Record<string, BenchSummary>
}

export interface BenchProgress {
  id: string
  status: BenchResult['status']
  done: number
  total: number
  current: string | null
  error: string | null
}

export interface BenchListItem {
  id: string
  status: string
  started_at: number
  profile: string
  variants: string[]
  queries: number
  repetitions: number
  scale_factor: number | null
  dataset?: string | null
}

export interface Dataset {
  id: string
  sf: number
  skew: number
  rows: Record<string, number>
  total_rows: number
  loaded_at: number
  load_seconds: number
}

export interface DatasetState {
  active: string | null
  available: Dataset[]
  switch: { status: 'idle' | 'running' | 'done' | 'error'; dataset?: string; log?: string[]; error?: string; seconds?: number }
}

export interface BenchOptions {
  queries: { id: string; title: string }[]
  variants: { id: string; label: string; default: boolean }[]
  profiles: Record<string, string>
}

export class ApiError extends Error {
  kind?: string
  line?: number | null
  col?: number | null
  constructor(message: string, kind?: string, line?: number | null, col?: number | null) {
    super(message)
    this.kind = kind
    this.line = line
    this.col = col
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  let res: Response
  try {
    res = await fetch(`/api${path}`, {
      method,
      headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    })
  } catch {
    throw new ApiError('Cannot reach the FedQ server. Is the backend running on port 8000?', 'network')
  }
  const text = await res.text()
  const data = text ? JSON.parse(text) : null
  if (!res.ok) {
    const d = data?.detail
    if (typeof d === 'string') throw new ApiError(d)
    if (Array.isArray(d)) throw new ApiError(d.map((x: any) => x.msg).join('; '), 'validation')
    throw new ApiError(d?.message ?? `Request failed (${res.status})`, d?.kind, d?.line, d?.col)
  }
  return data as T
}

export const api = {
  meta: () => request<Meta>('GET', '/meta'),
  overview: () => request<{ sources: Source[]; recent: HistoryItem[]; tables: number; rows: number }>('GET', '/overview'),
  sources: () => request<Source[]>('GET', '/sources'),
  source: (id: number) => request<Source>('GET', `/sources/${id}`),
  sourceHealth: (id: number) => request<{ ok: boolean; latency_ms?: number; version?: string; message?: string }>('GET', `/sources/${id}/health`),
  testSource: (kind: string, config: Record<string, string>) =>
    request<{ ok: boolean; message?: string; version?: string; latency_ms?: number; tables?: { name: string; rows: number; columns: number }[] }>('POST', '/sources/test', { kind, config }),
  addSource: (b: { name: string; kind: string; config: Record<string, string>; latency_ms?: number; bandwidth_mbps?: number }) =>
    request<Source>('POST', '/sources', b),
  patchSource: (id: number, b: Partial<Pick<Source, 'name' | 'enabled' | 'latency_ms' | 'bandwidth_mbps'>>) =>
    request<Source>('PATCH', `/sources/${id}`, b),
  deleteSource: (id: number) => request<{ ok: boolean }>('DELETE', `/sources/${id}`),
  discover: (id: number) => request<Source>('POST', `/sources/${id}/discover`),
  analyze: (id: number) => request<{ tables: { table: string; rows: number; time_ms: number }[] }>('POST', `/sources/${id}/analyze`),
  networkProfile: (profile: string) => request<Source[]>('POST', '/settings/network-profile', { profile }),
  registerDemo: () => request<{ registered: string[] }>('POST', '/demo/register'),
  catalog: () => request<Table[]>('GET', '/catalog'),
  preview: (id: number) => request<{ columns: string[]; rows: unknown[][] }>('GET', `/catalog/tables/${id}/preview`),
  renameTable: (id: number, name: string) => request<Table>('PATCH', `/catalog/tables/${id}`, { name }),
  patchColumn: (id: number, b: { name?: string; type?: string; hidden?: boolean; description?: string }) => request('PATCH', `/catalog/columns/${id}`, b),
  query: (sql: string, strategy: string, options: RunOptions, client_id: string, check_oracle: boolean) =>
    request<QueryResult>('POST', '/query', { sql, strategy, options, client_id, check_oracle }),
  cancel: (client_id: string) => request('POST', `/query/cancel/${client_id}`),
  explain: (sql: string, strategy: string, options: RunOptions) => request<Plan>('POST', '/explain', { sql, strategy, options }),
  assistantStatus: () => request<AssistantStatus>('GET', '/assistant/status'),
  assistantWarm: (model: string) => request<{ ok: boolean }>('POST', '/assistant/warm', { question: '', model }),
  askSql: (question: string, model: string | null) => request<Suggestion>('POST', '/assistant/sql', { question, model }),
  compare: (sql: string, options: RunOptions) =>
    request<{ runs: QueryResult[]; oracle: Oracle | null }>('POST', '/compare', { sql, options, check_oracle: true }),
  rows: (id: string, offset: number) => request<{ rows: unknown[][]; offset: number; row_count: number }>('GET', `/query/${id}/rows?offset=${offset}`),
  history: () => request<HistoryItem[]>('GET', '/history'),
  historyItem: (id: string) => request<HistoryItem & { plan: Plan | null; metrics: Metrics | null }>('GET', `/history/${id}`),
  datasets: () => request<DatasetState>('GET', '/datasets'),
  activateDataset: (id: string) => request<DatasetState['switch']>('POST', `/datasets/${id}/activate`),
  benchOptions: () => request<BenchOptions>('GET', '/bench/options'),
  benchRun: (b: { queries: string[]; variants: string[]; profile: string; repetitions: number; warmup: number }) =>
    request<BenchProgress>('POST', '/bench/run', b),
  benchJob: (id: string) => request<BenchProgress & { result: BenchResult }>('GET', `/bench/jobs/${id}`),
  benchCancel: (id: string) => request<BenchProgress>('POST', `/bench/jobs/${id}/cancel`),
  benchResults: () => request<BenchListItem[]>('GET', '/bench/results'),
  benchResult: (id: string) => request<BenchResult>('GET', `/bench/results/${id}`),
  saved: () => request<SavedQuery[]>('GET', '/saved-queries'),
  save: (name: string, sql: string) => request<{ id: number }>('POST', '/saved-queries', { name, sql }),
  deleteSaved: (id: number) => request('DELETE', `/saved-queries/${id}`),
}

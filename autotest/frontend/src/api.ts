export type Stage =
  | 'queued' | 'exploring' | 'generating' | 'awaiting_review' | 'building_scripts'
  | 'executing' | 'reporting' | 'completed' | 'failed'

export interface Locator { strategy: string; value: string; role?: string | null; name_pattern?: string | null }

export interface Element {
  id: string; kind: string; label: string; input_type?: string | null; locator: Locator
  href?: string | null; target_screen_id?: string | null; required: boolean
  min_length?: number | null; max_length?: number | null; options: string[]
  destructive: boolean; sensitive: boolean; disabled?: boolean; writes?: boolean; global_nav?: boolean
  form_action?: string | null; form_method?: string | null
}

export interface Screen {
  id: string; url: string; path: string; title: string; status_code?: number | null
  name: string; purpose: string; screenshot?: string | null; headings: string[]
  elements: Element[]; error?: string | null; unlocated?: RowControl[]
  kind: 'page' | 'state'; parent_id?: string | null; entry: string[]; trigger_label: string
  template?: string; canonical?: string | null
  setup?: { screen_id: string; element_id: string }[]
  via?: { form_action: string; value: string; kind: 'results' | 'no-results'; field_label?: string } | null
  // test-environment mode: the add -> edit -> delete flow observed with AutoTest's own record
  lifecycle?: { list_path: string; created: boolean; edit: { name: string; save: string } | null
    delete: { name: string; confirm?: string | null } | null; left_behind: string[]; blocked: string[]
    details?: { role: string; name: string } | null
    validation?: InvalidSave[]; creations?: CreateVariant[] } | null
}

// test-environment mode: one invalid save tried on the add form, and what the application did
export interface InvalidSave {
  id: string; kind: 'duplicate' | 'too_long' | 'bad_format' | 'empty' | 'special'; field_id: string; value: string
  format?: string; message?: string | null; outcome: 'rejected' | 'accepted' | 'browser' | 'unclear'
}

// test-environment mode: another way of adding a record, and what its row and page showed
export interface CreateVariant {
  id: string; kind: 'optional' | 'option' | 'checkbox'; field_id?: string; overrides: Record<string, string>
  row_shows: string[]; row_hides: string[]; details_shows: string[]; details_hides: string[]; outcome: string
}

export interface Step {
  action: string; element_id?: string | null; screen_id?: string | null
  value?: string | null; secret_env?: string | null
}

export type Review = 'pending' | 'approved' | 'rejected'

/** A control seen several times without a unique locator (a Delete in every row): listing only. */
export interface RowControl { id: string; kind: string; label: string; count?: number }

export interface TestCase {
  id: string; screen_id: string; title: string; category: string; priority: 'P' | ''
  steps: Step[]; expected_result: string; status: Review; source: string
  functionality?: string; preconditions?: string[]; evidence?: string; test_data?: string[]
  requires_writes?: boolean
  objective?: string; severity?: Severity | ''
  /** Computed by the backend from the validated steps: what a pass of this case proves. */
  verification_level?: Level | 'manual' | ''; verifies?: string[]; trace?: string[]
  /** manual: a control AutoTest saw but will not use (job, payment, existing data...). Listed, never run. */
  automation?: 'automated' | 'manual'; manual_reason?: string
}
export type Level = 'presence' | 'state' | 'interaction' | 'navigation' | 'outcome'
export type Severity = 'critical' | 'major' | 'minor' | 'trivial'

export type Outcome = 'passed' | 'failed' | 'skipped' | 'error' | 'blocked'
export interface LogEvent { category: string; message: string; count: number; detail?: string }

export interface Result {
  test_case_id: string; outcome: Outcome; duration_s: number
  message: string; screenshot?: string | null; console: string[]; page_errors: string[]
  trace?: string | null; attempts: number; flaky: boolean
  history: { attempt: number; outcome: string; message: string; screenshot?: string | null; trace?: string | null }[]
  failure_kind?: string; log_events?: LogEvent[]; log_summary?: Record<string, number>; script_line?: number | null
}

export interface Coverage {
  screen_id: string; screen: string; path: string; error?: string | null; tests: number
  mandatory: number; passed: number; failed: number; skipped: number; blocked?: number; kind?: string
}

export interface Bucket { tests: number; mandatory: number; passed: number; failed: number; blocked: number; skipped: number }
export interface Duplicate { screen_id: string; title: string; duplicate_of: string; reason: string }

export interface InfraCheck { name: string; status: 'ok' | 'warning' | 'failed' | 'not_checked'; detail: string; ms?: number }
export interface ApiEndpoint {
  method: string; path: string; count: number; statuses: Record<string, number>; median_ms: number | null
  max_ms: number | null; server_errors: number; client_errors: number; failures: string[]; slow: boolean
}
/** Read-only checks of the target before exploring, plus the API calls the app made while it was explored. */
export interface Infrastructure {
  target: string; checked_at: string; checks: InfraCheck[]; not_checked: string[]
  apis?: { endpoints: ApiEndpoint[]; total_calls: number; with_errors: number; slow: number }
}

/** What exploring did not reach (no tests exist for any of it). `items` lists up to 50; `total` is exact. */
export interface GapList<T> { total: number; items: T[] }
export interface CoverageGaps {
  stopped_by?: 'screen_limit' | 'time_limit' | 'bot_challenge' | null
  limits?: { max_screens: number; max_depth: number; time_budget_s: number }
  unvisited_pages?: GapList<string>; unvisited_searches?: GapList<string>; unexplored_filters?: GapList<string>
  unprobed_controls?: GapList<{ path: string; controls: number }>; too_deep?: GapList<string>
  failed_probes?: GapList<{ path: string; controls: number; examples: string[]; reason: string }>
  trigger_capped?: GapList<{ path: string; controls: number; tried: number }>
  element_capped?: GapList<{ path: string; limit: number }>
  no_locator?: GapList<{ path: string; controls: number; examples: string[] }>
  sampled?: GapList<{ path: string; controls: number; examples: string[] }>
  foreign_frames?: GapList<{ host: string; path: string }>
  no_sample?: GapList<{ field: string; accept: string }>
  template_skipped?: GapList<{ template: string; skipped: number; examples: string[] }>
  unsafe_links?: GapList<{ path: string; label?: string | null }>
  login_redirects?: GapList<string>; off_origin?: GapList<string>
  deeper_states?: GapList<{ path: string; after: string; controls: number; reason: string }>
}

export interface Summary {
  total?: number; passed?: number; failed?: number; skipped?: number; error?: number
  pass_rate?: number; mandatory_failed?: number; screens_discovered?: number; screens_covered?: number
  coverage?: Coverage[]; generation_warnings?: string[]; exploration_warnings?: string[]
  coverage_gaps?: CoverageGaps
  infrastructure?: Infrastructure
  flaky?: number; retried?: number; stable_pass_rate?: number
  generation_stats?: GenerationStats
  blocked?: number; verified?: number; pass_rate_all?: number; mode?: string; write_scope?: string[]
  generated_cases?: number; mandatory_total?: number; mandatory_passed?: number; mandatory_blocked?: number
  duration_s?: number; functional_coverage?: Record<string, Bucket>; scenario_distribution?: Record<string, number>
  positive_negative?: { positive: number; negative: number }
  duplicates?: { removed: number; by_source: Record<string, number>; examples: Duplicate[] }
  unverified_actions?: { blocked_writes: number; rejected_at_generation: number }
  failure_kinds?: Record<string, number>; log_totals?: Record<string, number>
  stability?: { executions: number; cases_compared: number; consistent_pct: number | null }
  verification_levels?: Record<Level, { tests: number; passed: number }>
  generated_manual?: number
  manual?: { approved: number; by_reason: Record<string, number>
    cases: { test_case_id: string; title: string; screen_id: string; priority: string; reason: string }[] }
}

export interface GenerationStats {
  proposed?: Record<string, number>; accepted?: Record<string, number>; rejected?: number
  valid_pct?: Record<string, number>; fallback_screens?: string[]; duplicates_removed?: number
  unverified_rejected?: number
  gemini?: { calls: number; retries: number; failures: number; prompt_tokens: number; output_tokens: number
    latency_s: number; cost?: { usd: number | null; note?: string } } | null
}

export interface AuthSession {
  id: string; name: string; origin: string; login_url: string
  status: 'starting' | 'waiting_for_user' | 'saved' | 'cancelled' | 'failed'
  error?: string | null; created_at: string; saved_at?: string | null; cookie_count?: number | null
  /** Set when AutoTest signs in itself with a saved credential (it signs in again before every run). */
  credential_id?: string | null
}

/** A saved credential. Secret values are never sent to the browser: only whether they are set. */
export interface Credential {
  id: string; name: string; purpose: string; origin?: string | null; login_url?: string | null
  created_at: string; updated_at: string; last_used_at?: string | null; readable: boolean
  fields: { name: string; secret: boolean; set: boolean; value?: string }[]
}
/** A form that asks for connection details (database, repository, API ...), found while exploring. */
export interface ConnectionForm {
  key: string; screen_id: string; screen_name: string; title: string
  fields: { element_id: string; label: string; kind: string; secret: boolean; required: boolean }[]
  credential_id?: string | null; credential_name?: string | null; credential_missing: boolean
  linked_by?: 'auto' | 'user' | null; case_ids: string[]; purpose: string
  suggestions: { credential_id: string; name: string; matched: number; missing: string[] }[]
}
export interface CredentialFieldInput { name: string; value: string | null; secret: boolean }

export interface Run {
  id: number; url: string; stage: Stage; message: string; error?: string | null; ai_mode: string
  max_screens: number; created_at: string; updated_at: string; busy?: boolean; summary?: Summary | null
  session_id?: string | null; options?: { write_scope?: string[]; write_mode?: 'read_only' | 'scope' | 'test_env'; seed_paths?: string[]
    coverage?: 'standard' | 'full' }
  /** The run's queued or running stage, from the persistent job queue (null when idle). */
  job?: { id: number; kind: 'discover' | 'execute'; state: 'queued' | 'running'; position?: number | null
    cancel_requested?: number; started_at?: string | null } | null
}

export interface RunDetail extends Run { screens: Screen[]; test_cases: TestCase[]; results: Result[] }

/** Deployment settings (signed-in users only). */
export interface Health { gemini_configured: boolean; gemini_model: string; max_screens: number; max_screens_full?: number }

export interface Cadence { every: 'day' | 'weekday' | 'week' | 'hours'; time?: string; weekday?: number; hours?: number }
export interface ScheduleOutcome {
  status: 'passed' | 'failed' | 'error' | 'review'; at?: string; run_id?: number; message?: string
  total?: number; passed?: number; failed?: number; blocked?: number; new_failures?: string[]; fixed?: string[]
  compared_with?: number | null; auto_approved?: number | null
}
export interface Schedule {
  id: number; name: string; kind: 'rerun' | 'full'; enabled: boolean; cadence: Cadence; when: string
  config: { run_id?: number; url?: string; ai_mode?: string; coverage?: string; write_mode?: string
    auto_approve?: boolean; credential_id?: string | null; test_env_confirmed?: boolean }
  next_run_at: string | null; last_run_at: string | null; last_run_id: number | null
  last_outcome: ScheduleOutcome | null; pending: { run_id: number; step: string; since: string } | null
}
export interface ScheduleInput {
  name: string; kind: 'rerun' | 'full'; enabled: boolean; cadence: Cadence; run_id?: number | null; url?: string
  ai_mode?: 'rule' | 'gemini'; coverage?: 'standard' | 'full'; write_mode?: 'read_only' | 'test_env'
  test_env_confirmed?: boolean; authorized?: boolean; auto_approve?: boolean; credential_id?: string | null
}
export interface Backup {
  name: string; created_at: string; reason: string; ok: boolean; integrity: string; runs: number
  db_bytes: number; includes_key: boolean; includes_runs: boolean; seconds: number
}
export interface Alert { level: 'critical' | 'warning' | 'info'; key: string; message: string }
export interface MonitorStatus {
  ok: boolean; checked_at: string; alerts: Alert[]
  database: { ok: boolean; schema_version: number; bytes: number }
  disk: { free_gb: number; data_bytes: number }
  backups: { enabled: boolean; count: number; latest_good: Backup | null; latest_good_age_h: number | null
    last_attempt: { ok: boolean; name?: string; error?: string; at: string } | null; keep: number; time: string; items: Backup[] }
  scheduler: { enabled: boolean; heartbeat: string | null; heartbeat_age_min: number | null }
  queue: { queued: number; running: number; max_running: number; max_queued: number; oldest_queued_age_s: number | null }
  schedules: { id: number; name: string; kind: string; enabled: boolean; when: string; next_run_at: string | null
    running: boolean; last: ScheduleOutcome | Record<string, never>; overdue: boolean }[]
  targets: { origin: string; schedules: string[]; ok: boolean; ms?: number; error?: string }[]
  recent_runs: { id: number; stage: Stage; url: string; created_at: string; total: number | null; passed: number | null
    failed: number | null; blocked: number | null; flaky: number | null; scheduled: boolean }[]
  gemini_configured: boolean
}

export function errorMessage(status: number, text: string): string {
  let body: unknown = null
  try { body = text ? JSON.parse(text) : null } catch { return `HTTP ${status}: ${text.slice(0, 200) || 'no response body'}` }
  // Current format: {"error": {"code", "message", "details"?: {"issues"?: [...], "fields"?: [...]}, "request_id"}}
  const err = (body as { error?: { message?: string; details?: { issues?: string[]; fields?: { field: string; message: string }[] } } } | null)?.error
  if (err && typeof err === 'object') {
    if (err.details?.issues?.length) return err.details.issues.join('\n')
    if (err.details?.fields?.length) return err.details.fields.map((f) => `${f.field}: ${f.message}`).join('\n')
    if (err.message) return err.message
  }
  const detail = (body as { detail?: unknown } | null)?.detail  // older backends
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {  // FastAPI request validation errors
    return detail.map((d: { loc?: unknown[]; msg?: string }) => `${(d.loc ?? []).slice(1).join('.')}: ${d.msg}`).join('\n')
  }
  if (detail && typeof detail === 'object' && 'issues' in detail) return (detail as { issues: string[] }).issues.join('\n')
  return `HTTP ${status}: ${JSON.stringify(detail ?? body)}`
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response
  try {
    res = await fetch(path, { headers: { 'Content-Type': 'application/json' }, ...init })
  } catch {
    throw new Error('Backend not reachable. Is it running on :8000?')
  }
  const text = await res.text()
  if (!res.ok) throw new Error(errorMessage(res.status, text))
  try { return (text ? JSON.parse(text) : null) as T } catch { throw new Error('Backend returned an invalid response.') }
}

async function plain(path: string): Promise<string> {
  const res = await fetch(path)
  return res.ok ? res.text() : ''
}

export const api = {
  health: () => req<Health>('/api/config'),
  runs: () => req<Run[]>('/api/runs'),
  run: (id: number) => req<RunDetail>(`/api/runs/${id}`),
  create: (body: { url: string; authorized: boolean; ai_mode: string; max_screens: number; session_id?: string
    write_scope?: string[]; write_mode?: 'read_only' | 'scope' | 'test_env'; test_env_confirmed?: boolean
    seed_paths?: string[]; coverage?: 'standard' | 'full' }) =>
    req<Run>('/api/runs', { method: 'POST', body: JSON.stringify(body) }),
  updateCase: (runId: number, caseId: string, body: Partial<TestCase>) =>
    req<TestCase>(`/api/runs/${runId}/test-cases/${caseId}`, { method: 'PATCH', body: JSON.stringify(body) }),
  bulkStatus: (runId: number, status: Review, ids?: string[]) =>
    req<{ changed: number }>(`/api/runs/${runId}/test-cases/status`, {
      method: 'POST', body: JSON.stringify({ status, ids: ids ?? null }),
    }),
  execute: (runId: number) => req<Run>(`/api/runs/${runId}/execute`, { method: 'POST' }),
  cancel: (runId: number) => req<{ outcome: 'cancelled' | 'cancelling'; run: Run }>(`/api/runs/${runId}/cancel`, { method: 'POST' }),
  sessions: () => req<AuthSession[]>('/api/sessions'),
  startSession: (body: { name: string; login_url: string; authorized: boolean }) =>
    req<AuthSession>('/api/sessions', { method: 'POST', body: JSON.stringify(body) }),
  saveSession: (id: string) => req<{ ok: boolean }>(`/api/sessions/${id}/save`, { method: 'POST' }),
  cancelSession: (id: string) => req<{ ok: boolean }>(`/api/sessions/${id}/cancel`, { method: 'POST' }),
  deleteSession: (id: string) => req<{ ok: boolean }>(`/api/sessions/${id}`, { method: 'DELETE' }),
  credentials: () => req<Credential[]>('/api/credentials'),
  createCredential: (body: { name: string; purpose: string; login_url?: string | null; authorized: boolean
    fields: CredentialFieldInput[] }) => req<Credential>('/api/credentials', { method: 'POST', body: JSON.stringify(body) }),
  updateCredential: (id: string, body: { name?: string; fields: CredentialFieldInput[] }) =>
    req<Credential>(`/api/credentials/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  deleteCredential: (id: string) => req<{ ok: boolean }>(`/api/credentials/${id}`, { method: 'DELETE' }),
  signIn: (id: string) => req<AuthSession>(`/api/credentials/${id}/sign-in`, { method: 'POST' }),
  connections: (runId: number) => req<ConnectionForm[]>(`/api/runs/${runId}/connections`),
  linkConnection: (runId: number, key: string, credential_id: string | null) =>
    req<{ added_cases: string[] }>(`/api/runs/${runId}/connections/${key}`, { method: 'POST', body: JSON.stringify({ credential_id }) }),
  schedules: () => req<Schedule[]>('/api/schedules'),
  createSchedule: (body: ScheduleInput) => req<Schedule>('/api/schedules', { method: 'POST', body: JSON.stringify(body) }),
  updateSchedule: (id: number, body: ScheduleInput) =>
    req<Schedule>(`/api/schedules/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  deleteSchedule: (id: number) => req<{ ok: boolean }>(`/api/schedules/${id}`, { method: 'DELETE' }),
  runSchedule: (id: number) => req<Schedule>(`/api/schedules/${id}/run`, { method: 'POST' }),
  rerun: (runId: number) => req<Run>(`/api/runs/${runId}/rerun`, { method: 'POST' }),
  monitor: () => req<MonitorStatus>('/api/monitor'),
  backups: () => req<Backup[]>('/api/backups'),
  createBackup: () => req<Backup>('/api/backups', { method: 'POST' }),
  script: (runId: number) => plain(`/api/runs/${runId}/script`),
  log: (runId: number) => plain(`/api/runs/${runId}/log`),
}

export const fileUrl = (runId: number, rel: string) => `/files/runs/${runId}/${rel}`
export const exportUrl = (runId: number) => `/api/runs/${runId}/export.xlsx`

export interface SheetScore {
  summary: { scenarios: number; likely_matched: number; missed: number; autotest_extra: number; coverage_pct: number
    mandatory_scenarios: number; mandatory_likely_matched: number; threshold: number; note: string }
  matched: { row: number; scenario: string; screen: string; priority: string; case_id: string; case: string; overlap: number }[]
  missed: { row: number; scenario: string; screen: string; priority: string }[]
}

const SHEET_HEADERS = { 'Content-Type': 'application/octet-stream' }

/** Score a run against an official test-case sheet. The file is read by the backend in memory and not stored. */
export const scoreSheet = (runId: number, file: File) =>
  req<SheetScore>(`/api/runs/${runId}/score`, { method: 'POST', headers: SHEET_HEADERS, body: file })

export async function downloadScoreReport(runId: number, file: File): Promise<void> {
  const res = await fetch(`/api/runs/${runId}/score.xlsx`, { method: 'POST', headers: SHEET_HEADERS, body: file })
  if (!res.ok) throw new Error(errorMessage(res.status, await res.text()))
  const url = URL.createObjectURL(await res.blob())
  const a = document.createElement('a')
  a.href = url
  a.download = `autotest-run-${runId}-vs-official-sheet.xlsx`
  a.click()
  URL.revokeObjectURL(url)
}

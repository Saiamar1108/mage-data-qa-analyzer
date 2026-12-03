export type Stage =
  | 'queued' | 'exploring' | 'generating' | 'awaiting_review' | 'building_scripts'
  | 'executing' | 'reporting' | 'completed' | 'failed'

export interface Locator { strategy: string; value: string; role?: string | null }

export interface Element {
  id: string; kind: string; label: string; input_type?: string | null; locator: Locator
  href?: string | null; target_screen_id?: string | null; required: boolean
  min_length?: number | null; max_length?: number | null; options: string[]
  destructive: boolean; sensitive: boolean
}

export interface Screen {
  id: string; url: string; path: string; title: string; status_code?: number | null
  name: string; purpose: string; screenshot?: string | null; headings: string[]
  elements: Element[]; error?: string | null
  kind: 'page' | 'state'; parent_id?: string | null; entry: string[]; trigger_label: string
}

export interface Step {
  action: string; element_id?: string | null; screen_id?: string | null
  value?: string | null; secret_env?: string | null
}

export type Review = 'pending' | 'approved' | 'rejected'

export interface TestCase {
  id: string; screen_id: string; title: string; category: string; priority: 'P' | ''
  steps: Step[]; expected_result: string; status: Review; source: string
}

export interface Result {
  test_case_id: string; outcome: 'passed' | 'failed' | 'skipped' | 'error'; duration_s: number
  message: string; screenshot?: string | null; console: string[]; page_errors: string[]
  trace?: string | null; attempts: number; flaky: boolean
  history: { attempt: number; outcome: string; message: string; screenshot?: string | null; trace?: string | null }[]
}

export interface Coverage {
  screen_id: string; screen: string; path: string; error?: string | null; tests: number
  mandatory: number; passed: number; failed: number; skipped: number
}

export interface Summary {
  total?: number; passed?: number; failed?: number; skipped?: number; error?: number
  pass_rate?: number; mandatory_failed?: number; screens_discovered?: number; screens_covered?: number
  coverage?: Coverage[]; generation_warnings?: string[]; exploration_warnings?: string[]
  flaky?: number; retried?: number; stable_pass_rate?: number
  generation_stats?: GenerationStats
}

export interface GenerationStats {
  proposed?: Record<string, number>; accepted?: Record<string, number>; rejected?: number
  valid_pct?: Record<string, number>; fallback_screens?: string[]
  gemini?: { calls: number; retries: number; failures: number; prompt_tokens: number; output_tokens: number
    latency_s: number; cost?: { usd: number | null; note?: string } } | null
}

export interface AuthSession {
  id: string; name: string; origin: string; login_url: string
  status: 'starting' | 'waiting_for_user' | 'saved' | 'cancelled' | 'failed'
  error?: string | null; created_at: string; saved_at?: string | null; cookie_count?: number | null
}

export interface Run {
  id: number; url: string; stage: Stage; message: string; error?: string | null; ai_mode: string
  max_screens: number; created_at: string; updated_at: string; busy?: boolean; summary?: Summary | null
  session_id?: string | null
}

export interface RunDetail extends Run { screens: Screen[]; test_cases: TestCase[]; results: Result[] }

export interface Health { ok: boolean; gemini_configured: boolean; gemini_model: string; max_screens: number }

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, { headers: { 'Content-Type': 'application/json' }, ...init })
  const text = await res.text()
  const body = text ? JSON.parse(text) : null
  if (!res.ok) {
    const detail = body?.detail
    const msg = typeof detail === 'string' ? detail
      : detail?.issues ? detail.issues.join('\n') : JSON.stringify(detail ?? body)
    throw new Error(msg)
  }
  return body as T
}

export const api = {
  health: () => req<Health>('/api/health'),
  runs: () => req<Run[]>('/api/runs'),
  run: (id: number) => req<RunDetail>(`/api/runs/${id}`),
  create: (body: { url: string; authorized: boolean; ai_mode: string; max_screens: number; session_id?: string }) =>
    req<Run>('/api/runs', { method: 'POST', body: JSON.stringify(body) }),
  updateCase: (runId: number, caseId: string, body: Partial<TestCase>) =>
    req<TestCase>(`/api/runs/${runId}/test-cases/${caseId}`, { method: 'PATCH', body: JSON.stringify(body) }),
  bulkStatus: (runId: number, status: Review, ids?: string[]) =>
    req<{ changed: number }>(`/api/runs/${runId}/test-cases/status`, {
      method: 'POST', body: JSON.stringify({ status, ids: ids ?? null }),
    }),
  execute: (runId: number) => req<Run>(`/api/runs/${runId}/execute`, { method: 'POST' }),
  sessions: () => req<AuthSession[]>('/api/sessions'),
  startSession: (body: { name: string; login_url: string; authorized: boolean }) =>
    req<AuthSession>('/api/sessions', { method: 'POST', body: JSON.stringify(body) }),
  saveSession: (id: string) => req<{ ok: boolean }>(`/api/sessions/${id}/save`, { method: 'POST' }),
  cancelSession: (id: string) => req<{ ok: boolean }>(`/api/sessions/${id}/cancel`, { method: 'POST' }),
  deleteSession: (id: string) => req<{ ok: boolean }>(`/api/sessions/${id}`, { method: 'DELETE' }),
  script: async (runId: number) => (await fetch(`/api/runs/${runId}/script`)).text(),
  log: async (runId: number) => (await fetch(`/api/runs/${runId}/log`)).text(),
}

export const fileUrl = (runId: number, rel: string) => `/files/runs/${runId}/${rel}`

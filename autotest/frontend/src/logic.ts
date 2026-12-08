/** Pure presentation logic, kept separate from components so it can be unit-tested. */
import type { Element, Result, Screen, Step } from './api'

/** Comma/newline separated path patterns -> trimmed list. Each must start with '/'. */
export function parsePaths(text: string): { paths: string[]; invalid: string[] } {
  const items = text.split(/[\n,]/).map((s) => s.trim()).filter(Boolean)
  return { paths: items.filter((p) => p.startsWith('/')), invalid: items.filter((p) => !p.startsWith('/')) }
}

/** Failed first, then blocked (not verified), skipped, passed. */
export const outcomeOrder = (r: Pick<Result, 'outcome'>) =>
  ({ failed: 0, error: 0, blocked: 1, skipped: 2, passed: 3 } as Record<string, number>)[r.outcome] ?? 4

export function describeStep(step: Step, els: Map<string, Element>, screens: Map<string, Screen>): string {
  const el = step.element_id ? els.get(step.element_id) : undefined
  const name = el ? `“${el.label}”` : step.element_id
  const sc = step.screen_id ? screens.get(step.screen_id) : undefined
  const val = step.secret_env ? `$${step.secret_env}` : `“${step.value ?? ''}”`
  switch (step.action) {
    case 'goto': {
      const setup = sc?.setup?.length ? ' after its setup action' : ''
      return `Open ${sc?.name || ''} (${sc?.path ?? step.screen_id})${setup}`
    }
    case 'click': return `Click ${name}${el?.writes ? ' (changes server state)' : ''}`
    case 'fill': return step.value === '' && !step.secret_env ? `Clear ${name}` : `Fill ${name} with ${val}`
    case 'select': return `Select ${val} in ${name}`
    case 'check': return `Check ${name}`
    case 'reload': return 'Reload the page'
    case 'expect_visible': return `Expect ${name} visible`
    case 'expect_hidden': return `Expect ${name} hidden`
    case 'expect_text': return `Expect text ${val}`
    case 'expect_no_text': return `Expect text ${val} to be absent`
    case 'expect_url': return `Expect to be on ${sc?.path ?? step.screen_id}`
    case 'expect_invalid': return `Expect ${name} to be invalid`
    case 'expect_valid': return `Expect ${name} to be valid`
    case 'expect_enabled': return `Expect ${name} enabled`
    case 'expect_disabled': return `Expect ${name} disabled`
    case 'expect_value': return `Expect ${name} to hold ${val}`
    case 'expect_number': {
      const v = step.value ?? ''
      return v.startsWith('=') ? `Expect the number in ${name} to be ${v.slice(1)}`
        : `Expect the number in ${name} to change by ${v} from the start of the case`
    }
    case 'expect_changed': return `Expect ${name} to change`
    case 'expect_accessible_name': return `Expect ${name} to expose an accessible name`
    case 'lifecycle': {
      const list = sc?.lifecycle?.list_path ?? 'the list'
      if (step.value === 'create') return `Add a record named autotest-… with the form, then expect it on ${list}`
      if (step.value === 'edit') return `Rename that record to autotest-edited-… in its row, then expect only the new name on ${list}`
      if (step.value === 'delete') return `Delete that record in its row, then expect it to be gone from ${list}`
      return `Lifecycle ${val}`
    }
    default: return step.action
  }
}

export function pct(n?: number | null) {
  return n == null ? 'n/a' : `${n}%`
}

// ---- routing (hash based: deep links and the back button work without a router dependency) ----
export type RunTab = 'explorer' | 'cases' | 'execution' | 'report' | 'logs'
export const RUN_TABS: RunTab[] = ['explorer', 'cases', 'execution', 'report', 'logs']
export type Route =
  | { page: 'overview' } | { page: 'new' } | { page: 'sessions' }
  | { page: 'run'; id: number; tab?: RunTab }

export function parseRoute(hash: string): Route {
  const parts = hash.replace(/^#\/?/, '').split('/').filter(Boolean)
  if (parts[0] === 'new') return { page: 'new' }
  if (parts[0] === 'sessions') return { page: 'sessions' }
  if (parts[0] === 'runs' && /^\d+$/.test(parts[1] ?? '')) {
    const tab = RUN_TABS.find((t) => t === parts[2])
    return { page: 'run', id: Number(parts[1]), tab }
  }
  return { page: 'overview' }
}

export function routeHref(r: Route): string {
  if (r.page === 'run') return `#/runs/${r.id}${r.tab ? `/${r.tab}` : ''}`
  return r.page === 'overview' ? '#/' : `#/${r.page}`
}

// ---- formatting ----
export function hostOf(url: string): string {
  try { return new URL(url).host } catch { return url }
}

/** "3m ago", "2h ago", "4d ago"; falls back to the date for older values. */
export function relativeTime(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return ''
  const t = Date.parse(iso)
  if (Number.isNaN(t)) return iso
  const s = Math.max(0, Math.round((now - t) / 1000))
  if (s < 45) return 'just now'
  if (s < 3600) return `${Math.round(s / 60)}m ago`
  if (s < 86400) return `${Math.round(s / 3600)}h ago`
  if (s < 86400 * 14) return `${Math.round(s / 86400)}d ago`
  return new Date(t).toLocaleDateString()
}

export function duration(seconds?: number | null): string {
  if (seconds == null) return '—'
  if (seconds < 60) return `${Math.round(seconds * 10) / 10}s`
  return `${Math.floor(seconds / 60)}m ${Math.round(seconds % 60)}s`
}

// ---- honest metrics ----
type SummaryLike = { total?: number; passed?: number; failed?: number; error?: number; blocked?: number; skipped?: number; generated_cases?: number } | null | undefined
type RunLike = { id: number; url: string; stage: string; updated_at: string; summary?: SummaryLike }

/** Outcome counts of one execution. Errors count as failures; blocked and skipped are never passes. */
export function outcomeCounts(s: SummaryLike) {
  const passed = s?.passed ?? 0, failed = (s?.failed ?? 0) + (s?.error ?? 0), blocked = s?.blocked ?? 0, skipped = s?.skipped ?? 0
  return { executed: s?.total ?? 0, passed, failed, blocked, skipped, verified: passed + failed }
}

/** The same counts computed directly from per-test results. */
export function countsFromResults(results: { outcome: string }[]) {
  const n = (o: string) => results.filter((r) => r.outcome === o).length
  return outcomeCounts({ total: results.length, passed: n('passed'), failed: n('failed'), error: n('error'), blocked: n('blocked'), skipped: n('skipped') })
}

/** Results recorded before AutoTest separated blocked (unverified) cases from passes. Not comparable with current runs. */
export const isLegacy = (s: SummaryLike) => (s?.total ?? 0) > 0 && s?.blocked === undefined

/** Approved cases that have no result in the latest execution. */
export function notRunCount(cases: { id: string; status: string }[], results: { test_case_id: string }[]) {
  const ran = new Set(results.map((r) => r.test_case_id))
  return cases.filter((c) => c.status === 'approved' && !ran.has(c.id)).length
}

export function originOf(url: string): string {
  try { return new URL(url).origin } catch { return url }
}

/** Health of one run for a status dot: from its own results, never from the pipeline stage alone. */
export function runHealth(r: RunLike): 'danger' | 'warning' | 'success' | 'info' | 'neutral' {
  if (r.stage === 'failed') return 'danger'
  if (r.stage === 'awaiting_review') return 'warning'
  if (r.stage !== 'completed') return 'info'
  const c = outcomeCounts(r.summary)
  if (!c.executed) return 'neutral'
  if (c.failed) return 'danger'
  if (c.blocked || c.skipped || isLegacy(r.summary)) return 'warning'
  return 'success'
}

export interface TargetStatus<R extends RunLike> { origin: string; latest: R; newer: R[]; ageDays: number }

/**
 * The most recent current-format execution for each target origin. Runs against different sites (or old AutoTest
 * versions) are never summed into one number; newer runs that have not executed yet are listed so stale results are visible.
 */
export function latestByTarget<R extends RunLike>(runs: R[], now = Date.now()): TargetStatus<R>[] {
  const byOrigin = new Map<string, R[]>()
  for (const r of runs) byOrigin.set(originOf(r.url), [...(byOrigin.get(originOf(r.url)) ?? []), r])
  const out: TargetStatus<R>[] = []
  for (const [origin, list] of byOrigin) {
    const sorted = [...list].sort((a, b) => b.id - a.id)
    const latest = sorted.find((r) => (r.summary?.total ?? 0) > 0 && !isLegacy(r.summary))
    if (!latest) continue
    out.push({ origin, latest, newer: sorted.filter((r) => r.id > latest.id), ageDays: Math.max(0, (now - Date.parse(latest.updated_at)) / 86400000) })
  }
  return out.sort((a, b) => b.latest.id - a.latest.id)
}

export function stageCounts(runs: { stage: string }[]) {
  const active = ['queued', 'exploring', 'generating', 'building_scripts', 'executing', 'reporting']
  return {
    runs: runs.length,
    completed: runs.filter((r) => r.stage === 'completed').length,
    awaitingReview: runs.filter((r) => r.stage === 'awaiting_review').length,
    failed: runs.filter((r) => r.stage === 'failed').length,
    active: runs.filter((r) => active.includes(r.stage)).length,
  }
}

/** The run's execution mode as a short label (older runs have only write_scope). */
export function writeModeLabel(options?: { write_scope?: string[]; write_mode?: string }): string {
  if (options?.write_mode === 'test_env') return 'Test environment (own autotest-… data)'
  if (options?.write_scope?.length) return `Approved writes: ${options.write_scope.join(', ')}`
  return 'Read-only'
}

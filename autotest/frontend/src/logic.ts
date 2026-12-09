/** Pure presentation logic, kept separate from components so it can be unit-tested. */
import type { CoverageGaps, Element, Infrastructure, Result, Screen, Step } from './api'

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
    case 'fill':
      if (step.value == null && !step.secret_env) return `Fill ${name}`  // manual cases: the tester picks the data
      return step.value === '' && !step.secret_env ? `Clear ${name}` : `Fill ${name} with ${val}`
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
      if (step.value === 'details') return `Open that record's page from the link in its row, then expect its current name there`
      const c = step.value?.startsWith('create:')
        ? sc?.lifecycle?.creations?.find(x => x.id === step.value!.slice(7)) : undefined
      if (c) {
        const label = (id: string) => sc?.elements.find(e => e.id === id)?.label || id
        const shown = (t: string) => t.replace('{name}', 'autotest-…')
        const what = c.kind === 'optional'
          ? `the optional fields filled (${Object.keys(c.overrides).map(label).join(', ')})`
          : c.kind === 'option' ? `${label(c.field_id!)} "${c.overrides[c.field_id!]}"`
          : `${label(c.field_id!)} ${c.overrides[c.field_id!] === 'check' ? 'ticked' : 'not ticked'}`
        const checks = [...c.row_shows.map(t => `its row shows "${shown(t)}"`),
          ...c.row_hides.map(t => `its row does not show "${shown(t)}"`)]
        return `Add a record named autotest-… with ${what}, then expect it on ${list}` +
          (checks.length ? `; ${checks.join('; ')}` : '')
      }
      const v = step.value?.startsWith('reject:')
        ? sc?.lifecycle?.validation?.find(x => x.id === step.value!.slice(7)) : undefined
      if (v) {
        const field = sc?.elements.find(e => e.id === v.field_id)?.label || v.field_id
        const what = {
          duplicate: `a second record with the same ${field}`, too_long: `a ${field} that is too long`,
          bad_format: `a ${field} that is not a valid ${v.format ?? 'value'}`, empty: `an empty ${field}`,
          special: `a ${field} of special characters only`,
        }[v.kind]
        const msg = (v.message ?? '').replace('{name}', 'autotest-…')
        return `Save the form with ${what}, then expect "${msg}" and ` +
          (v.kind === 'duplicate' ? `the first record still shown once on ${list}` : `no new record on ${list}`)
      }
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
  | { page: 'overview' } | { page: 'new' } | { page: 'sessions' } | { page: 'schedules' } | { page: 'monitor' }
  | { page: 'run'; id: number; tab?: RunTab }

export function parseRoute(hash: string): Route {
  const parts = hash.replace(/^#\/?/, '').split('/').filter(Boolean)
  if (parts[0] === 'new') return { page: 'new' }
  if (parts[0] === 'sessions') return { page: 'sessions' }
  if (parts[0] === 'schedules') return { page: 'schedules' }
  if (parts[0] === 'monitor') return { page: 'monitor' }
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
export function notRunCount(cases: { id: string; status: string; automation?: string }[], results: { test_case_id: string }[]) {
  const ran = new Set(results.map((r) => r.test_case_id))  // manual cases are never run: they are not "not run"
  return cases.filter((c) => c.status === 'approved' && c.automation !== 'manual' && !ran.has(c.id)).length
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

export const STOP_REASONS: Record<string, string> = {
  screen_limit: 'the screen limit was reached', time_limit: 'the exploration time limit was reached',
  bot_challenge: 'the site showed a bot-protection challenge',
}

/** Rows for "Not explored": what exploring left out, by cause, with examples. Empty kinds are dropped. */
export function gapRows(g?: CoverageGaps | null): { what: string; total: number; examples: string[] }[] {
  if (!g) return []
  const row = <T,>(what: string, list: { total: number; items: T[] } | undefined, fmt: (x: T) => string) =>
    ({ what, total: list?.total ?? 0, examples: (list?.items ?? []).map(fmt) })
  const s = (x: string) => x
  return [
    row('Pages found but never opened (limit reached)', g.unvisited_pages, s),
    row('Search pages never opened (limit reached)', g.unvisited_searches, s),
    row('Filter/sort results never opened', g.unexplored_filters, s),
    row('Pages whose menus/tabs/controls were not tried', g.unprobed_controls, (x) => `${x.path} (${x.controls} control${x.controls === 1 ? '' : 's'})`),
    row('Controls whose try failed to run (not tested)', g.failed_probes, (x) => `${x.path} (${x.controls}: ${x.examples.join(', ')}; ${x.reason})`),
    row('Links deeper than the depth limit', g.too_deep, s),
    row('Pages with more controls than were tried', g.trigger_capped, (x) => `${x.path} (${x.tried} of ${x.controls})`),
    row('Pages with more elements than the per-page limit', g.element_capped, (x) => `${x.path} (first ${x.limit} kept)`),
    row('Controls with no unique, stable locator (never guessed)', g.no_locator, (x) => `${x.path} (${x.controls}: ${x.examples.join(', ')})`),
    row('Repeated controls represented by the first rows/items (rest not tried)', g.sampled, (x) => `${x.path} (${x.examples.join(', ')})`),
    row('Embedded frames from another site (never entered)', g.foreign_frames, (x) => `${x.host} (on ${x.path})`),
    row('Upload fields for file types AutoTest has no sample of', g.no_sample, (x) => `${x.field} (accepts ${x.accept})`),
    row('Further pages of an already-tested template', g.template_skipped, (x) => `${x.template}* (${x.skipped} skipped, e.g. ${x.examples.join(', ')})`),
    row('Links never followed for safety (logout, delete, payment…)', g.unsafe_links, (x) => (x.label ? `${x.path} (${x.label})` : x.path)),
    row('Pages that redirected to the login page', g.login_redirects, s),
    row('Pages that redirected to another site', g.off_origin, s),
    row('Opened menus / form steps whose new controls were not tried', g.deeper_states, (x) => `${x.path} after '${x.after}' (${x.controls} control${x.controls === 1 ? '' : 's'}: ${x.reason})`),
  ].filter((r) => r.total > 0)
}

/** Worst infrastructure result: failed > warning > ok. API endpoints with server errors count as warnings. */
export function infraHealth(i?: Infrastructure | null): 'danger' | 'warning' | 'success' | 'neutral' {
  if (!i?.checks?.length) return 'neutral'
  if (i.checks.some((c) => c.status === 'failed')) return 'danger'
  if (i.checks.some((c) => c.status === 'warning') || (i.apis?.with_errors ?? 0) > 0 || (i.apis?.slow ?? 0) > 0) return 'warning'
  return 'success'
}

/** Bytes as "12.3 MB". */
export function formatBytes(n: number | null | undefined): string {
  if (n == null) return '—'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let v = n, i = 0
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i += 1 }
  return `${i === 0 ? v : v.toFixed(1)} ${units[i]}`
}

/** "in 3h", "in 2d"; for times in the future. */
export function untilTime(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return ''
  const s = Math.round((new Date(iso).getTime() - now) / 1000)
  if (s <= 0) return 'due now'
  if (s < 3600) return `in ${Math.max(1, Math.round(s / 60))}m`
  if (s < 86400) return `in ${Math.round(s / 3600)}h`
  return `in ${Math.round(s / 86400)}d`
}

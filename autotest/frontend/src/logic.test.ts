import { describe, expect, it } from 'vitest'
import { errorMessage } from './api'
import type { Element, Screen } from './api'
import { describeStep, duration, hostOf, outcomeOrder, parsePaths, parseRoute, pct, relativeTime, routeHref, countsFromResults, isLegacy, latestByTarget, notRunCount, runHealth } from './logic'

const el = (id: string, label: string, extra: Partial<Element> = {}): Element => ({
  id, kind: 'button', label, locator: { strategy: 'role', value: label }, required: false, options: [],
  destructive: false, sensitive: false, ...extra,
})
const screen = (id: string, path: string, extra: Partial<Screen> = {}): Screen => ({
  id, url: `http://h${path}`, path, title: '', name: '', purpose: '', headings: [], elements: [],
  kind: 'page', entry: [], trigger_label: '', ...extra,
})

describe('parsePaths', () => {
  it('splits, trims and separates invalid entries', () => {
    expect(parsePaths(' /cart/*, /api/cart/*\n checkout ')).toEqual({ paths: ['/cart/*', '/api/cart/*'], invalid: ['checkout'] })
    expect(parsePaths('')).toEqual({ paths: [], invalid: [] })
  })
})

describe('outcomeOrder', () => {
  it('lists failures first and never ranks blocked with passed', () => {
    const sorted = (['passed', 'blocked', 'skipped', 'failed'] as const).map((outcome) => ({ outcome }))
      .sort((a, b) => outcomeOrder(a) - outcomeOrder(b)).map((r) => r.outcome)
    expect(sorted).toEqual(['failed', 'blocked', 'skipped', 'passed'])
  })
})

describe('describeStep', () => {
  const els = new Map([['S02-E03', el('S02-E03', 'Add to Cart', { writes: true })], ['S02-E01', el('S02-E01', 'Cart (0)')]])
  const screens = new Map([['S02', screen('S02', '/p/1')], ['S05', screen('S05', '/cart', { setup: [{ screen_id: 'S02', element_id: 'S02-E03' }] })]])
  it('marks state-changing clicks and explains count checks', () => {
    expect(describeStep({ action: 'click', element_id: 'S02-E03' }, els, screens)).toContain('changes server state')
    expect(describeStep({ action: 'expect_number', element_id: 'S02-E01', value: '+1' }, els, screens))
      .toBe('Expect the number in “Cart (0)” to change by +1 from the start of the case')
    expect(describeStep({ action: 'expect_number', element_id: 'S02-E01', value: '=0' }, els, screens)).toContain('to be 0')
  })
  it('mentions setup for write-state screens and hides secrets', () => {
    expect(describeStep({ action: 'goto', screen_id: 'S05' }, els, screens)).toContain('after its setup action')
    expect(describeStep({ action: 'fill', element_id: 'S02-E01', secret_env: 'AUTOTEST_PASSWORD' }, els, screens))
      .toContain('$AUTOTEST_PASSWORD')
  })
})

describe('errorMessage', () => {
  it('handles plain, validation, issue lists and non-JSON bodies', () => {
    expect(errorMessage(400, JSON.stringify({ detail: 'Write scope is invalid' }))).toBe('Write scope is invalid')
    expect(errorMessage(422, JSON.stringify({ detail: [{ loc: ['body', 'url'], msg: 'too short' }] }))).toBe('url: too short')
    expect(errorMessage(422, JSON.stringify({ detail: { issues: ['a', 'b'] } }))).toBe('a\nb')
    expect(errorMessage(502, '<html>Bad gateway</html>')).toContain('HTTP 502')
    // current backend format
    expect(errorMessage(404, JSON.stringify({ error: { code: 'not_found', message: 'Run not found', request_id: 'x' } }))).toBe('Run not found')
    expect(errorMessage(422, JSON.stringify({ error: { message: 'm', details: { issues: ['a', 'b'] } } }))).toBe('a\nb')
    expect(errorMessage(422, JSON.stringify({ error: { message: 'm', details: { fields: [{ field: 'url', message: 'too short' }] } } }))).toBe('url: too short')
  })
})

describe('pct', () => {
  it('shows n/a for missing values', () => {
    expect(pct(null)).toBe('n/a')
    expect(pct(97.5)).toBe('97.5%')
  })
})

describe('routes', () => {
  it('parses and builds deep links, falling back to the overview', () => {
    expect(parseRoute('#/runs/9/cases')).toEqual({ page: 'run', id: 9, tab: 'cases' })
    expect(parseRoute('#/runs/9/bogus')).toEqual({ page: 'run', id: 9, tab: undefined })
    expect(parseRoute('#/new')).toEqual({ page: 'new' })
    expect(parseRoute('#/runs/abc')).toEqual({ page: 'overview' })
    expect(parseRoute('')).toEqual({ page: 'overview' })
    expect(routeHref({ page: 'run', id: 3, tab: 'report' })).toBe('#/runs/3/report')
    expect(parseRoute(routeHref({ page: 'sessions' }))).toEqual({ page: 'sessions' })
  })
})

describe('formatting', () => {
  it('formats hosts, relative times and durations', () => {
    expect(hostOf('https://shop.test:8443/a?b')).toBe('shop.test:8443')
    expect(hostOf('not a url')).toBe('not a url')
    const now = Date.parse('2026-12-07T12:00:00Z')
    expect(relativeTime('2026-12-07T11:59:50Z', now)).toBe('just now')
    expect(relativeTime('2026-12-07T11:30:00Z', now)).toBe('30m ago')
    expect(relativeTime('2026-12-05T12:00:00Z', now)).toBe('2d ago')
    expect(duration(82.1)).toBe('1m 22s')
    expect(duration(9.44)).toBe('9.4s')
    expect(duration(undefined)).toBe('—')
  })
})

describe('honest metrics', () => {
  const run = (id: number, url: string, summary: Record<string, number> | null, stage = 'completed', updated_at = '2026-12-07T08:00:00Z') =>
    ({ id, url, stage, updated_at, summary })

  it('keeps only the latest current-format execution per target and never sums across sites', () => {
    const t = latestByTarget([
      run(1, 'http://a.test/x', { total: 40, passed: 39, failed: 1, error: 0, skipped: 0 }),          // legacy: no blocked key
      run(2, 'http://a.test/', { total: 10, passed: 6, failed: 1, error: 1, blocked: 2, skipped: 0 }),
      run(3, 'http://b.test/', { total: 5, passed: 5, failed: 0, error: 0, blocked: 0, skipped: 0 }),
      run(4, 'http://a.test/', null, 'awaiting_review'),
    ], Date.parse('2026-12-08T08:00:00Z'))
    expect(t.map((x) => [x.origin, x.latest.id])).toEqual([['http://b.test', 3], ['http://a.test', 2]])
    expect(t[1].newer.map((r) => r.id)).toEqual([4])
    expect(Math.round(t[1].ageDays)).toBe(1)
  })

  it('flags legacy summaries and computes counts from results', () => {
    expect(isLegacy({ total: 40, passed: 40 })).toBe(true)
    expect(isLegacy({ total: 40, passed: 40, blocked: 0 })).toBe(false)
    expect(isLegacy(null)).toBe(false)
    const c = countsFromResults([{ outcome: 'passed' }, { outcome: 'error' }, { outcome: 'failed' }, { outcome: 'blocked' }, { outcome: 'skipped' }])
    expect(c).toEqual({ executed: 5, passed: 1, failed: 2, blocked: 1, skipped: 1, verified: 3 })
    expect(notRunCount([{ id: 'TC-1', status: 'approved' }, { id: 'TC-2', status: 'approved' }, { id: 'TC-3', status: 'rejected' }], [{ test_case_id: 'TC-1' }])).toBe(1)
  })

  it('derives run health from results, not from the pipeline finishing', () => {
    const base = { total: 4, passed: 4, failed: 0, error: 0, blocked: 0, skipped: 0 }
    expect(runHealth(run(1, 'http://a.test', base))).toBe('success')
    expect(runHealth(run(1, 'http://a.test', { ...base, passed: 3, failed: 1 }))).toBe('danger')
    expect(runHealth(run(1, 'http://a.test', { ...base, passed: 3, blocked: 1 }))).toBe('warning')
    expect(runHealth(run(1, 'http://a.test', { total: 4, passed: 4 }))).toBe('warning')  // legacy
    expect(runHealth(run(1, 'http://a.test', null))).toBe('neutral')
    expect(runHealth(run(1, 'http://a.test', null, 'failed'))).toBe('danger')
  })
})

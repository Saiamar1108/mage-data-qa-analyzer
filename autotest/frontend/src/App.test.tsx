import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from './App'
import { ResultCard } from './pages/run/Execution'
import type { Result } from './api'

afterEach(() => { cleanup(); vi.restoreAllMocks(); window.location.hash = '' })

function mockFetch(routes: Record<string, unknown>, calls: { url: string; body?: unknown }[] = []) {
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, body: init?.body ? JSON.parse(String(init.body)) : undefined })
    const method = init?.method ?? 'GET'
    const key = [`${method} ${url}`, url].find((k) => k in routes)
    if (!key) return new Response('not found', { status: 404 })
    const value = routes[key]
    if (value instanceof Response) return value
    return new Response(JSON.stringify(value), { status: 200 })
  }))
}

const health = { gemini_configured: false, gemini_model: 'x', max_screens: 15 }
const backend = { '/api/config': health, '/api/runs': [], '/api/sessions': [] }

describe('ResultCard', () => {
  it('labels blocked results as not verified', () => {
    const r: Result = {
      test_case_id: 'TC-007', outcome: 'blocked', duration_s: 0, message: 'Not run: needs approved write mode',
      console: [], page_errors: [], attempts: 0, flaky: false, history: [], failure_kind: 'blocked',
      log_events: [{ category: 'blocked', message: 'POST x/cart/add.js blocked', count: 2 }], log_summary: { blocked: 2 },
    }
    render(<ResultCard runId={1} r={r} />)
    expect(screen.getByText('blocked · not verified')).toBeTruthy()
    expect(screen.getByText(/Browser logs: blocked 2/)).toBeTruthy()
  })
})

describe('New run form', () => {
  it('sends the approved write scope only in approved write mode', async () => {
    const calls: { url: string; body?: unknown }[] = []
    mockFetch(backend, calls)
    window.location.hash = '#/new'
    render(<App />)
    await waitFor(() => expect(calls.some((c) => c.url === '/api/config')).toBe(true))
    fireEvent.click(screen.getByLabelText(/Approved writes/))
    fireEvent.change(screen.getByLabelText('Write scope'), { target: { value: 'checkout' } })
    fireEvent.click(screen.getByText('Start exploration'))
    expect(await screen.findByText(/path patterns starting with \//)).toBeTruthy()  // client-side validation
    expect(calls.some((c) => c.url === '/api/runs' && c.body)).toBe(false)

    fireEvent.change(screen.getByLabelText('Write scope'), { target: { value: '/cart/*' } })
    fireEvent.click(screen.getByText('Start exploration'))
    await waitFor(() => expect(calls.some((c) => c.url === '/api/runs' && c.body)).toBe(true))
    const post = calls.find((c) => c.url === '/api/runs' && c.body)!.body as { write_scope: string[] }
    expect(post.write_scope).toEqual(['/cart/*'])
  })

  it('test-environment mode needs the explicit confirmation and sends no write scope', async () => {
    const calls: { url: string; body?: unknown }[] = []
    mockFetch(backend, calls)
    window.location.hash = '#/new'
    render(<App />)
    await waitFor(() => expect(calls.some((c) => c.url === '/api/config')).toBe(true))
    fireEvent.click(screen.getByLabelText(/Test environment: add, edit, delete own test data/))
    fireEvent.click(screen.getByText('Start exploration'))
    expect(await screen.findByText(/confirm that this site is a test environment/)).toBeTruthy()
    expect(calls.some((c) => c.url === '/api/runs' && c.body)).toBe(false)

    fireEvent.click(screen.getByLabelText(/This site is a test environment/))
    fireEvent.click(screen.getByText('Start exploration'))
    await waitFor(() => expect(calls.some((c) => c.url === '/api/runs' && c.body)).toBe(true))
    const post = calls.find((c) => c.url === '/api/runs' && c.body)!.body as Record<string, unknown>
    expect(post).toMatchObject({ write_mode: 'test_env', test_env_confirmed: true, write_scope: [] })
  })

  it('shows backend validation errors instead of failing silently', async () => {
    mockFetch({
      ...backend,
      'POST /api/runs': new Response(JSON.stringify({ error: { code: 'bad_request', message: 'Production-labelled hosts are blocked.', request_id: 'r1' } }), { status: 400 }),
    })
    window.location.hash = '#/new'
    render(<App />)
    fireEvent.click(await screen.findByText('Start exploration'))
    expect(await screen.findByText('Production-labelled hosts are blocked.')).toBeTruthy()
  })
})

describe('Run queue state', () => {
  it('shows the running job and cancels it', async () => {
    const calls: { url: string; body?: unknown }[] = []
    const run = { id: 7, url: 'http://127.0.0.1:8100/', stage: 'exploring', message: 'Exploring', ai_mode: 'heuristic',
      max_screens: 5, created_at: '2026-12-07T10:00:00+00:00', updated_at: '2026-12-07T10:00:00+00:00', busy: true,
      job: { id: 3, kind: 'discover', state: 'running', cancel_requested: 0 }, screens: [], test_cases: [], results: [] }
    mockFetch({ ...backend, '/api/runs/7': run,
      'POST /api/runs/7/cancel': { outcome: 'cancelling', run: { ...run, job: { ...run.job, cancel_requested: 1 } } } }, calls)
    window.location.hash = '#/runs/7'
    render(<App />)
    fireEvent.click(await screen.findByText('Cancel', { selector: 'button' }))
    await waitFor(() => expect(calls.some((c) => c.url === '/api/runs/7/cancel')).toBe(true))
    expect(await screen.findByText('Cancelling…')).toBeTruthy()
  })
})

describe('Manual cases', () => {
  it('are marked, explained and left out of what runs', async () => {
    const step = (action: string, extra: Record<string, string> = {}) => ({ action, ...extra })
    const base = { category: 'functional', priority: '', source: 'heuristic', status: 'approved', screen_id: 'S01' }
    const run = { id: 8, url: 'http://127.0.0.1:8100/admin/projects.html', stage: 'awaiting_review', message: '',
      ai_mode: 'heuristic', max_screens: 4, created_at: '2026-12-08T10:00:00+00:00', updated_at: '2026-12-08T10:00:00+00:00',
      busy: false, job: null, options: { write_mode: 'read_only' }, connections: [], results: [],
      screens: [{ id: 'S01', url: 'http://127.0.0.1:8100/admin/projects.html', path: '/admin/projects.html', name: 'Projects',
        elements: [{ id: 'S01-E01', kind: 'link', label: 'Home', locator: { strategy: 'role', value: 'Home' } },
          { id: 'S01-E02', kind: 'button', label: 'Run nightly cleanup', writes: true, locator: { strategy: 'role', value: 'Run' } }] }],
      test_cases: [
        { ...base, id: 'TC-001', title: 'Home link opens the home page', expected_result: 'The home page opens',
          steps: [step('goto', { screen_id: 'S01' }), step('click', { element_id: 'S01-E01' })], automation: 'automated' },
        { ...base, id: 'TC-002', title: "Projects: start the job 'Run nightly cleanup'", requires_writes: true,
          expected_result: 'Not observed by AutoTest (not run: starts a job or bulk action).',
          steps: [step('goto', { screen_id: 'S01' }), step('click', { element_id: 'S01-E02' })],
          automation: 'manual', manual_reason: 'Starts a job or bulk action: AutoTest never starts jobs.',
          verification_level: 'manual' }] }
    mockFetch({ ...backend, '/api/runs/8': run })
    window.location.hash = '#/runs/8/cases'
    render(<App />)
    expect(await screen.findByText('manual · not automated')).toBeTruthy()
    expect(screen.getByText('Generate scripts & run 1 tests')).toBeTruthy()  // the manual case is not run
    expect(screen.getByText(/1 manual \(listed, not run\)/)).toBeTruthy()
    expect(screen.queryByText(/1 case changes server state/)).toBeNull()  // a manual case is not a blocked write
    fireEvent.click(screen.getByText("Projects: start the job 'Run nightly cleanup'"))
    expect(await screen.findByText('Starts a job or bulk action: AutoTest never starts jobs.')).toBeTruthy()
  })
})

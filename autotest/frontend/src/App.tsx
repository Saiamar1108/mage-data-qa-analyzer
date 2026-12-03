import { useCallback, useEffect, useMemo, useState } from 'react'
import { api, fileUrl } from './api'
import type { Element, Health, Result, Review, Run, RunDetail, Screen, Stage, Step, TestCase } from './api'
import { SessionsView, useSessions } from './Sessions'

const ACTIVE: Stage[] = ['queued', 'exploring', 'generating', 'building_scripts', 'executing', 'reporting']
const FLOW: { stage: Stage[]; label: string }[] = [
  { stage: ['queued', 'exploring'], label: 'Explore' },
  { stage: ['generating'], label: 'Generate' },
  { stage: ['awaiting_review'], label: 'Review' },
  { stage: ['building_scripts'], label: 'Scripts' },
  { stage: ['executing'], label: 'Execute' },
  { stage: ['reporting', 'completed'], label: 'Report' },
]

export default function App() {
  const [health, setHealth] = useState<Health | null>(null)
  const [runs, setRuns] = useState<Run[]>([])
  const [selected, setSelected] = useState<number | 'sessions' | null>(null)
  const [backendDown, setBackendDown] = useState(false)

  const refreshRuns = useCallback(() => {
    api.runs().then((r) => { setRuns(r); setBackendDown(false) }).catch(() => setBackendDown(true))
  }, [])

  useEffect(() => {
    api.health().then(setHealth).catch(() => setBackendDown(true))
    refreshRuns()
  }, [refreshRuns])

  return (
    <div className="layout">
      <aside>
        <h1>AutoTest</h1>
        <p className="muted small">AI website testing prototype</p>
        <button className="primary wide" onClick={() => setSelected(null)}>+ New run</button>
        <button className={`wide side ${selected === 'sessions' ? 'on' : ''}`} onClick={() => setSelected('sessions')}>🔐 Login sessions</button>
        <ul className="runs">
          {runs.map((r) => (
            <li key={r.id} className={r.id === selected ? 'active' : ''} onClick={() => setSelected(r.id)}>
              <div><b>#{r.id}</b> <StageBadge stage={r.stage} /></div>
              <div className="small ellipsis">{r.url}</div>
            </li>
          ))}
        </ul>
      </aside>
      <main>
        {backendDown && <div className="alert error">Backend not reachable on :8000. Start it with <code>uvicorn app.main:app</code>.</div>}
        {selected === 'sessions' ? <SessionsView />
          : selected === null
            ? <NewRun health={health} onCreated={(id) => { refreshRuns(); setSelected(id) }} />
            : <RunView runId={selected} onChange={refreshRuns} />}
      </main>
    </div>
  )
}

function StageBadge({ stage }: { stage: Stage }) {
  return <span className={`badge stage-${stage}`}>{stage.replace('_', ' ')}</span>
}

function NewRun({ health, onCreated }: { health: Health | null; onCreated: (id: number) => void }) {
  const [url, setUrl] = useState('http://127.0.0.1:8100/index.html')
  const [authorized, setAuthorized] = useState(false)
  const [mode, setMode] = useState('heuristic')
  const [maxScreens, setMaxScreens] = useState(12)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [sessionId, setSessionId] = useState('')
  const { sessions } = useSessions()
  let origin = ''
  try { origin = new URL(url).origin } catch { /* still typing */ }
  const usable = sessions.filter((s) => s.status === 'saved' && s.origin === origin)

  useEffect(() => { if (health?.gemini_configured) setMode('gemini') }, [health])

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setBusy(true); setError('')
    try {
      const chosen = usable.some((s) => s.id === sessionId) ? sessionId : undefined
      const run = await api.create({ url, authorized, ai_mode: mode, max_screens: maxScreens, session_id: chosen })
      onCreated(run.id)
    } catch (err) { setError((err as Error).message) } finally { setBusy(false) }
  }

  return (
    <form className="card new-run" onSubmit={submit}>
      <h2>Test a website</h2>
      <p className="muted">Enter a URL. AutoTest explores it read-only, proposes test cases for your review, then runs the approved ones in headless Chromium.</p>
      <label>Website URL<input value={url} onChange={(e) => setUrl(e.target.value)} required /></label>
      <div className="row">
        <label>Test design
          <select value={mode} onChange={(e) => setMode(e.target.value)}>
            <option value="gemini" disabled={!health?.gemini_configured}>Gemini ({health?.gemini_model ?? 'not configured'})</option>
            <option value="heuristic">Rule-based (offline)</option>
          </select>
        </label>
        <label>Max screens
          <input type="number" min={1} max={health?.max_screens ?? 15} value={maxScreens}
            onChange={(e) => setMaxScreens(Number(e.target.value))} />
        </label>
      </div>
      <label>Login session
        <select value={usable.some((s) => s.id === sessionId) ? sessionId : ''} onChange={(e) => setSessionId(e.target.value)}>
          <option value="">None (public pages only)</option>
          {usable.map((s) => <option key={s.id} value={s.id}>{s.name} (saved {s.saved_at})</option>)}
        </select>
        <span className="small muted">{usable.length ? 'Reused for exploration and test runs.' : `No saved session for ${origin || 'this origin'}. Create one under Login sessions.`}</span>
      </label>
      <label className="check">
        <input type="checkbox" checked={authorized} onChange={(e) => setAuthorized(e.target.checked)} />
        I am authorized to test this website, and it is a staging or test environment (needed for non-local hosts).
      </label>
      {error && <div className="alert error">{error}</div>}
      <button className="primary" disabled={busy}>{busy ? 'Starting…' : 'Start exploration'}</button>
      <p className="muted small">Safety: production-labelled hosts are refused; exploration never clicks or submits;
        delete/payment/logout controls are never used; credentials come only from AUTOTEST_* environment variables.</p>
    </form>
  )
}

function RunView({ runId, onChange }: { runId: number; onChange: () => void }) {
  const [run, setRun] = useState<RunDetail | null>(null)
  const [tab, setTab] = useState<'screens' | 'cases' | 'results' | 'script'>('cases')
  const [error, setError] = useState('')

  const load = useCallback(() => api.run(runId).then(setRun).catch((e) => setError(e.message)), [runId])

  useEffect(() => { setRun(null); setError(''); load() }, [load])
  useEffect(() => {
    if (!run) return
    const active = ACTIVE.includes(run.stage) || run.busy
    if (!active) return
    const t = setTimeout(() => { load(); onChange() }, 1500)
    return () => clearTimeout(t)
  }, [run, load, onChange])
  useEffect(() => { if (run?.stage === 'completed') setTab('results') }, [run?.stage])

  if (!run) return <div className="muted">{error || 'Loading…'}</div>
  const active = ACTIVE.includes(run.stage) || !!run.busy

  return (
    <div>
      <div className="run-header">
        <div>
          <h2>Run #{run.id} <StageBadge stage={run.stage} /></h2>
          <div className="muted small">{run.url} · {run.ai_mode} · up to {run.max_screens} screens{run.session_id ? ' · 🔐 logged-in session' : ''}</div>
        </div>
        <Stepper stage={run.stage} />
      </div>
      <div className={`alert ${run.stage === 'failed' ? 'error' : 'info'}`}>
        {active && <span className="spinner" />} {run.error || run.message || 'Waiting…'}
      </div>
      <nav className="tabs">
        <button className={tab === 'screens' ? 'on' : ''} onClick={() => setTab('screens')}>Screens ({run.screens.length})</button>
        <button className={tab === 'cases' ? 'on' : ''} onClick={() => setTab('cases')}>Test cases ({run.test_cases.length})</button>
        <button className={tab === 'results' ? 'on' : ''} onClick={() => setTab('results')}>Results & report</button>
        <button className={tab === 'script' ? 'on' : ''} onClick={() => setTab('script')}>Script & logs</button>
      </nav>
      {tab === 'screens' && <Screens run={run} />}
      {tab === 'cases' && <Cases run={run} reload={load} disabled={active} />}
      {tab === 'results' && <Results run={run} />}
      {tab === 'script' && <ScriptView run={run} />}
    </div>
  )
}

function Stepper({ stage }: { stage: Stage }) {
  const idx = FLOW.findIndex((f) => f.stage.includes(stage))
  return (
    <ol className="stepper">
      {FLOW.map((f, i) => (
        <li key={f.label} className={stage === 'completed' || i < idx ? 'done' : i === idx ? 'current' : ''}>{f.label}</li>
      ))}
    </ol>
  )
}

function Screens({ run }: { run: RunDetail }) {
  const [open, setOpen] = useState<string | null>(null)
  if (!run.screens.length) return <p className="muted">No screens discovered yet.</p>
  return (
    <div className="grid">
      {run.screens.map((s) => (
        <div key={s.id} className={`card screen ${s.error ? 'bad' : ''}`}>
          {s.screenshot && <a href={fileUrl(run.id, `screens/${s.screenshot}`)} target="_blank">
            <img src={fileUrl(run.id, `screens/${s.screenshot}`)} alt={s.name} /></a>}
          <div><b>{s.id}</b> {s.name || s.title} {s.kind === 'state' && <span className="badge">UI state</span>}</div>
          <div className="small muted">{s.path} {s.error && <span className="badge stage-failed">{s.error}</span>}
            {s.kind === 'state' && <> · click “{s.trigger_label}” on {s.parent_id}</>}</div>
          {s.purpose && <div className="small">{s.purpose}</div>}
          <button className="link" onClick={() => setOpen(open === s.id ? null : s.id)}>
            {s.elements.length} elements {open === s.id ? '▲' : '▼'}</button>
          {open === s.id && (
            <table className="small">
              <tbody>{s.elements.map((e) => (
                <tr key={e.id}><td>{e.id}</td><td>{e.kind}</td><td>{e.label}</td>
                  <td>{e.destructive && <span className="badge stage-failed">destructive</span>}
                    {e.sensitive && <span className="badge stage-executing">sensitive</span>}
                    {e.required && <span className="badge">required</span>}</td></tr>
              ))}</tbody>
            </table>
          )}
        </div>
      ))}
    </div>
  )
}

function describe(step: Step, els: Map<string, Element>, screens: Map<string, Screen>) {
  const el = step.element_id ? els.get(step.element_id) : undefined
  const name = el ? `“${el.label}”` : step.element_id
  const sc = step.screen_id ? screens.get(step.screen_id) : undefined
  const val = step.secret_env ? `$${step.secret_env}` : `“${step.value ?? ''}”`
  switch (step.action) {
    case 'goto': return `Open ${sc?.name || ''} (${sc?.path ?? step.screen_id})`
    case 'click': return `Click ${name}`
    case 'fill': return step.value === '' && !step.secret_env ? `Clear ${name}` : `Fill ${name} with ${val}`
    case 'select': return `Select ${val} in ${name}`
    case 'check': return `Check ${name}`
    case 'expect_visible': return `Expect ${name} visible`
    case 'expect_text': return `Expect text ${val}`
    case 'expect_url': return `Expect to be on ${sc?.path ?? step.screen_id}`
    case 'expect_invalid': return `Expect ${name} to be invalid`
    case 'expect_valid': return `Expect ${name} to be valid`
    default: return step.action
  }
}

function Cases({ run, reload, disabled }: { run: RunDetail; reload: () => void; disabled: boolean }) {
  const [screen, setScreen] = useState('all')
  const [editing, setEditing] = useState<string | null>(null)
  const [error, setError] = useState('')
  const els = useMemo(() => new Map(run.screens.flatMap((s) => s.elements.map((e) => [e.id, e] as const))), [run.screens])
  const screens = useMemo(() => new Map(run.screens.map((s) => [s.id, s] as const)), [run.screens])
  const results = useMemo(() => new Map(run.results.map((r) => [r.test_case_id, r] as const)), [run.results])
  const cases = run.test_cases.filter((c) => screen === 'all' || c.screen_id === screen)
  const approved = run.test_cases.filter((c) => c.status === 'approved').length
  const canEdit = !disabled && ['awaiting_review', 'completed', 'failed'].includes(run.stage)

  const act = async (fn: () => Promise<unknown>) => {
    setError('')
    try { await fn(); reload() } catch (e) { setError((e as Error).message) }
  }
  const setStatus = (status: Review, ids?: string[]) => act(() => api.bulkStatus(run.id, status, ids))

  if (!run.test_cases.length) return <p className="muted">Test cases appear after exploration and generation.</p>
  return (
    <div>
      <div className="toolbar">
        <select value={screen} onChange={(e) => setScreen(e.target.value)}>
          <option value="all">All screens</option>
          {run.screens.map((s) => <option key={s.id} value={s.id}>{s.id} {s.name}</option>)}
        </select>
        <button disabled={!canEdit} onClick={() => setStatus('approved')}>Approve all</button>
        <button disabled={!canEdit} onClick={() => setStatus('approved', run.test_cases.filter((c) => c.priority === 'P').map((c) => c.id))}>Approve mandatory (P)</button>
        <button disabled={!canEdit} onClick={() => setStatus('pending')}>Reset</button>
        <span className="spacer" />
        <span className="muted small">{approved} approved of {run.test_cases.length}</span>
        <button className="primary" disabled={!canEdit || !approved} onClick={() => act(() => api.execute(run.id))}>
          ▶ Generate scripts & run {approved} tests</button>
      </div>
      {error && <div className="alert error pre">{error}</div>}
      <GenerationInfo run={run} />
      {(run.summary?.generation_warnings?.length ?? 0) > 0 && (
        <details className="small muted"><summary>{run.summary!.generation_warnings!.length} generation notes (rejected or fallback)</summary>
          <ul>{run.summary!.generation_warnings!.map((w, i) => <li key={i}>{w}</li>)}</ul></details>
      )}
      <table className="cases">
        <thead><tr><th>ID</th><th>Screen</th><th>Scenario</th><th>Type</th><th>Priority</th><th>Review</th><th>Last result</th></tr></thead>
        <tbody>
          {cases.map((c) => (
            <CaseRow key={c.id} c={c} result={results.get(c.id)} screen={screens.get(c.screen_id)}
              els={els} screens={screens} canEdit={canEdit} editing={editing === c.id}
              onToggleEdit={() => setEditing(editing === c.id ? null : c.id)}
              onUpdate={(body) => act(() => api.updateCase(run.id, c.id, body))} />
          ))}
        </tbody>
      </table>
    </div>
  )
}

function CaseRow(props: {
  c: TestCase; result?: Result; screen?: Screen; els: Map<string, Element>; screens: Map<string, Screen>
  canEdit: boolean; editing: boolean; onToggleEdit: () => void; onUpdate: (b: Partial<TestCase>) => Promise<void>
}) {
  const { c, result, screen, els, screens, canEdit, editing } = props
  const [title, setTitle] = useState(c.title)
  const [expected, setExpected] = useState(c.expected_result)
  const [steps, setSteps] = useState(JSON.stringify(c.steps, null, 2))
  useEffect(() => { setTitle(c.title); setExpected(c.expected_result); setSteps(JSON.stringify(c.steps, null, 2)) }, [c])

  const save = async () => {
    let parsed: Step[]
    try { parsed = JSON.parse(steps) } catch { alert('Steps must be valid JSON'); return }
    await props.onUpdate({ title, expected_result: expected, steps: parsed })
    props.onToggleEdit()
  }

  return (
    <>
      <tr className={`status-${c.status}`}>
        <td><b>{c.id}</b><div className="small muted">{c.source}</div></td>
        <td className="small">{c.screen_id}<div className="muted">{screen?.name}</div></td>
        <td>
          <button className="link left" onClick={props.onToggleEdit}>{c.title}</button>
          <ol className="steps small">{c.steps.map((s, i) => <li key={i}>{describe(s, els, screens)}</li>)}</ol>
          <div className="small muted">Expected: {c.expected_result}</div>
        </td>
        <td className="small">{c.category}</td>
        <td>
          <button className={`prio ${c.priority === 'P' ? 'on' : ''}`} disabled={!canEdit}
            title="P = mandatory, blank = optional"
            onClick={() => props.onUpdate({ priority: c.priority === 'P' ? '' : 'P' })}>{c.priority || '–'}</button>
        </td>
        <td className="nowrap">
          <button className={`mini ${c.status === 'approved' ? 'ok' : ''}`} disabled={!canEdit} onClick={() => props.onUpdate({ status: 'approved' })}>✓</button>
          <button className={`mini ${c.status === 'rejected' ? 'bad' : ''}`} disabled={!canEdit} onClick={() => props.onUpdate({ status: 'rejected' })}>✕</button>
          <div className="small muted">{c.status}</div>
        </td>
        <td>{result && <span className={`badge out-${result.outcome}`} title={result.message}>{result.outcome}</span>}</td>
      </tr>
      {editing && (
        <tr className="edit"><td colSpan={7}>
          <label>Title<input value={title} onChange={(e) => setTitle(e.target.value)} disabled={!canEdit} /></label>
          <label>Expected result<input value={expected} onChange={(e) => setExpected(e.target.value)} disabled={!canEdit} /></label>
          <label>Structured steps (validated against discovered elements on save)
            <textarea rows={10} value={steps} onChange={(e) => setSteps(e.target.value)} disabled={!canEdit} /></label>
          <div className="small muted">Elements on this screen: {screen?.elements.map((e) => `${e.id}=${e.label}`).join(' · ')}</div>
          <button className="primary" disabled={!canEdit} onClick={save}>Save</button> <button onClick={props.onToggleEdit}>Cancel</button>
        </td></tr>
      )}
    </>
  )
}

function Results({ run }: { run: RunDetail }) {
  const s = run.summary
  const cases = useMemo(() => new Map(run.test_cases.map((c) => [c.id, c] as const)), [run.test_cases])
  if (!run.results.length || !s?.coverage) return <p className="muted">Results appear after you run approved tests.</p>
  const failedish = (s.failed ?? 0) + (s.error ?? 0)
  return (
    <div>
      <div className="cards">
        <Metric label="Total" value={s.total} />
        <Metric label="Passed" value={s.passed} tone="ok" />
        <Metric label="Failed" value={failedish} tone={failedish ? 'bad' : undefined} />
        <Metric label="Skipped" value={s.skipped} tone={s.skipped ? 'warn' : undefined} />
        <Metric label="Flaky (passed on retry)" value={s.flaky} tone={s.flaky ? 'warn' : undefined} />
        <Metric label="Pass rate" value={`${s.pass_rate}%`} />
        <Metric label="Mandatory failed" value={s.mandatory_failed} tone={s.mandatory_failed ? 'bad' : undefined} />
        <Metric label="Screens covered" value={`${s.screens_covered}/${s.screens_discovered}`} />
        <a className="button primary" href={fileUrl(run.id, 'report.html')} target="_blank">Open full HTML report ↗</a>
      </div>
      <h3>Screen coverage</h3>
      <table>
        <thead><tr><th>Screen</th><th>Path</th><th>Tests</th><th>P</th><th>Passed</th><th>Failed</th><th>Skipped</th><th>Notes</th></tr></thead>
        <tbody>{s.coverage.map((c) => (
          <tr key={c.screen_id}><td>{c.screen_id} {c.screen}</td><td className="small">{c.path}</td><td>{c.tests}</td><td>{c.mandatory}</td>
            <td>{c.passed}</td><td className={c.failed ? 'bad' : ''}>{c.failed}</td><td>{c.skipped}</td>
            <td className="small">{c.error ?? (c.tests ? '' : 'not covered')}</td></tr>
        ))}</tbody>
      </table>
      <h3>Test results</h3>
      <div className="results">
        {[...run.results].sort((a, b) => order(a) - order(b)).map((r) => {
          const c = cases.get(r.test_case_id)
          return (
            <div key={r.test_case_id} className={`card result out-${r.outcome}`}>
              {r.screenshot && <a href={fileUrl(run.id, r.screenshot)} target="_blank"><img src={fileUrl(run.id, r.screenshot)} alt="" /></a>}
              <div>
                <div><span className={`badge out-${r.outcome}`}>{r.outcome}</span> <b>{r.test_case_id}</b> {c?.title}
                  {c?.priority === 'P' && <span className="badge">P</span>}
                  {r.flaky && <span className="badge out-skipped">flaky</span>}
                  <span className="muted small"> {r.duration_s}s · {r.attempts} attempt{r.attempts > 1 ? 's' : ''}</span>
                  {r.trace && <> · <a className="small" href={fileUrl(run.id, r.trace)} download>trace.zip</a></>}</div>
                {r.attempts > 1 && <div className="small muted">{r.history.map((h) => `#${h.attempt} ${h.outcome}`).join(' → ')}</div>}
                {r.message && <div className="pre small reason">{r.message}</div>}
                {(r.page_errors.length > 0 || r.console.length > 0) && (
                  <details className="small"><summary>Browser logs ({r.page_errors.length + r.console.length})</summary>
                    <pre>{[...r.page_errors, ...r.console].join('\n')}</pre></details>
                )}
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}

const order = (r: Result) => ({ failed: 0, error: 0, skipped: 1, passed: 2 })[r.outcome]

function Metric({ label, value, tone }: { label: string; value?: number | string; tone?: string }) {
  return <div className={`metric ${tone ?? ''}`}><div className="v">{value ?? 0}</div><div className="small muted">{label}</div></div>
}

function ScriptView({ run }: { run: RunDetail }) {
  const [script, setScript] = useState('')
  const [log, setLog] = useState('')
  useEffect(() => {
    api.script(run.id).then(setScript)
    api.log(run.id).then(setLog)
  }, [run.id, run.stage])
  return (
    <div>
      <h3>Generated Playwright script <span className="muted small">test_generated.py</span></h3>
      <pre className="code">{script.startsWith('{') ? 'Scripts are generated when approved tests are run.' : script}</pre>
      <h3>Pytest output</h3>
      <pre className="code">{log || 'No execution yet.'}</pre>
    </div>
  )
}

function GenerationInfo({ run }: { run: RunDetail }) {
  const st = run.summary?.generation_stats
  const ex = run.summary?.exploration_warnings ?? []
  if (!st && !ex.length) return null
  const g = st?.gemini
  return (
    <div className="small muted info-line">
      {st?.proposed && Object.entries(st.proposed).map(([src, n]) =>
        <span key={src}>{src}: {st.accepted?.[src] ?? 0}/{n} valid ({st.valid_pct?.[src] ?? 0}%) · </span>)}
      {g && <span>Gemini {g.calls} calls, {g.retries} retries, {g.prompt_tokens + g.output_tokens} tokens
        {g.cost?.usd != null ? ` (~$${g.cost.usd})` : ''} · </span>}
      {(st?.fallback_screens?.length ?? 0) > 0 && <span>rule-based fallback on {st!.fallback_screens!.join(', ')} · </span>}
      {ex.map((w, i) => <div key={i} className="alert error small">{w}</div>)}
    </div>
  )
}

import { useEffect, useState } from 'react'
import { api } from '../api'
import type { Health } from '../api'
import { parsePaths } from '../logic'
import { useSessions } from '../Sessions'
import { Button, Callout, Card, Icon, PageHeader } from '../ui'

export function NewRun({ health, onCreated }: { health: Health | null; onCreated: (id: number) => void }) {
  const [url, setUrl] = useState('http://127.0.0.1:8100/index.html')
  const [authorized, setAuthorized] = useState(false)
  const [mode, setMode] = useState('heuristic')
  const [maxScreens, setMaxScreens] = useState(12)
  const [coverage, setCoverage] = useState<'standard' | 'full'>('standard')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [sessionId, setSessionId] = useState('')
  const [writeMode, setWriteMode] = useState<'read_only' | 'scope' | 'test_env'>('read_only')
  const [testEnvOk, setTestEnvOk] = useState(false)
  const [scopeText, setScopeText] = useState('/cart/*')
  const [seedText, setSeedText] = useState('')
  const { sessions } = useSessions()
  let origin = ''
  try { origin = new URL(url).origin } catch { /* still typing */ }
  const usable = sessions.filter((s) => s.status === 'saved' && s.origin === origin)
  const screenCap = coverage === 'full' ? (health?.max_screens_full ?? 150) : (health?.max_screens ?? 15)
  const local = /^https?:\/\/(localhost|127\.0\.0\.1|\[::1\])(:|\/|$)/.test(url)

  useEffect(() => { if (health?.gemini_configured) setMode('gemini') }, [health])

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    const scope = parsePaths(scopeText)
    const seeds = parsePaths(seedText)
    if (writeMode === 'scope' && (!scope.paths.length || scope.invalid.length)) {
      setError('Write scope: list same-origin path patterns starting with /, e.g. /cart/*'); return
    }
    if (seeds.invalid.length) { setError('Extra start paths must start with /'); return }
    if (writeMode === 'test_env' && !testEnvOk) {
      setError('Test environment: confirm that this site is a test environment (not production).'); return
    }
    setBusy(true); setError('')
    try {
      const chosen = usable.some((s) => s.id === sessionId) ? sessionId : undefined
      const run = await api.create({ url, authorized, ai_mode: mode, max_screens: maxScreens, session_id: chosen,
        write_scope: writeMode === 'scope' ? scope.paths : [], write_mode: writeMode,
        test_env_confirmed: writeMode === 'test_env' && testEnvOk, seed_paths: seeds.paths, coverage })
      onCreated(run.id)
    } catch (err) { setError((err as Error).message) } finally { setBusy(false) }
  }

  return (
    <div className="page">
      <PageHeader eyebrow={<><a href="#/">Overview</a><Icon name="chevronRight" size={12} />New run</>}
        title="Test a website"
        description="AutoTest explores the site, proposes grounded test cases for your review, then runs the approved ones in headless Chromium." />
      <div className="split">
        <form className="card form-grid brand-card" onSubmit={submit}>
          <label className="field">
            <span className="field-label">Website URL</span>
            <span className="input-icon"><Icon name="globe" /><input value={url} onChange={(e) => setUrl(e.target.value)} required
              placeholder="https://staging.example.com" inputMode="url" autoComplete="url" /></span>
          </label>

          <div className="form-row">
            <label className="field">
              <span className="field-label">Test design</span>
              <select value={mode} onChange={(e) => setMode(e.target.value)}>
                <option value="gemini" disabled={!health?.gemini_configured}>Gemini ({health?.gemini_model ?? 'not configured'})</option>
                <option value="heuristic">Rule-based (offline)</option>
              </select>
              <span className="field-hint">{mode === 'gemini' ? 'AI drafts cases; every step is validated against what was discovered.' : 'Deterministic cases from forms, links and controls.'}</span>
            </label>
            <label className="field">
              <span className="field-label">Max screens</span>
              <input type="number" min={1} max={screenCap} value={maxScreens}
                onChange={(e) => setMaxScreens(Number(e.target.value))} />
              <span className="field-hint">Up to {screenCap}</span>
            </label>
          </div>

          <fieldset>
            <legend>Coverage</legend>
            <div className="choice-group">
              <label className="choice"><input type="radio" name="coverage" checked={coverage === 'standard'} onChange={() => setCoverage('standard')} />
                <span><span className="choice-title">Standard</span>
                  <span className="choice-text">Pages, menus and dialogs, forms and search. A few minutes.</span></span></label>
              <label className="choice"><input type="radio" name="coverage" checked={coverage === 'full'}
                onChange={() => { setCoverage('full'); setMaxScreens(health?.max_screens_full ?? 150) }} />
                <span><span className="choice-title">Full coverage</span>
                  <span className="choice-text">Every page first, then every safe button, checkbox, option, slider and field: each observed change becomes a test. Can take 20 minutes or more.</span></span></label>
            </div>
          </fieldset>

          <label className="field">
            <span className="field-label">Login session</span>
            <select value={usable.some((s) => s.id === sessionId) ? sessionId : ''} onChange={(e) => setSessionId(e.target.value)}>
              <option value="">None (public pages only)</option>
              {usable.map((s) => <option key={s.id} value={s.id}>{s.name} (saved {s.saved_at})</option>)}
            </select>
            <span className="field-hint">{usable.length ? 'Reused for exploration and test runs.'
              : <>No saved session for {origin || 'this origin'}. <a href="#/sessions">Create one under Logins &amp; credentials</a>.</>}</span>
          </label>

          <fieldset>
            <legend>Execution mode</legend>
            <div className="choice-group">
              <label className="choice"><input type="radio" name="mode" checked={writeMode === 'read_only'} onChange={() => setWriteMode('read_only')} />
                <span><span className="choice-title">Read-only</span>
                  <span className="choice-text">Default. Exploration and tests only read. Cases that change server state are reported as <i>blocked</i>, never as passed.</span></span></label>
              <label className="choice"><input type="radio" name="mode" checked={writeMode === 'scope'} onChange={() => setWriteMode('scope')} />
                <span><span className="choice-title">Approved writes</span>
                  <span className="choice-text">For a test environment you control: state-changing requests are allowed only on the paths below. Checkout, payment, deletion and logout stay blocked.</span></span></label>
              <label className="choice"><input type="radio" name="mode" checked={writeMode === 'test_env'} onChange={() => setWriteMode('test_env')} />
                <span><span className="choice-title">Test environment: add, edit, delete own test data</span>
                  <span className="choice-text">AutoTest may add records, then edit and delete only the ones it created (named <code>autotest-…</code>). Changes to existing records, jobs (run, start, restore, import…), payment and logout are blocked.</span></span></label>
            </div>
          </fieldset>
          {writeMode === 'test_env' && (
            <Callout tone="warning" title="Use a staging site with test data, never production">
              <p>What AutoTest does here:</p>
              <ul>
                <li>It fills each add form next to a list with Edit/Delete buttons using a new name such as <code>autotest-3fa9c1d2</code>, checks the record appears, renames it, deletes it, and checks it is gone.</li>
                <li>It edits or deletes only rows that show its own name. Every request is checked, and a change to any other record is stopped and reported as <i>blocked</i>.</li>
                <li>A test that fails part-way still removes what it created. Anything it could not remove is listed in the result.</li>
              </ul>
              <label className="check">
                <input type="checkbox" checked={testEnvOk} onChange={(e) => setTestEnvOk(e.target.checked)} />
                <span>This site is a test environment. AutoTest may create, edit and delete its own <code>autotest-…</code> records here.</span>
              </label>
            </Callout>
          )}
          {writeMode === 'scope' && (
            <label className="field">
              <span className="field-label">Write scope</span>
              <input value={scopeText} onChange={(e) => setScopeText(e.target.value)} placeholder="/cart/*" aria-label="Write scope" className="mono" />
              <span className="field-hint">Comma-separated same-origin path patterns, e.g. <code>/cart/*</code>. <code>/*</code> is refused.</span>
            </label>
          )}

          <label className="field">
            <span className="field-label">Extra start paths <span className="muted">(optional)</span></span>
            <input value={seedText} onChange={(e) => setSeedText(e.target.value)} placeholder="/cart, /search" aria-label="Extra start paths" className="mono" />
            <span className="field-hint">Pages that no safe link leads to, e.g. a cart that is only linked from a “Check out” button.</span>
          </label>

          <label className="check">
            <input type="checkbox" checked={authorized} onChange={(e) => setAuthorized(e.target.checked)} />
            <span>I am authorized to test this website, and it is a staging or test environment{local ? '' : <b> (required for non-local hosts)</b>}.</span>
          </label>

          {error && <Callout tone="danger" title="Could not start the run">{error}</Callout>}
          <div className="form-footer">
            <span className="muted small">Runs in the background; you can leave this page.</span>
            <Button variant="primary" type="submit" loading={busy} icon="play">{busy ? 'Starting…' : 'Start exploration'}</Button>
          </div>
        </form>

        <div className="stack">
          <Card title="How a run works">
            <ol className="steps-list">
              <li><span><b>Explore</b>Pages, UI states and search results. Search forms are loaded as GET URLs; other forms are not submitted.</span></li>
              <li><span><b>Generate</b>Proposed cases must reference discovered elements; detected duplicates and checks that verify nothing are rejected.</span></li>
              <li><span><b>Review</b>Approve, reject, edit or prioritise cases before anything runs.</span></li>
              <li><span><b>Execute & report</b>Deterministic Playwright scripts with screenshots, traces and classified logs.</span></li>
            </ol>
          </Card>
          <Card title="Safety controls" description="Enforced in code by pattern rules. They reduce risk; they are not a substitute for testing only on staging.">
            <ul className="safety-list">
              <li><Icon name="shield" size={14} />Hosts labelled as production are refused.</li>
              <li><Icon name="shield" size={14} />Exploration does not submit forms or follow links that look state-changing.</li>
              <li><Icon name="shield" size={14} />Controls and URLs that look like delete, payment, checkout or logout are not clicked, and their requests are aborted.</li>
              <li><Icon name="shield" size={14} />Detected bot challenges (CAPTCHA) are reported as blocked, never bypassed.</li>
              <li><Icon name="shield" size={14} />Credentials come only from <code>AUTOTEST_*</code> environment variables.</li>
            </ul>
          </Card>
        </div>
      </div>
    </div>
  )
}

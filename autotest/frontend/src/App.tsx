import { useCallback, useEffect, useState } from 'react'
import { api } from './api'
import type { Health, Run } from './api'
import { hostOf, parseRoute, routeHref, runHealth } from './logic'
import type { Route } from './logic'
import { NewRun } from './pages/NewRun'
import { Overview } from './pages/Overview'
import { MonitorPage } from './pages/Monitor'
import { RunPage } from './pages/Run'
import { SchedulesPage } from './pages/Schedules'
import { SessionsView } from './Sessions'
import { Callout, Icon, IconButton, Logo, ToastProvider } from './ui'
import type { IconName } from './ui'

const HEALTH_LABEL = { danger: 'Failures or did not finish', warning: 'Needs review, or has blocked / skipped tests', success: 'All executed tests passed', info: 'In progress', neutral: 'No tests executed' }
const ACTIVE_STAGES = ['queued', 'exploring', 'generating', 'building_scripts', 'executing', 'reporting']

function useRoute(): [Route, (r: Route) => void] {
  const [route, setRoute] = useState(() => parseRoute(window.location.hash))
  useEffect(() => {
    const on = () => { setRoute(parseRoute(window.location.hash)); window.scrollTo({ top: 0 }) }
    window.addEventListener('hashchange', on)
    return () => window.removeEventListener('hashchange', on)
  }, [])
  const go = useCallback((r: Route) => { window.location.hash = routeHref(r) }, [])
  return [route, go]
}

type Theme = 'light' | 'dark'
function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(() => {
    const saved = localStorage.getItem('autotest-theme')
    if (saved === 'light' || saved === 'dark') return saved
    return window.matchMedia?.('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
  })
  useEffect(() => { document.documentElement.dataset.theme = theme }, [theme])
  const toggle = () => setTheme((t) => { const n = t === 'dark' ? 'light' : 'dark'; localStorage.setItem('autotest-theme', n); return n })
  return [theme, toggle]
}

export default function App() {
  const [route, go] = useRoute()
  const [theme, toggleTheme] = useTheme()
  const [health, setHealth] = useState<Health | null>(null)
  const [runs, setRuns] = useState<Run[] | null>(null)
  const [backendDown, setBackendDown] = useState(false)
  const [navOpen, setNavOpen] = useState(false)

  const refreshRuns = useCallback(() => {
    api.runs().then((r) => { setRuns(r); setBackendDown(false) }).catch(() => { setBackendDown(true); setRuns((r) => r ?? []) })
  }, [])
  const checkHealth = useCallback(() => {
    api.health().then((h) => { setHealth(h); setBackendDown(false) }).catch(() => setBackendDown(true))
  }, [])

  useEffect(() => { checkHealth(); refreshRuns() }, [checkHealth, refreshRuns])
  // Keep the sidebar and overview statuses current while anything is running.
  useEffect(() => {
    if (!runs?.some((r) => ACTIVE_STAGES.includes(r.stage))) return
    const t = setTimeout(refreshRuns, 3000)
    return () => clearTimeout(t)
  }, [runs, refreshRuns])
  useEffect(() => { setNavOpen(false) }, [route])
  // "n" opens a new run (ignored while typing).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement
      if (e.key === 'n' && !e.metaKey && !e.ctrlKey && !e.altKey && !['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName) && !t.isContentEditable) go({ page: 'new' })
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [go])

  const nav: { route: Route; label: string; icon: IconName; kbd?: string }[] = [
    { route: { page: 'overview' }, label: 'Overview', icon: 'grid' },
    { route: { page: 'new' }, label: 'New run', icon: 'plus', kbd: 'N' },
    { route: { page: 'sessions' }, label: 'Logins & credentials', icon: 'lock' },
    { route: { page: 'schedules' }, label: 'Schedules', icon: 'clock' },
    { route: { page: 'monitor' }, label: 'Monitoring', icon: 'shield' },
  ]

  return (
    <ToastProvider>
      <div className="app">
        {navOpen && <div className="scrim" onClick={() => setNavOpen(false)} />}
        <aside className={`sidebar ${navOpen ? 'open' : ''}`} aria-label="Main navigation">
          <a className="brand" href="#/" style={{ textDecoration: 'none', color: 'inherit' }}>
            <Logo />
            <div><div className="brand-name">AutoTest</div><div className="brand-tag">by <b>Mage Data</b></div></div>
          </a>
          <nav className="nav">
            {nav.map((n) => (
              <a key={n.label} href={routeHref(n.route)} className={`nav-item ${route.page === n.route.page ? 'active' : ''}`}>
                <Icon name={n.icon} />{n.label}{n.kbd && <kbd className="nav-kbd">{n.kbd}</kbd>}
              </a>
            ))}
          </nav>
          <div className="nav-section">Recent runs</div>
          <ul className="recent">
            {runs === null && <li className="muted small" style={{ padding: '4px 10px' }}>Loading…</li>}
            {runs?.length === 0 && <li className="muted small" style={{ padding: '4px 10px' }}>No runs yet</li>}
            {runs?.slice(0, 12).map((r) => (
              <li key={r.id}>
                <a href={routeHref({ page: 'run', id: r.id })} className={route.page === 'run' && route.id === r.id ? 'active' : ''} title={r.url}>
                  <span className={`status-dot ${runHealth(r)}`} role="img" aria-label={HEALTH_LABEL[runHealth(r)]} title={HEALTH_LABEL[runHealth(r)]} />
                  <span className="ellipsis">{hostOf(r.url)}</span>
                  <span className="run-id">#{r.id}</span>
                </a>
              </li>
            ))}
          </ul>
          <div className="brand-plate" title="AutoTest is a Mage Data product">
            <img src={`${import.meta.env.BASE_URL}brand/mage-data-logo.svg`} alt="Mage Data" />
          </div>
          <div className="sidebar-footer">
            <div className="health" title={backendDown ? 'Backend unreachable' : health ? `Backend OK · ${health.gemini_configured ? `Gemini ${health.gemini_model}` : 'Gemini not configured'}` : ''}>
              <span className={`status-dot ${backendDown ? 'danger' : health ? 'success' : ''}`} />
              <span className="ellipsis">{backendDown ? 'Backend offline' : health ? (health.gemini_configured ? health.gemini_model : 'Rule-based only') : 'Connecting…'}</span>
            </div>
            <span className="spacer" />
            <IconButton icon={theme === 'dark' ? 'sun' : 'moon'} label={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'} onClick={toggleTheme} />
          </div>
        </aside>
        <main className="main">
          <div className="topbar">
            <IconButton icon="menu" label="Open navigation" onClick={() => setNavOpen(true)} />
            <Logo size={24} /><span className="brand-name">AutoTest</span><span className="brand-tag">by <b>Mage Data</b></span>
          </div>
          {backendDown && (
            <div className="page" style={{ paddingBottom: 0 }}>
              <Callout tone="danger" title="Backend not reachable on :8000">
                Start it with <code>uvicorn app.main:app --port 8000</code>, then <button className="btn btn-sm btn-secondary" onClick={() => { checkHealth(); refreshRuns() }}>Retry</button>
              </Callout>
            </div>
          )}
          {route.page === 'overview' && <Overview runs={runs} health={health} />}
          {route.page === 'new' && <NewRun health={health} onCreated={(id) => { refreshRuns(); go({ page: 'run', id }) }} />}
          {route.page === 'sessions' && <SessionsView />}
          {route.page === 'schedules' && <SchedulesPage runs={runs} />}
          {route.page === 'monitor' && <MonitorPage />}
          {route.page === 'run' && <RunPage key={route.id} runId={route.id} tab={route.tab} onChange={refreshRuns}
            onTab={(tab) => go({ page: 'run', id: route.id, tab })} />}
        </main>
      </div>
    </ToastProvider>
  )
}


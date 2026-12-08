import { useMemo, useState } from 'react'
import type { Health, Run, Stage } from '../api'
import { duration, hostOf, isLegacy, latestByTarget, outcomeCounts, relativeTime, routeHref, stageCounts } from '../logic'
import { Badge, Card, EmptyState, Icon, OUTCOME, PageHeader, SearchInput, Segmented, Skeleton, Stat, StageBadge } from '../ui'

type Filter = 'all' | 'active' | 'review' | 'completed' | 'failed'
const ACTIVE: Stage[] = ['queued', 'exploring', 'generating', 'building_scripts', 'executing', 'reporting']
const matches = (r: Run, f: Filter) =>
  f === 'all' || (f === 'active' && ACTIVE.includes(r.stage)) || (f === 'review' && r.stage === 'awaiting_review')
  || (f === 'completed' && r.stage === 'completed') || (f === 'failed' && r.stage === 'failed')
const STALE_DAYS = 7
const LEGACY_NOTE = 'Recorded by an earlier AutoTest version that did not separate blocked (unverified) checks from passes. Not comparable with current runs and excluded from the latest results.'

export function Overview({ runs, health }: { runs: Run[] | null; health: Health | null }) {
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<Filter>('all')
  const stages = useMemo(() => stageCounts(runs ?? []), [runs])
  const targets = useMemo(() => latestByTarget(runs ?? []), [runs])
  const shown = (runs ?? []).filter((r) => matches(r, filter) && (!query || `${r.url} #${r.id} ${r.stage}`.toLowerCase().includes(query.toLowerCase())))
  const count = (f: Filter) => (runs ?? []).filter((r) => matches(r, f)).length

  const header = (
    <div className="brand-hero">
      <PageHeader eyebrow={<span>Mage Data · AutoTest</span>} title="Overview" description="Every exploration, review and execution run against your test environments."
        actions={<a className="btn btn-primary" href="#/new"><Icon name="plus" />New run</a>} />
    </div>
  )

  if (runs === null) {
    return (
      <div className="page">{header}
        <div className="stat-grid">{[0, 1, 2].map((i) => <div key={i} className="stat"><Skeleton h={12} w={90} /><div style={{ height: 12 }} /><Skeleton h={24} w={64} /></div>)}</div>
      </div>
    )
  }
  if (!runs.length) {
    return (
      <div className="page">{header}
        <EmptyState icon="sparkle" title="No runs yet"
          description="Point AutoTest at a staging site. It explores the pages read-only, proposes test cases for your review and runs the approved ones in headless Chromium."
          action={<a className="btn btn-primary" href="#/new"><Icon name="plus" />Start your first run</a>} />
      </div>
    )
  }

  return (
    <div className="page">
      {header}
      <div className="stat-grid">
        <Stat icon="layers" label="Runs" value={stages.runs}
          hint={[`${stages.completed} completed`, stages.active ? `${stages.active} in progress` : ''].filter(Boolean).join(' · ')} />
        <Stat icon="list" label="Awaiting review" value={stages.awaitingReview} hint={stages.awaitingReview ? 'Test cases not executed yet' : 'Nothing waiting'} />
        <Stat icon="alert" label="Runs that did not finish" value={stages.failed} tone={stages.failed ? 'danger' : undefined}
          hint={stages.failed ? 'Pipeline errors, not test failures' : 'None'} />
      </div>

      <div className="section-gap" />
      <div className="split">
        <Card flush title="Latest result per target"
          description="Only each site's most recent execution. Results are never summed across sites, runs or AutoTest versions.">
          {targets.length ? (
            <div className="table-wrap">
              <table>
                <thead><tr><th>Target</th><th>Run</th><th className="num">Executed</th><th className="num">Passed</th><th className="num">Failed</th>
                  <th className="num">Blocked</th><th className="num">Skipped</th><th>Notes</th></tr></thead>
                <tbody>{targets.map((t) => {
                  const c = outcomeCounts(t.latest.summary)
                  const notes = [
                    c.blocked ? `${c.blocked} not verified` : '',
                    t.ageDays > STALE_DAYS ? `Executed ${Math.floor(t.ageDays)} days ago` : '',
                    t.newer.length ? `Newer run${t.newer.length > 1 ? 's' : ''} ${t.newer.map((r) => `#${r.id}`).join(', ')} not executed` : '',
                  ].filter(Boolean)
                  return (
                    <tr key={t.origin}>
                      <td><div className="run-target"><span className="run-target-host">{hostOf(t.origin)}</span><span className="run-target-url">{relativeTime(t.latest.updated_at)}</span></div></td>
                      <td><a className="mono" href={routeHref({ page: 'run', id: t.latest.id, tab: 'report' })}>#{t.latest.id}</a></td>
                      <td className="num">{c.executed}</td>
                      <td className="num">{c.passed}</td>
                      <td className={`num ${c.failed ? 'bad' : ''}`}>{c.failed}</td>
                      <td className="num">{c.blocked}</td>
                      <td className="num">{c.skipped}</td>
                      <td className="small muted">{notes.length ? notes.join(' · ') : '—'}</td>
                    </tr>)
                })}</tbody>
              </table>
            </div>
          ) : <div style={{ padding: 20 }}><EmptyState icon="chart" title="No current results"
            description="No run has executed tests with the current AutoTest version. Approve test cases in a run and execute them." /></div>}
        </Card>
        <Card title="Environment" description="Reported by the backend right now.">
          <dl className="kv">
            <dt>Backend</dt><dd>{health ? 'Connected' : 'Offline'}</dd>
            <dt>Test design</dt><dd>{health ? (health.gemini_configured ? `Gemini (${health.gemini_model})` : 'Rule-based only') : '—'}</dd>
            <dt>Max screens</dt><dd className="tabular">{health?.max_screens ?? '—'}</dd>
          </dl>
        </Card>
      </div>

      <div className="section-gap" />
      <Card flush title="All runs" description={(runs ?? []).some((r) => isLegacy(r.summary)) ? `Legacy: ${LEGACY_NOTE}` : 'Every run, newest first. Each row shows that run’s own execution only.'} actions={
        <>
          <Segmented label="Filter runs" value={filter} onChange={setFilter} items={[
            { id: 'all', label: 'All', count: count('all') }, { id: 'active', label: 'Running', count: count('active') },
            { id: 'review', label: 'Review', count: count('review') }, { id: 'completed', label: 'Completed', count: count('completed') },
            { id: 'failed', label: 'Failed', count: count('failed') }]} />
          <SearchInput value={query} onChange={setQuery} placeholder="Search URL or run" />
        </>}>
        {shown.length ? (
          <div className="table-wrap">
            <table className="runs-table">
              <thead><tr><th>Run</th><th>Target</th><th>Status</th><th className="hide-sm">Mode</th><th className="num">Cases</th><th>Results</th><th className="hide-sm num">Duration</th><th className="num">Updated</th></tr></thead>
              <tbody>
                {shown.map((r) => {
                  const s = r.summary
                  const href = routeHref({ page: 'run', id: r.id })
                  return (
                    <tr key={r.id} className="clickable" onClick={() => { window.location.hash = href }}>
                      <td><a href={href} className="mono" onClick={(e) => e.stopPropagation()}>#{r.id}</a></td>
                      <td><div className="run-target"><span className="run-target-host">{hostOf(r.url)}</span><span className="run-target-url ellipsis">{r.url}</span></div></td>
                      <td><StageBadge stage={r.stage} /></td>
                      <td className="hide-sm"><span className="chip">{r.ai_mode === 'gemini' ? <Icon name="sparkle" size={13} /> : <Icon name="list" size={13} />}
                        {r.options?.write_mode === 'test_env' ? 'Test environment' : r.options?.write_scope?.length ? 'Approved writes' : isLegacy(r.summary) ? 'Not recorded' : 'Read-only'}</span></td>
                      <td className="num">{s?.generated_cases ?? '—'}</td>
                      <td>{s?.total ? (
                        <div className="pass-cell">
                          <MiniBar {...outcomeCounts(s)} />
                          <span className="small tabular nowrap">{resultText(outcomeCounts(s))}</span>
                          {isLegacy(s) && <Badge title={LEGACY_NOTE}>legacy</Badge>}
                        </div>) : <span className="muted small">{r.stage === 'failed' ? 'Did not finish' : 'Not executed'}</span>}</td>
                      <td className="hide-sm num small">{s?.duration_s ? duration(s.duration_s) : '—'}</td>
                      <td className="num small muted" title={r.updated_at}>{relativeTime(r.updated_at)}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        ) : <div style={{ padding: 20 }}><EmptyState icon="search" title="No runs match" description="Try another filter or search term." /></div>}
      </Card>
    </div>
  )
}

function resultText(c: ReturnType<typeof outcomeCounts>) {
  return [`${c.passed}/${c.executed} passed`, c.failed ? `${c.failed} failed` : '', c.blocked ? `${c.blocked} blocked` : '', c.skipped ? `${c.skipped} skipped` : ''].filter(Boolean).join(' · ')
}

function MiniBar({ passed, failed, blocked, skipped }: Record<'passed' | 'failed' | 'blocked' | 'skipped', number>) {
  const segs = [['passed', passed], ['failed', failed], ['blocked', blocked], ['skipped', skipped]] as const
  return (
    <div className="stacked" role="img" aria-label={`${passed} passed, ${failed} failed, ${blocked} blocked, ${skipped} skipped`}>
      {segs.filter(([, v]) => v > 0).map(([k, v]) => <div key={k} className="stacked-seg" style={{ flexGrow: v, background: OUTCOME[k].color }} />)}
    </div>
  )
}


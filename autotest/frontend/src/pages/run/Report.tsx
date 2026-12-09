import { Fragment } from 'react'
import { fileUrl } from '../../api'
import type { Bucket, Level, RunDetail } from '../../api'
import { countsFromResults, duration, isLegacy, notRunCount } from '../../logic'

const NOT_RECORDED = 'Not recorded by the AutoTest version that ran this'
import { BarList, Button, Card, EmptyState, Icon, LEVEL, OUTCOME, Stat, StackedBar } from '../../ui'

const segs = (b: { passed: number; failed: number; blocked?: number; skipped: number }) =>
  (['passed', 'failed', 'blocked', 'skipped'] as const).map((k) => ({
    key: k, label: OUTCOME[k].label, icon: OUTCOME[k].icon, color: OUTCOME[k].color, value: b[k] ?? 0,
  }))

function InlineBar({ b }: { b: { passed: number; failed: number; blocked?: number; skipped: number } }) {
  const parts = segs(b).filter((s) => s.value > 0)
  return (
    <div className="stacked" role="img" aria-label={parts.map((p) => `${p.label} ${p.value}`).join(', ') || 'No tests'}>
      {parts.map((p) => <div key={p.key} className="stacked-seg" title={`${p.label} ${p.value}`} style={{ flexGrow: p.value, background: p.color }} />)}
    </div>
  )
}

export function Report({ run, onCases }: { run: RunDetail; onCases: () => void }) {
  const s = run.summary
  if (!run.results.length || !s?.coverage) {
    return <EmptyState icon="chart" title="No report yet" description="The report is built after you run approved tests."
      action={<Button variant="primary" icon="list" onClick={onCases}>Review test cases</Button>} />
  }
  const c = countsFromResults(run.results)
  const legacy = isLegacy(s)
  const notRun = notRunCount(run.test_cases, run.results)
  const uv = s.unverified_actions
  const fc = Object.entries(s.functional_coverage ?? {}) as [string, Bucket][]
  const dist = Object.entries(s.scenario_distribution ?? {}).sort((a, b) => b[1] - a[1]).map(([k, v]) => ({ label: k.replace(/_/g, ' '), value: v }))
  const logs = Object.entries(s.log_totals ?? {}).sort((a, b) => b[1] - a[1]).map(([k, v]) => ({ label: k.replace(/_/g, ' '), value: v }))
  const kinds = Object.entries(s.failure_kinds ?? {}).sort((a, b) => b[1] - a[1]).map(([k, v]) => ({ label: k.replace(/_/g, ' '), value: v }))
  const rows: [string, number | string, string][] = [
    ['Passed', c.passed, 'Every check in the case ran and held.'],
    ['Failed', c.failed, 'A check did not hold, or the test errored.'],
    ['Blocked', legacy ? '—' : c.blocked, legacy ? NOT_RECORDED : 'Not verified: a safety rule stopped the action, so its checks never ran.'],
    ['Skipped', c.skipped, 'Not attempted, for example a missing credential.'],
    ['Not run', notRun, 'Approved but no result in this execution.'],
    ...(s.manual?.approved ? [['Manual (not automated)', s.manual.approved, 'Approved for a tester. AutoTest saw the control but never uses it (jobs, payment, existing data...), so these are not results.'] as [string, number, string]] : []),
  ]
  const executions = s.stability?.executions ?? 0
  const levels = (Object.entries(s.verification_levels ?? {}) as [Level, { tests: number; passed: number }][]).filter(([, v]) => v.tests > 0)

  return (
    <div className="stack">
      <div className="report-hero">
        <Card title="This execution" description={`${c.executed} tests executed${s.generated_cases ? ` of ${s.generated_cases} generated` : ''}`}>
          <div className="hero-number">{c.passed} <span className="hero-of">of {c.executed} passed</span></div>
          <dl className="kv outcome-kv">
            {rows.map(([label, value, hint]) => <Fragment key={label}><dt title={hint}>{label}</dt><dd className={`tabular ${label === 'Failed' && value ? 'bad' : ''}`}>{value}</dd></Fragment>)}
          </dl>
          <p className="hero-sub">
            {c.verified
              ? <>Of the {c.verified} tests whose checks actually ran, {c.passed} passed ({Math.round((1000 * c.passed) / c.verified) / 10}%).</>
              : <>No test reached its checks, so there is no verified pass rate.</>}
            {c.blocked > 0 && <> The {c.blocked} blocked tests are excluded from that figure and are <b>not</b> passes.</>}
            {legacy && <> This version did not track blocked checks, so some passes may not have verified their outcome.</>}
          </p>
        </Card>
        <Card title="Outcomes" description={`Mode: ${s.mode ?? 'not recorded'}${s.write_scope?.length ? ` (${s.write_scope.join(', ')})` : ''}`}
          actions={<a className="btn btn-secondary btn-sm" href={fileUrl(run.id, 'report.html')} target="_blank" rel="noreferrer"><Icon name="external" size={14} />Full HTML report</a>}>
          <StackedBar label="Outcomes" segments={segs({ passed: c.passed, failed: c.failed, blocked: c.blocked, skipped: c.skipped }).filter((g) => !(legacy && g.key === 'blocked'))} />
          <div className="section-gap" />
          <div className="stat-grid">
            <Stat label="Priority (P) cases" value={s.mandatory_total == null ? '—' : s.mandatory_total ? `${s.mandatory_passed ?? 0}/${s.mandatory_total} passed` : 'None'}
              hint={s.mandatory_total == null ? NOT_RECORDED : [s.mandatory_failed ? `${s.mandatory_failed} failed` : '', s.mandatory_blocked ? `${s.mandatory_blocked} blocked` : ''].filter(Boolean).join(' · ') || undefined}
              tone={s.mandatory_failed ? 'danger' : undefined} />
            <Stat label="Flaky" value={s.flaky ?? 0} hint="Passed only on retry" tone={s.flaky ? 'warning' : undefined} />
            <Stat label="Consistency" value={executions >= 2 && s.stability?.consistent_pct != null ? `${s.stability.consistent_pct}%` : '—'}
              hint={executions >= 2 ? `Same outcome in each of ${executions} executions` : 'Needs a second execution'} />
            <Stat label="Duration" value={duration(s.duration_s)} />
          </div>
        </Card>
      </div>

      <div className="stat-grid">
        <Stat icon="layers" label="Discovered screens with a test" value={`${s.screens_covered ?? 0} of ${s.screens_discovered ?? 0}`}
          hint={`Only screens the crawler reached (limit ${run.max_screens}), not the whole site`} />
        <Stat icon="copy" label="Duplicate proposals removed" value={s.duplicates ? s.duplicates.removed : '—'} hint={s.duplicates ? undefined : NOT_RECORDED} />
        <Stat icon="slash" label="Unverified actions" value={uv ? (uv.blocked_writes ?? 0) + (uv.rejected_at_generation ?? 0) : '—'}
          hint={uv ? `${uv.blocked_writes ?? 0} blocked at execution · ${uv.rejected_at_generation ?? 0} rejected at generation` : NOT_RECORDED} />
      </div>

      {levels.length > 0 && (
        <Card flush title="What the passing tests prove" description="A pass proves only what its checks observe. Presence-only passes do not show that a feature works.">
          <div className="table-wrap">
            <table>
              <thead><tr><th>A pass proves</th><th>Meaning</th><th className="num">Executed</th><th className="num">Passed</th></tr></thead>
              <tbody>{levels.map(([k, v]) => (
                <tr key={k}><td><b>{LEVEL[k].label}</b></td><td className="small muted">{LEVEL[k].hint}</td><td className="num">{v.tests}</td><td className="num">{v.passed}</td></tr>))}</tbody>
            </table>
          </div>
        </Card>
      )}

      <Card flush title="Functional coverage" description="Tests grouped by the feature they exercise.">
        <div className="table-wrap">
          <table>
            <thead><tr><th>Function</th><th className="num">Tests</th><th className="num">P</th><th style={{ minWidth: 160 }}>Outcome</th><th className="num">Passed</th><th className="num">Failed</th><th className="num">Blocked</th><th className="num">Skipped</th></tr></thead>
            <tbody>{fc.map(([k, v]) => (
              <tr key={k}><td>{k}</td><td className="num">{v.tests}</td><td className="num">{v.mandatory}</td><td><div className="inline-bar"><InlineBar b={v} /></div></td>
                <td className="num">{v.passed}</td><td className={`num ${v.failed ? 'bad' : ''}`}>{v.failed}</td><td className="num">{v.blocked}</td><td className="num">{v.skipped}</td></tr>))}</tbody>
          </table>
        </div>
      </Card>

      <div className="grid-3">
        <Card title="Scenario types" description={`${s.positive_negative?.positive ?? 0} positive · ${s.positive_negative?.negative ?? 0} negative`}><BarList items={dist} /></Card>
        <Card title="Browser log events" description="Classified; blocked = AutoTest's own guard."><BarList items={logs} /></Card>
        <Card title="Failure kinds" description="Why non-passing tests did not pass.">
          {kinds.length ? <BarList items={kinds} /> : <EmptyState icon="check" title="No failures" />}
        </Card>
      </div>

      <Card flush title="Screen coverage" description="Every discovered screen and the tests that cover it.">
        <div className="table-wrap">
          <table>
            <thead><tr><th>Screen</th><th>Path</th><th className="num">Tests</th><th className="num">P</th><th style={{ minWidth: 140 }}>Outcome</th><th className="num">Failed</th><th className="num">Blocked</th><th>Notes</th></tr></thead>
            <tbody>{s.coverage.map((c) => (
              <tr key={c.screen_id}>
                <td><span className="case-id">{c.screen_id}</span> {c.screen}</td><td className="mono muted">{c.path}</td>
                <td className="num">{c.tests}</td><td className="num">{c.mandatory}</td>
                <td>{c.tests ? <div className="inline-bar"><InlineBar b={c} /></div> : <span className="muted small">—</span>}</td>
                <td className={`num ${c.failed ? 'bad' : ''}`}>{c.failed}</td><td className="num">{c.blocked ?? 0}</td>
                <td className="small muted">{c.error ?? (c.tests ? '' : 'Not covered')}</td>
              </tr>))}</tbody>
          </table>
        </div>
      </Card>

      {!!s.duplicates?.examples?.length && (
        <Card title={`${s.duplicates.removed} duplicate proposals removed`} description="Detected by intent: same elements, data and checks.">
          <details className="small"><summary>Show examples</summary>
            <ul style={{ margin: '10px 0 0', paddingLeft: 18 }} className="muted">
              {s.duplicates.examples.map((d, i) => <li key={i}><span className="case-id">{d.screen_id}</span> “{d.title}” duplicates <b>{d.duplicate_of}</b> ({d.reason})</li>)}
            </ul></details>
        </Card>
      )}
    </div>
  )
}

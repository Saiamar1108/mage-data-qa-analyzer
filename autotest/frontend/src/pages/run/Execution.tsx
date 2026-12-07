import { useMemo, useState } from 'react'
import { fileUrl } from '../../api'
import type { Outcome, Result, RunDetail, TestCase } from '../../api'
import { duration, notRunCount, outcomeOrder } from '../../logic'
import { Badge, Button, Card, EmptyState, Icon, LevelBadge, Modal, OUTCOME, OutcomeBadge, SearchInput, Segmented, Spinner, StackedBar } from '../../ui'

type Filter = 'all' | 'failed' | 'blocked' | 'skipped' | 'passed'
const isFailed = (o: Outcome) => o === 'failed' || o === 'error'

export function Execution({ run, onCases }: { run: RunDetail; onCases: () => void }) {
  const [filter, setFilter] = useState<Filter>('all')
  const [query, setQuery] = useState('')
  const cases = useMemo(() => new Map(run.test_cases.map((c) => [c.id, c] as const)), [run.test_cases])
  const running = ['building_scripts', 'executing', 'reporting'].includes(run.stage) || (!!run.busy && run.stage !== 'exploring')

  if (!run.results.length) {
    return running
      ? <EmptyState icon="play" title="Running tests…" description={<><Spinner /> {run.message || 'Results appear when execution finishes.'}</>} />
      : <EmptyState icon="play" title="No executions yet" description="Approve test cases, then generate scripts and run them."
        action={<Button variant="primary" icon="list" onClick={onCases}>Review test cases</Button>} />
  }

  const n = (f: Filter) => run.results.filter((r) => f === 'all' || (f === 'failed' ? isFailed(r.outcome) : r.outcome === f)).length
  const q = query.trim().toLowerCase()
  const shown = [...run.results]
    .filter((r) => (filter === 'all' || (filter === 'failed' ? isFailed(r.outcome) : r.outcome === filter))
      && (!q || `${r.test_case_id} ${cases.get(r.test_case_id)?.title ?? ''} ${r.message}`.toLowerCase().includes(q)))
    .sort((a, b) => outcomeOrder(a) - outcomeOrder(b))
  const total = run.results.reduce((s, r) => s + r.duration_s, 0)
  const notRun = notRunCount(run.test_cases, run.results)

  return (
    <div className="stack">
      {running && <div className="status-bar active"><Spinner />Showing the previous execution while a new one runs.</div>}
      <Card title="Outcome" description={`${run.results.length} results · ${duration(total)} of test time${run.summary?.flaky ? ` · ${run.summary.flaky} flaky` : ''}${notRun ? ` · ${notRun} approved case${notRun === 1 ? '' : 's'} not run` : ''}. Blocked means not verified, never passed.`}>
        <StackedBar label="Test outcomes" segments={(['passed', 'failed', 'blocked', 'skipped'] as const).map((k) => ({
          key: k, label: OUTCOME[k].label, icon: OUTCOME[k].icon, color: OUTCOME[k].color,
          value: k === 'failed' ? n('failed') : run.results.filter((r) => r.outcome === k).length,
        }))} />
      </Card>
      <div className="toolbar" style={{ marginBottom: 0 }}>
        <Segmented label="Outcome" value={filter} onChange={setFilter} items={[
          { id: 'all', label: 'All', count: n('all') }, { id: 'failed', label: 'Failed', count: n('failed') },
          { id: 'blocked', label: 'Blocked', count: n('blocked') }, { id: 'skipped', label: 'Skipped', count: n('skipped') },
          { id: 'passed', label: 'Passed', count: n('passed') }]} />
        <SearchInput value={query} onChange={setQuery} placeholder="Search results" />
      </div>
      {shown.length ? (
        <div className="result-list">
          {shown.map((r) => <ResultCard key={r.test_case_id} runId={run.id} r={r} c={cases.get(r.test_case_id)} />)}
        </div>
      ) : <EmptyState icon="check" title={filter === 'failed' ? 'No failures' : 'No results match'} description="Nothing in this view." />}
    </div>
  )
}

export function ResultCard({ runId, r, c }: { runId: number; r: Result; c?: TestCase }) {
  const [zoom, setZoom] = useState(false)
  const events = r.log_events ?? []
  return (
    <article className={`result out-${r.outcome}`}>
      {r.screenshot
        ? <button className="result-shot" onClick={() => setZoom(true)} aria-label={`Open screenshot of ${r.test_case_id}`}><img src={fileUrl(runId, r.screenshot)} alt="" loading="lazy" /></button>
        : <div className="result-shot" style={{ display: 'grid', placeItems: 'center', cursor: 'default' }}><Icon name="image" size={20} className="muted" /></div>}
      <div className="result-main">
        <div className="result-head">
          <OutcomeBadge outcome={r.outcome} />
          <span className="case-id">{r.test_case_id}</span>
          <span className="result-title">{c?.title}</span>
          {c?.priority === 'P' && <Badge tone="accent">P</Badge>}
          <LevelBadge level={c?.verification_level} />
          {r.flaky && <Badge tone="warning">flaky</Badge>}
          {r.failure_kind && r.outcome !== 'passed' && <Badge>{r.failure_kind.replace(/_/g, ' ')}</Badge>}
        </div>
        <div className="result-meta">
          <span>{r.duration_s}s · {r.attempts} attempt{r.attempts === 1 ? '' : 's'}</span>
          {r.script_line && <span className="mono">test_{r.test_case_id.replace('-', '_')} line {r.script_line}</span>}
          {r.trace && <a href={fileUrl(runId, r.trace)} download><Icon name="download" size={12} /> trace.zip</a>}
          {r.attempts > 1 && <span>{r.history.map((h) => `#${h.attempt} ${h.outcome}`).join(' → ')}</span>}
        </div>
        {r.message && <div className="reason">{r.message}</div>}
        {events.length > 0 && (
          <details>
            <summary>{`Browser logs: ${Object.entries(r.log_summary ?? {}).map(([k, v]) => `${k} ${v}`).join(' · ')}`}</summary>
            <pre className="log-pre">{events.map((e) => `[${e.category}] ${e.message}${e.count > 1 ? ` (x${e.count})` : ''}`).join('\n')}</pre>
          </details>
        )}
      </div>
      {r.screenshot && (
        <Modal open={zoom} onClose={() => setZoom(false)} size="xl" title={`${r.test_case_id} screenshot`} description={c?.title}
          footer={<><a className="btn btn-secondary" href={fileUrl(runId, r.screenshot)} target="_blank" rel="noreferrer"><Icon name="external" />Open original</a><Button onClick={() => setZoom(false)}>Close</Button></>}>
          <img className="shot-full" src={fileUrl(runId, r.screenshot)} alt={`Screenshot after ${r.test_case_id}`} />
        </Modal>
      )}
    </article>
  )
}

import { useCallback, useEffect, useState } from 'react'
import { api, exportUrl, fileUrl } from '../api'
import type { RunDetail, Stage } from '../api'
import { countsFromResults, hostOf, isLegacy, notRunCount, relativeTime, writeModeLabel } from '../logic'
import type { RunTab } from '../logic'
import { Button, Callout, EmptyState, Icon, PageHeader, PageSkeleton, Spinner, StageBadge, Tabs, useToast } from '../ui'
import type { IconName } from '../ui'
import { Cases } from './run/Cases'
import { Execution } from './run/Execution'
import { Explorer } from './run/Explorer'
import { Logs } from './run/Logs'
import { Report } from './run/Report'
import { SheetCompare } from './run/SheetCompare'
import { ConnectionsPanel } from './run/Connections'

const ACTIVE: Stage[] = ['queued', 'exploring', 'generating', 'building_scripts', 'executing', 'reporting']
const FLOW: { stage: Stage[]; label: string; icon: IconName }[] = [
  { stage: ['queued', 'exploring'], label: 'Explore', icon: 'globe' },
  { stage: ['generating'], label: 'Generate', icon: 'sparkle' },
  { stage: ['awaiting_review'], label: 'Review', icon: 'list' },
  { stage: ['building_scripts'], label: 'Scripts', icon: 'code' },
  { stage: ['executing'], label: 'Execute', icon: 'play' },
  { stage: ['reporting', 'completed'], label: 'Report', icon: 'chart' },
]

function defaultTab(stage: Stage): RunTab {
  if (stage === 'completed') return 'report'
  if (['building_scripts', 'executing', 'reporting'].includes(stage)) return 'execution'
  if (['queued', 'exploring'].includes(stage)) return 'explorer'
  return 'cases'
}

export function RunPage({ runId, tab, onChange, onTab }: { runId: number; tab?: RunTab; onChange: () => void; onTab: (t: RunTab) => void }) {
  const [run, setRun] = useState<RunDetail | null>(null)
  const [error, setError] = useState('')
  const [refreshing, setRefreshing] = useState(false)
  const [cancelling, setCancelling] = useState(false)
  const toast = useToast()

  const load = useCallback(() => api.run(runId).then((r) => { setRun(r); setError('') })
    .catch((e) => setError(e.message)), [runId])

  useEffect(() => { setRun(null); setError(''); load() }, [load])
  useEffect(() => {
    if (!run) return
    const active = ACTIVE.includes(run.stage) || run.busy
    if (!active) return
    const t = setTimeout(() => { load(); onChange() }, 1500)
    return () => clearTimeout(t)
  }, [run, load, onChange])

  if (!run) {
    if (error) {
      return (
        <div className="page">
          <EmptyState icon="alert" title={`Run #${runId} could not be loaded`} description={error}
            action={<div className="row"><Button icon="refresh" onClick={load}>Try again</Button><a className="btn btn-ghost" href="#/">Back to overview</a></div>} />
        </div>
      )
    }
    return <PageSkeleton />
  }

  const active = ACTIVE.includes(run.stage) || !!run.busy
  const current = tab ?? defaultTab(run.stage)
  const hasReport = !!run.results.length && !!run.summary?.coverage
  const approved = run.test_cases.filter((c) => c.status === 'approved').length
  const job = run.job
  const stopping = !!job?.cancel_requested
  const cancel = async () => {
    setCancelling(true)
    try {
      const r = await api.cancel(run.id)
      toast({ tone: 'success', title: r.outcome === 'cancelled' ? 'Cancelled' : 'Cancelling…',
        text: r.outcome === 'cancelling' ? 'The browser and test processes are being stopped.' : undefined })
      await load(); onChange()
    } catch (e) { toast({ tone: 'danger', title: 'Could not cancel', text: (e as Error).message }) } finally { setCancelling(false) }
  }

  return (
    <div className="page">
      <PageHeader
        eyebrow={<><a href="#/">Overview</a><Icon name="chevronRight" size={12} />Run #{run.id}</>}
        title={<>{hostOf(run.url)} <StageBadge stage={run.stage} busy={active} /></>}
        description={
          <span className="chips">
            <a className="chip" href={run.url} target="_blank" rel="noreferrer"><Icon name="external" size={13} /><span className="ellipsis" style={{ maxWidth: 340 }}>{run.url}</span></a>
            <span className="chip"><Icon name={run.ai_mode === 'gemini' ? 'sparkle' : 'list'} size={13} />{run.ai_mode === 'gemini' ? 'Gemini' : 'Rule-based'}</span>
            <span className="chip"><Icon name="layers" size={13} />Up to {run.max_screens} screens</span>
            <span className="chip"><Icon name="shield" size={13} />{isLegacy(run.summary) && !run.options?.write_scope?.length ? 'Mode not recorded' : writeModeLabel(run.options)}</span>
            {run.session_id && <span className="chip"><Icon name="lock" size={13} />Logged-in session</span>}
            <span className="chip" title={run.created_at}><Icon name="clock" size={13} />Started {relativeTime(run.created_at)}</span>
          </span>
        }
        actions={
          <>
            {job && <Button icon="slash" loading={cancelling} disabled={stopping} onClick={cancel}
              title={job.state === 'queued' ? 'Remove this stage from the queue' : 'Stop this stage; partial results are discarded'}>
              {stopping ? 'Cancelling…' : job.state === 'queued' ? 'Cancel (queued)' : 'Cancel'}</Button>}
            <Button icon="refresh" loading={refreshing} onClick={async () => { setRefreshing(true); await load(); onChange(); setRefreshing(false) }}>Refresh</Button>
            {hasReport && <a className="btn btn-secondary" href={fileUrl(run.id, 'report.html')} target="_blank" rel="noreferrer"><Icon name="external" />HTML report</a>}
            {run.test_cases.length > 0 && <a className="btn btn-secondary" href={exportUrl(run.id)} download><Icon name="download" />Export to Excel</a>}
            {run.stage === 'awaiting_review' && current !== 'cases' && <Button variant="primary" icon="list" onClick={() => onTab('cases')}>Review {run.test_cases.length} cases</Button>}
          </>
        }
      />

      <Pipeline run={run} />
      <div className={`status-bar ${active ? 'active' : ''} ${run.stage === 'failed' ? 'failed' : ''}`} role="status">
        {active ? <Spinner /> : <Icon name={run.stage === 'failed' ? 'alert' : run.stage === 'completed' ? 'check' : 'info'} />}
        <span className="pre">{run.error || (run.stage === 'completed' && run.results.length ? completedText(run) : run.message) || 'Waiting…'}</span>
        {job?.state === 'queued' && <><span className="spacer" /><span className="small muted nowrap">Queue position {job.position ?? '?'}</span></>}
        {run.stage === 'awaiting_review' && <span className="spacer" />}
        {run.stage === 'awaiting_review' && <span className="small muted nowrap">{approved} of {run.test_cases.length} approved</span>}
      </div>
      {active && <div className="progress" aria-hidden="true"><span /></div>}
      {isLegacy(run.summary) && <div className="banner"><Callout tone="warning" title="Legacy results">These results were recorded by an earlier AutoTest version that did not separate blocked (unverified) checks from passes, so some passes may not have verified their outcome. Re-run this target for current results.</Callout></div>}
      {error && <div className="banner"><Callout tone="warning" title="Could not refresh this run">{error}</Callout></div>}
      {run.test_cases.length > 0 && !active && <SheetCompare run={run} />}
      {!active && <ConnectionsPanel key={run.id} runId={run.id} busy={!!run.busy} onChange={() => { load(); onChange() }} />}

      <Tabs value={current} onChange={onTab} items={[
        { id: 'explorer', label: 'Explorer', icon: 'globe', count: run.screens.length },
        { id: 'cases', label: 'Test cases', icon: 'list', count: run.test_cases.length },
        { id: 'execution', label: 'Execution', icon: 'play', count: run.results.length || undefined },
        { id: 'report', label: 'Report', icon: 'chart' },
        { id: 'logs', label: 'Script & logs', icon: 'terminal' },
      ]} />
      {current === 'explorer' && <Explorer run={run} onCases={() => onTab('cases')} />}
      {current === 'cases' && <Cases run={run} reload={load} disabled={active} onExecuted={() => { onChange(); onTab('execution') }} />}
      {current === 'execution' && <Execution run={run} onCases={() => onTab('cases')} />}
      {current === 'report' && <Report run={run} onCases={() => onTab('cases')} />}
      {current === 'logs' && <Logs run={run} />}
    </div>
  )
}

/** Plain outcome sentence computed from the stored results (no percentages). */
function completedText(run: RunDetail) {
  const c = countsFromResults(run.results)
  const notRun = notRunCount(run.test_cases, run.results)
  const blocked = isLegacy(run.summary) ? 'blocked not tracked' : `${c.blocked} blocked (not verified)`
  return [`Executed ${c.executed}: ${c.passed} passed, ${c.failed} failed, ${blocked}, ${c.skipped} skipped`,
    notRun ? `${notRun} approved not run` : ''].filter(Boolean).join(' · ')
}

function Pipeline({ run }: { run: RunDetail }) {
  const idx = FLOW.findIndex((f) => f.stage.includes(run.stage))
  // A failed run has no stage index: infer progress from what exists.
  const failedAt = run.stage !== 'failed' ? -1
    : !run.screens.length ? 0 : !run.test_cases.length ? 1 : run.results.length ? 5 : 3
  return (
    <ol className="pipeline" aria-label="Run progress">
      {FLOW.map((f, i) => {
        const done = run.stage === 'completed' || (failedAt < 0 ? i < idx : i < failedAt)
        const state = done ? 'done' : i === failedAt ? 'failed' : i === idx ? 'current' : ''
        return (
          <li key={f.label} style={{ display: 'contents' }}>
            {i > 0 && <span className={`pipe-line ${done ? 'done' : ''}`} />}
            <span className={`pipe-step ${state}`} aria-current={state === 'current' ? 'step' : undefined}>
              <span className="pipe-dot">{done ? <Icon name="check" size={12} /> : state === 'failed' ? <Icon name="x" size={12} /> : <Icon name={f.icon} size={12} />}</span>
              {f.label}
            </span>
          </li>
        )
      })}
    </ol>
  )
}

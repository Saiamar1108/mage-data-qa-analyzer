import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { Alert, MonitorStatus, ScheduleOutcome } from '../api'
import { formatBytes, hostOf, relativeTime, routeHref, untilTime } from '../logic'
import { Badge, Button, Callout, Card, EmptyState, PageHeader, PageSkeleton, Stat, StageBadge, useToast } from '../ui'
import { OutcomeLine } from './Schedules'

const ALERT_TONE: Record<Alert['level'], 'danger' | 'warning' | 'info'> = { critical: 'danger', warning: 'warning', info: 'info' }

export function MonitorPage() {
  const toast = useToast()
  const [st, setSt] = useState<MonitorStatus | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const reload = useCallback(() => {
    api.monitor().then((s) => { setSt(s); setError('') }).catch((e) => setError((e as Error).message))
  }, [])
  useEffect(() => {
    reload()
    const t = window.setInterval(reload, 30000)
    return () => window.clearInterval(t)
  }, [reload])

  const backupNow = async () => {
    setBusy(true)
    try {
      const b = await api.createBackup()
      toast({ tone: b.ok ? 'success' : 'danger', title: b.ok ? `Backup ${b.name} written` : 'Backup failed its integrity check', text: b.integrity })
      reload()
    } catch (e) { toast({ tone: 'danger', title: 'Backup failed', text: (e as Error).message }) }
    finally { setBusy(false) }
  }

  const header = <PageHeader title="Monitoring" description="AutoTest's own health: database, disk, backups, scheduler, queue, and the sites scheduled runs test. Refreshes every 30 s."
    actions={<Button icon="refresh" onClick={reload}>Refresh</Button>} />
  if (!st) return <div className="page">{header}{error ? <Callout tone="danger" title="Monitoring is not available">{error}</Callout> : <PageSkeleton />}</div>

  const b = st.backups
  const problems = st.alerts.filter((a) => a.level !== 'info')
  return (
    <div className="page">
      {header}
      {problems.length ? (
        <div className="stack" style={{ gap: 8 }}>
          {st.alerts.map((a) => <Callout key={a.key} tone={ALERT_TONE[a.level]} title={a.level === 'critical' ? 'Critical' : a.level === 'warning' ? 'Warning' : 'Note'}>{a.message}</Callout>)}
        </div>
      ) : <Callout tone="success" title="All checks are fine">{st.alerts.map((a) => a.message).join(' ') || `Checked ${relativeTime(st.checked_at)}.`}</Callout>}

      <div className="section-gap" />
      <div className="stat-grid">
        <Stat icon="shield" label="Last good backup" value={b.latest_good ? relativeTime(b.latest_good.created_at) : 'None'}
          tone={!b.latest_good || (b.latest_good_age_h ?? 0) > 26 ? 'warning' : undefined}
          hint={b.enabled ? `Daily at ${b.time}, ${b.count} kept of ${b.keep}` : 'Daily backups are off'} />
        <Stat icon="clock" label="Scheduler" value={!st.scheduler.enabled ? 'Off' : st.scheduler.heartbeat ? 'Running' : 'Not started'}
          tone={st.scheduler.enabled && (st.scheduler.heartbeat_age_min ?? 99) > 5 ? 'danger' : undefined}
          hint={st.scheduler.heartbeat ? `Last tick ${relativeTime(st.scheduler.heartbeat)}` : undefined} />
        <Stat icon="layers" label="Queue" value={`${st.queue.running} running · ${st.queue.queued} waiting`}
          hint={st.queue.oldest_queued_age_s ? `Oldest waiting ${Math.round(st.queue.oldest_queued_age_s / 60)} min` : `Up to ${st.queue.max_running} at a time`} />
        <Stat icon="code" label="Storage" value={`${st.disk.free_gb} GB free`} tone={st.disk.free_gb < 5 ? 'warning' : undefined}
          hint={`Database ${formatBytes(st.database.bytes)} · data ${formatBytes(st.disk.data_bytes)} · schema v${st.database.schema_version}`} />
      </div>

      <div className="section-gap" />
      <div className="split">
        <Card flush title="Scheduled runs" description="Last result of each schedule, compared with the run before it.">
          {!st.schedules.length ? <div style={{ padding: 20 }}><EmptyState icon="clock" title="No schedules" action={<a className="btn" href="#/schedules">Add a schedule</a>} /></div>
            : <div className="table-wrap"><table>
              <thead><tr><th>Schedule</th><th>Next</th><th>Last result</th></tr></thead>
              <tbody>{st.schedules.map((s) => (
                <tr key={s.id}>
                  <td><b>{s.name}</b><div className="small muted">{s.when}</div></td>
                  <td className="small">{!s.enabled ? <Badge>Paused</Badge> : s.running ? <Badge tone="info">Running</Badge>
                    : s.overdue ? <Badge tone="warning">Overdue</Badge> : untilTime(s.next_run_at)}</td>
                  <td><OutcomeLine out={'status' in s.last ? (s.last as ScheduleOutcome) : null} /></td>
                </tr>))}</tbody></table></div>}
        </Card>
        <Card flush title="Targets" description="Whether each scheduled site answers on its port (connection only; no request is sent).">
          {!st.targets.length ? <div style={{ padding: 20 }} className="muted small">No enabled schedules, so no targets to check.</div>
            : <div className="table-wrap"><table>
              <thead><tr><th>Site</th><th>Status</th></tr></thead>
              <tbody>{st.targets.map((t) => (
                <tr key={t.origin}>
                  <td><b>{hostOf(t.origin)}</b><div className="small muted">{t.schedules.join(', ')}</div></td>
                  <td>{t.ok ? <Badge tone="success">Answers · {t.ms} ms</Badge> : <Badge tone="danger">No answer ({t.error})</Badge>}</td>
                </tr>))}</tbody></table></div>}
        </Card>
      </div>

      <div className="section-gap" />
      <div className="split">
        <Card flush title="Recent runs">
          <div className="table-wrap"><table>
            <thead><tr><th>Run</th><th>Stage</th><th className="num">Passed</th><th className="num">Failed</th><th className="num">Blocked</th><th className="num">Flaky</th></tr></thead>
            <tbody>{st.recent_runs.map((r) => (
              <tr key={r.id}>
                <td><a className="mono" href={routeHref({ page: 'run', id: r.id })}>#{r.id}</a> <span className="small muted">{hostOf(r.url)} · {relativeTime(r.created_at)}</span>
                  {r.scheduled && <> <Badge tone="info">scheduled</Badge></>}</td>
                <td><StageBadge stage={r.stage} /></td>
                <td className="num">{r.passed ?? '—'}</td>
                <td className={`num ${r.failed ? 'bad' : ''}`}>{r.failed ?? '—'}</td>
                <td className="num">{r.blocked ?? '—'}</td>
                <td className="num">{r.flaky ?? '—'}</td>
              </tr>))}</tbody></table></div>
        </Card>
        <Card flush title="Backups" description="Database, encrypted saved logins and the key that decrypts them. Keep backups as private as the data folder."
          actions={<Button size="sm" icon="download" loading={busy} onClick={backupNow}>Back up now</Button>}>
          {!b.items.length ? <div style={{ padding: 20 }} className="muted small">No backups yet.</div>
            : <div className="table-wrap"><table>
              <thead><tr><th>Backup</th><th>Check</th><th className="num">Runs</th><th className="num">Size</th></tr></thead>
              <tbody>{b.items.map((x) => (
                <tr key={x.name}>
                  <td className="mono small">{x.name}<div className="muted">{x.reason}{x.includes_key ? ' · with key' : ' · without key'}</div></td>
                  <td>{x.ok ? <Badge tone="success">ok</Badge> : <Badge tone="danger" title={x.integrity}>failed</Badge>}</td>
                  <td className="num">{x.runs}</td>
                  <td className="num">{formatBytes(x.db_bytes)}</td>
                </tr>))}</tbody></table></div>}
          <p className="small muted" style={{ padding: '0 16px 12px' }}>Restore with the server stopped: <code>python -m app.backup restore data/backups/&lt;name&gt;</code></p>
        </Card>
      </div>
    </div>
  )
}

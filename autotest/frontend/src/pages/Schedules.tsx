import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { Cadence, Credential, Run, Schedule, ScheduleInput, ScheduleOutcome } from '../api'
import { hostOf, relativeTime, routeHref, untilTime } from '../logic'
import { Badge, Button, Callout, Card, EmptyState, IconButton, Modal, PageHeader, Spinner, useToast } from '../ui'
import type { Tone } from '../ui'

const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
const OUTCOME_TONE: Record<ScheduleOutcome['status'], Tone> = { passed: 'success', failed: 'danger', error: 'danger', review: 'warning' }
const OUTCOME_LABEL: Record<ScheduleOutcome['status'], string> = { passed: 'Passed', failed: 'Failures', error: 'Did not run', review: 'Needs review' }

const blank = (): ScheduleInput => ({
  name: '', kind: 'rerun', enabled: true, cadence: { every: 'weekday', time: '06:00', weekday: 0, hours: 6 },
  run_id: null, url: '', ai_mode: 'rule', coverage: 'full', write_mode: 'read_only', test_env_confirmed: false,
  authorized: false, auto_approve: false, credential_id: null,
})

const fromSchedule = (s: Schedule): ScheduleInput => ({
  name: s.name, kind: s.kind, enabled: s.enabled, cadence: { weekday: 0, hours: 6, time: '06:00', ...s.cadence },
  run_id: s.config.run_id ?? null, url: s.config.url ?? '', ai_mode: (s.config.ai_mode as 'rule' | 'gemini') ?? 'rule',
  coverage: (s.config.coverage as 'standard' | 'full') ?? 'full', write_mode: (s.config.write_mode as 'read_only' | 'test_env') ?? 'read_only',
  test_env_confirmed: !!s.config.test_env_confirmed, authorized: s.kind === 'full', auto_approve: !!s.config.auto_approve,
  credential_id: s.config.credential_id ?? null,
})

/** Only the fields the chosen cadence uses are sent. */
const cadenceOf = (c: Cadence): Cadence => c.every === 'hours' ? { every: 'hours', hours: Number(c.hours) || 6 }
  : c.every === 'week' ? { every: 'week', time: c.time, weekday: Number(c.weekday) || 0 } : { every: c.every, time: c.time }

export function OutcomeLine({ out }: { out: ScheduleOutcome | null | undefined }) {
  if (!out || !out.status) return <span className="muted small">Not run yet</span>
  return (
    <div className="stack" style={{ gap: 2 }}>
      <div className="row">
        <Badge tone={OUTCOME_TONE[out.status]}>{OUTCOME_LABEL[out.status]}</Badge>
        {out.run_id ? <a className="mono small" href={routeHref({ page: 'run', id: out.run_id, tab: out.status === 'review' ? undefined : 'report' })}>#{out.run_id}</a> : null}
        <span className="muted small">{relativeTime(out.at)}</span>
      </div>
      {out.message && <span className="small">{out.message}</span>}
      {!!out.new_failures?.length && <span className="small bad">Newly failing: {out.new_failures.slice(0, 8).join(', ')}{out.new_failures.length > 8 ? '…' : ''}</span>}
    </div>
  )
}

export function SchedulesPage({ runs }: { runs: Run[] | null }) {
  const toast = useToast()
  const [items, setItems] = useState<Schedule[] | null>(null)
  const [creds, setCreds] = useState<Credential[]>([])
  const [editing, setEditing] = useState<{ id: number | null; form: ScheduleInput } | null>(null)
  const [confirm, setConfirm] = useState<Schedule | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState<string | null>(null)
  const reload = useCallback(() => { api.schedules().then(setItems).catch(() => setItems([])) }, [])
  useEffect(() => {
    reload()
    api.credentials().then((c) => setCreds(c.filter((x) => x.purpose === 'Login'))).catch(() => {})
    const t = window.setInterval(reload, 15000)
    return () => window.clearInterval(t)
  }, [reload])

  const reviewed = (runs ?? []).filter((r) => r.stage === 'completed' || r.stage === 'awaiting_review')
  const act = async (key: string, fn: () => Promise<unknown>, done: string) => {
    setError(''); setBusy(key)
    try { await fn(); reload(); toast({ tone: 'success', title: done }); return true }
    catch (e) { const m = (e as Error).message; setError(m); toast({ tone: 'danger', title: 'Action failed', text: m }); return false }
    finally { setBusy(null) }
  }
  const save = async () => {
    const { id, form } = editing!
    const body = { ...form, cadence: cadenceOf(form.cadence), authorized: form.kind === 'full' ? form.authorized : false }
    const ok = await act('save', () => (id ? api.updateSchedule(id, body) : api.createSchedule(body)), id ? 'Schedule updated' : 'Schedule created')
    if (ok) setEditing(null)
  }
  const set = (patch: Partial<ScheduleInput>) => setEditing((e) => e && { ...e, form: { ...e.form, ...patch } })
  const setCad = (patch: Partial<Cadence>) => setEditing((e) => e && { ...e, form: { ...e.form, cadence: { ...e.form.cadence, ...patch } } })
  const f = editing?.form

  return (
    <div className="page">
      <PageHeader title="Schedules" description="Run approved tests again on a timetable (regression), or explore a site afresh. Times are the server's local time."
        actions={<Button variant="primary" icon="plus" onClick={() => { setError(''); setEditing({ id: null, form: blank() }) }}>New schedule</Button>} />
      <Card flush>
        {items === null ? <div style={{ padding: 20 }}><Spinner /></div>
          : !items.length ? <div style={{ padding: 20 }}><EmptyState icon="clock" title="No schedules yet"
            description="A re-run schedule runs the test cases you approved in a run again, for example every weekday morning, and reports tests that passed before and fail now." /></div>
          : <div className="table-wrap"><table>
            <thead><tr><th>Schedule</th><th>When</th><th>Next</th><th>Last result</th><th /></tr></thead>
            <tbody>{items.map((s) => (
              <tr key={s.id}>
                <td>
                  <div className="row"><b>{s.name}</b>{!s.enabled && <Badge>Paused</Badge>}{s.pending && <Badge tone="info">Running</Badge>}</div>
                  <div className="small muted">{s.kind === 'rerun' ? `Approved cases of run #${s.config.run_id}`
                    : `Explore ${hostOf(s.config.url ?? '')} · ${s.config.coverage} · ${s.config.auto_approve ? 'approved by schedule' : 'waits for review'}`}
                    {s.config.credential_id ? ' · signs in first' : ''}</div>
                </td>
                <td className="small">{s.when}</td>
                <td className="small">{s.enabled ? untilTime(s.next_run_at) : '—'}</td>
                <td><OutcomeLine out={s.last_outcome} /></td>
                <td><div className="row" style={{ justifyContent: 'flex-end' }}>
                  <Button size="sm" icon="play" disabled={!!s.pending} loading={busy === `run-${s.id}`}
                    onClick={() => act(`run-${s.id}`, () => api.runSchedule(s.id), 'Started')}>Run now</Button>
                  <Button size="sm" icon="edit" onClick={() => { setError(''); setEditing({ id: s.id, form: fromSchedule(s) }) }}>Edit</Button>
                  <IconButton icon="trash" label={`Delete ${s.name}`} onClick={() => setConfirm(s)} />
                </div></td>
              </tr>))}
            </tbody></table></div>}
      </Card>

      <Modal open={!!editing} onClose={() => setEditing(null)} title={editing?.id ? 'Edit schedule' : 'New schedule'} size="lg"
        footer={<><Button onClick={() => setEditing(null)}>Cancel</Button>
          <Button variant="primary" icon="check" loading={busy === 'save'} onClick={save}>Save</Button></>}>
        {f && <div className="stack">
          <label className="field"><span className="field-label">Name</span>
            <input value={f.name} onChange={(e) => set({ name: e.target.value })} placeholder="Mage nightly regression" /></label>
          <div className="row" role="radiogroup" aria-label="What runs">
            <label className="check"><input type="radio" checked={f.kind === 'rerun'} onChange={() => set({ kind: 'rerun' })} /><span>Re-run approved tests</span></label>
            <label className="check"><input type="radio" checked={f.kind === 'full'} onChange={() => set({ kind: 'full' })} /><span>Explore and generate</span></label>
          </div>
          {f.kind === 'rerun' ? (
            <label className="field"><span className="field-label">Run whose approved test cases run again</span>
              <select value={f.run_id ?? ''} onChange={(e) => set({ run_id: e.target.value ? Number(e.target.value) : null })}>
                <option value="">Choose a run…</option>
                {reviewed.map((r) => <option key={r.id} value={r.id}>#{r.id} · {hostOf(r.url)} · {r.stage === 'completed' ? 'executed' : 'reviewed'}</option>)}
              </select></label>
          ) : <>
            <label className="field"><span className="field-label">Site URL</span>
              <input value={f.url} onChange={(e) => set({ url: e.target.value })} placeholder="https://staging.example.com/" /></label>
            <div className="row">
              <label className="field"><span className="field-label">Coverage</span>
                <select value={f.coverage} onChange={(e) => set({ coverage: e.target.value as 'standard' | 'full' })}>
                  <option value="full">Full</option><option value="standard">Standard</option></select></label>
              <label className="field"><span className="field-label">Generator</span>
                <select value={f.ai_mode} onChange={(e) => set({ ai_mode: e.target.value as 'rule' | 'gemini' })}>
                  <option value="rule">Rules</option><option value="gemini">Gemini + rules</option></select></label>
              <label className="field"><span className="field-label">Writes</span>
                <select value={f.write_mode} onChange={(e) => set({ write_mode: e.target.value as 'read_only' | 'test_env' })}>
                  <option value="read_only">Read-only</option><option value="test_env">Test environment (own records)</option></select></label>
            </div>
            {f.write_mode === 'test_env' && <label className="check"><input type="checkbox" checked={!!f.test_env_confirmed}
              onChange={(e) => set({ test_env_confirmed: e.target.checked })} /><span>This is a test environment: AutoTest may create, edit and delete its own autotest-… records.</span></label>}
            <label className="check"><input type="checkbox" checked={!!f.auto_approve} onChange={(e) => set({ auto_approve: e.target.checked })} />
              <span>Approve the generated automated cases and run them (the run is marked "approved by schedule"). Otherwise the run waits for your review.</span></label>
            <label className="check"><input type="checkbox" checked={!!f.authorized} onChange={(e) => set({ authorized: e.target.checked })} />
              <span>I am authorized to test this website.</span></label>
          </>}
          <label className="field"><span className="field-label">Sign in first with</span>
            <select value={f.credential_id ?? ''} onChange={(e) => set({ credential_id: e.target.value || null })}>
              <option value="">{f.kind === 'rerun' ? "The run's own session" : 'No sign-in'}</option>
              {creds.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select></label>
          <div className="row">
            <label className="field"><span className="field-label">Repeat</span>
              <select value={f.cadence.every} onChange={(e) => setCad({ every: e.target.value as Cadence['every'] })}>
                <option value="weekday">Monday to Friday</option><option value="day">Every day</option>
                <option value="week">Once a week</option><option value="hours">Every N hours</option></select></label>
            {f.cadence.every === 'hours'
              ? <label className="field"><span className="field-label">Hours</span>
                <input type="number" min={1} max={168} value={f.cadence.hours ?? 6} onChange={(e) => setCad({ hours: Number(e.target.value) })} /></label>
              : <label className="field"><span className="field-label">At</span>
                <input type="time" value={f.cadence.time ?? '06:00'} onChange={(e) => setCad({ time: e.target.value })} /></label>}
            {f.cadence.every === 'week' && <label className="field"><span className="field-label">Day</span>
              <select value={f.cadence.weekday ?? 0} onChange={(e) => setCad({ weekday: Number(e.target.value) })}>
                {DAYS.map((d, i) => <option key={d} value={i}>{d}</option>)}</select></label>}
          </div>
          <label className="check"><input type="checkbox" checked={f.enabled} onChange={(e) => set({ enabled: e.target.checked })} /><span>Enabled</span></label>
          {error && <Callout tone="danger" title="Could not save">{error}</Callout>}
        </div>}
      </Modal>

      <Modal open={!!confirm} onClose={() => setConfirm(null)} title="Delete this schedule?" description={confirm?.name ?? ''}
        footer={<><Button onClick={() => setConfirm(null)}>Cancel</Button>
          <Button variant="danger" icon="trash" loading={!!confirm && busy === `delete-${confirm.id}`}
            onClick={async () => { const s = confirm!; await act(`delete-${s.id}`, () => api.deleteSchedule(s.id), 'Schedule deleted'); setConfirm(null) }}>Delete</Button></>}>
        <p className="muted">Runs it already started are kept.</p>
      </Modal>
    </div>
  )
}

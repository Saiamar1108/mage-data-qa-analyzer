import { useEffect, useMemo, useState } from 'react'
import { api } from '../../api'
import type { Element, Result, Review, RunDetail, Screen, Step, TestCase } from '../../api'
import { describeStep } from '../../logic'
import { Badge, Button, Callout, Card, EmptyState, Icon, LevelBadge, Modal, OutcomeBadge, SearchInput, Segmented, Spinner, useToast } from '../../ui'

type StatusFilter = 'all' | Review

const SOURCE_LABEL: Record<string, string> = {
  gemini: 'Gemini', heuristic: 'Rule-based', manual: 'Manual', connection: 'Saved details', lifecycle: 'Test environment',
}

export function Cases({ run, reload, disabled, onExecuted }: { run: RunDetail; reload: () => Promise<void> | void; disabled: boolean; onExecuted: () => void }) {
  const toast = useToast()
  const [screen, setScreen] = useState('all')
  const [func, setFunc] = useState('all')
  const [status, setStatus] = useState<StatusFilter>('all')
  const [query, setQuery] = useState('')
  const [automation, setAutomation] = useState<'all' | 'automated' | 'manual'>('all')
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const [editing, setEditing] = useState<TestCase | null>(null)
  const [error, setError] = useState('')
  const [pending, setPending] = useState<string | null>(null)
  // row controls (a Delete in every row) are named by their label in manual cases
  const els = useMemo(() => new Map(run.screens.flatMap((s) => [...s.elements,
    ...(s.unlocated ?? []).map((u) => ({ id: u.id, kind: u.kind, label: u.count && u.count > 1 ? `${u.label} (one per row, ${u.count} rows)` : u.label } as Element))]
    .map((e) => [e.id, e] as const))), [run.screens])
  const screens = useMemo(() => new Map(run.screens.map((s) => [s.id, s] as const)), [run.screens])
  const results = useMemo(() => new Map(run.results.map((r) => [r.test_case_id, r] as const)), [run.results])
  const functions = useMemo(() => [...new Set(run.test_cases.map((c) => c.functionality || 'Other'))].sort(), [run.test_cases])
  const q = query.trim().toLowerCase()
  const cases = run.test_cases.filter((c) => (screen === 'all' || c.screen_id === screen)
    && (func === 'all' || (c.functionality || 'Other') === func)
    && (status === 'all' || c.status === status)
    && (automation === 'all' || (c.automation ?? 'automated') === automation)
    && (!q || `${c.id} ${c.title} ${c.category} ${c.expected_result}`.toLowerCase().includes(q)))
  const writes = run.test_cases.filter((c) => c.requires_writes && c.automation !== 'manual').length
  const manualCount = run.test_cases.filter((c) => c.automation === 'manual').length
  const readOnly = !run.options?.write_scope?.length && run.options?.write_mode !== 'test_env'
  const approvedAll = run.test_cases.filter((c) => c.status === 'approved')
  const approved = approvedAll.filter((c) => c.automation !== 'manual').length  // what will actually run
  const approvedManual = approvedAll.length - approved
  const mandatory = run.test_cases.filter((c) => c.priority === 'P')
  const canEdit = !disabled && ['awaiting_review', 'completed', 'failed'].includes(run.stage)
  const byStatus = (s: StatusFilter) => run.test_cases.filter((c) => s === 'all' || c.status === s).length

  const act = async (key: string, fn: () => Promise<unknown>, done?: string) => {
    setError(''); setPending(key)
    try { await fn(); await reload(); if (done) toast({ tone: 'success', title: done }) }
    catch (e) { const m = (e as Error).message; setError(m); toast({ tone: 'danger', title: 'Action failed', text: m }) }
    finally { setPending(null) }
  }
  const setBulk = (st: Review, ids: string[] | undefined, label: string) => act(`bulk-${label}`, () => api.bulkStatus(run.id, st, ids), label)

  if (!run.test_cases.length) {
    const generating = ['queued', 'exploring', 'generating'].includes(run.stage)
    return <EmptyState icon="list" title={generating ? 'Generating test cases…' : 'No test cases'}
      description={generating ? <><Spinner /> Test cases appear after exploration and generation.</> : run.error || 'Generation produced no valid cases for this run.'} />
  }

  const toggle = (id: string) => setExpanded((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n })
  const allOpen = cases.length > 0 && cases.every((c) => expanded.has(c.id))

  return (
    <div>
      <GenerationInfo run={run} />
      {readOnly && writes > 0 && (
        <div className="banner"><Callout tone="warning" title={`${writes} case${writes === 1 ? '' : 's'} change server state`}>
          This run is read-only, so they will be reported as <b>blocked</b> (not verified). Start a run in approved write mode against a test environment to verify them.
        </Callout></div>
      )}
      {error && <div className="banner"><Callout tone="danger" title="Could not update test cases">{error}</Callout></div>}

      <Card flush>
        <div className="toolbar" style={{ padding: '14px 16px 0' }}>
          <SearchInput value={query} onChange={setQuery} placeholder="Search cases" />
          <select value={screen} onChange={(e) => setScreen(e.target.value)} aria-label="Screen">
            <option value="all">All screens</option>
            {run.screens.map((s) => <option key={s.id} value={s.id}>{s.id} {s.name}</option>)}
          </select>
          <select value={func} onChange={(e) => setFunc(e.target.value)} aria-label="Functionality">
            <option value="all">All functionality</option>
            {functions.map((f) => <option key={f} value={f}>{f}</option>)}
          </select>
          {manualCount > 0 && (
            <select value={automation} onChange={(e) => setAutomation(e.target.value as typeof automation)} aria-label="Automation">
              <option value="all">Automated and manual</option>
              <option value="automated">Automated only</option>
              <option value="manual">Manual only ({manualCount})</option>
            </select>)}
          <Segmented label="Review status" value={status} onChange={setStatus} items={[
            { id: 'all', label: 'All', count: byStatus('all') }, { id: 'pending', label: 'Pending', count: byStatus('pending') },
            { id: 'approved', label: 'Approved', count: byStatus('approved') }, { id: 'rejected', label: 'Rejected', count: byStatus('rejected') }]} />
        </div>
        <div className="toolbar" style={{ padding: '0 16px 12px', borderBottom: '1px solid var(--border)', marginBottom: 0 }}>
          <Button size="sm" icon="check" disabled={!canEdit} loading={pending === 'bulk-All cases approved'} onClick={() => setBulk('approved', undefined, 'All cases approved')}>Approve all</Button>
          <Button size="sm" disabled={!canEdit || !mandatory.length} loading={pending === 'bulk-Mandatory cases approved'}
            onClick={() => setBulk('approved', mandatory.map((c) => c.id), 'Mandatory cases approved')}>Approve mandatory (P)</Button>
          <Button size="sm" variant="ghost" disabled={!canEdit} loading={pending === 'bulk-Review reset'} onClick={() => setBulk('pending', undefined, 'Review reset')}>Reset</Button>
          <span className="spacer" />
          <span className="small muted">{cases.length} shown</span>
          <Button size="sm" variant="ghost" icon={allOpen ? 'chevronDown' : 'chevronRight'} onClick={() => setExpanded(allOpen ? new Set() : new Set(cases.map((c) => c.id)))}>
            {allOpen ? 'Collapse all' : 'Expand all'}</Button>
        </div>
        {cases.length ? (
          <div className="case-list">
            {cases.map((c) => (
              <CaseRow key={c.id} c={c} result={results.get(c.id)} screen={screens.get(c.screen_id)} els={els} screens={screens}
                canEdit={canEdit} open={expanded.has(c.id)} busy={pending === c.id} onToggle={() => toggle(c.id)} onEdit={() => setEditing(c)}
                onUpdate={(body) => act(c.id, () => api.updateCase(run.id, c.id, body))} />
            ))}
          </div>
        ) : <div style={{ padding: 20 }}><EmptyState icon="search" title="No cases match" description="Adjust the filters or search." /></div>}
      </Card>

      <div className="action-bar">
        <span className="action-bar-text"><b>{approvedAll.length}</b> of <b>{run.test_cases.length}</b> approved
          {approvedAll.length > 0 && <span className="muted"> · {approvedAll.filter((c) => c.priority === 'P').length} mandatory</span>}
          {approvedManual > 0 && <span className="muted" title="Listed for a tester. AutoTest never runs them and never counts them as passed or failed.">
            {' '}· {approvedManual} manual (listed, not run)</span>}</span>
        <span className="spacer" />
        {!canEdit && disabled && <span className="small muted row"><Spinner /> Run in progress</span>}
        <Button variant="primary" icon="play" disabled={!canEdit || !approved} loading={pending === 'execute'}
          onClick={() => act('execute', async () => { await api.execute(run.id); onExecuted() }, `Running ${approved} approved tests`)}>
          Generate scripts & run {approved} tests</Button>
      </div>

      <EditCase c={editing} screen={editing ? screens.get(editing.screen_id) : undefined} canEdit={canEdit} onClose={() => setEditing(null)}
        onSave={async (body) => { await api.updateCase(run.id, editing!.id, body); await reload(); toast({ tone: 'success', title: `${editing!.id} saved` }); setEditing(null) }} />
    </div>
  )
}

function CaseRow(props: {
  c: TestCase; result?: Result; screen?: Screen; els: Map<string, Element>; screens: Map<string, Screen>
  canEdit: boolean; open: boolean; busy: boolean; onToggle: () => void; onEdit: () => void; onUpdate: (b: Partial<TestCase>) => Promise<void>
}) {
  const { c, result, screen, els, screens, canEdit, open, busy } = props
  return (
    <div className={`case-row ${c.status}`}>
      <button className="icon-btn case-toggle" onClick={props.onToggle} aria-expanded={open} aria-label={open ? 'Collapse case' : 'Expand case'}>
        <Icon name={open ? 'chevronDown' : 'chevronRight'} size={15} /></button>
      <div className="case-main">
        <div className="case-title-line">
          <span className="case-id">{c.id}</span>
          <button className="case-title" onClick={props.onToggle}>{c.title}</button>
          {c.automation === 'manual'
            ? <Badge tone="info" title={`AutoTest will not run this: ${c.manual_reason ?? ''}`}>manual · not automated</Badge>
            : c.requires_writes && <Badge tone="warning" title="Needs approved write mode">writes</Badge>}
          <LevelBadge level={c.verification_level} />
          {result && <OutcomeBadge outcome={result.outcome} title={result.message} />}
        </div>
        <div className="case-meta">
          <span>{c.screen_id}{screen?.name ? ` · ${screen.name}` : ''}</span>
          {c.functionality && <span>{c.functionality}</span>}
          <span>{c.category.replace(/_/g, ' ')}</span>
          {c.severity && <span>severity {c.severity}</span>}
          <span>{SOURCE_LABEL[c.source] ?? 'Rule-based'}</span>
          <span>{c.steps.length} steps</span>
        </div>
        {open && (
          <div className="case-detail">
            {c.automation === 'manual' && <div><div className="detail-label">Why AutoTest does not run it</div><div>{c.manual_reason}</div></div>}
            {c.objective && <div><div className="detail-label">Objective</div><div>{c.objective}</div></div>}
            <div><div className="detail-label">Steps</div>
              <ol className="step-list">{c.steps.map((s, i) => <li key={i}>{describeStep(s, els, screens)}</li>)}</ol></div>
            <div><div className="detail-label">Expected result</div><div>{c.expected_result}</div></div>
            {!!c.verifies?.length && <div><div className="detail-label">A pass verifies</div>
              <ul className="small verifies">{c.verifies.map((v) => <li key={v}>{v}</li>)}</ul></div>}
            {!!c.trace?.length && <div><div className="detail-label">Traceability</div><div className="small mono">{c.trace.join(' → ')}</div></div>}
            {!!c.preconditions?.length && <div><div className="detail-label">Preconditions</div><div className="small">{c.preconditions.join('; ')}</div></div>}
            {c.evidence && <div><div className="detail-label">Evidence</div><div className="small">{c.evidence}</div></div>}
            {!!c.test_data?.length && <div><div className="detail-label">Test data</div><div className="small mono">{c.test_data.join(', ')}</div></div>}
            {result?.message && <div><div className="detail-label">Last result</div><div className="small pre">{result.message}</div></div>}
          </div>
        )}
      </div>
      <div className="case-actions">
        {busy && <Spinner />}
        <button className={`prio ${c.priority === 'P' ? 'on' : ''}`} disabled={!canEdit} title="P = mandatory, blank = optional"
          aria-label={c.priority === 'P' ? 'Mark optional' : 'Mark mandatory'}
          onClick={() => props.onUpdate({ priority: c.priority === 'P' ? '' : 'P' })}>{c.priority || 'P'}</button>
        <button className={`review-btn ok ${c.status === 'approved' ? 'on' : ''}`} disabled={!canEdit} title="Approve" aria-label={`Approve ${c.id}`}
          aria-pressed={c.status === 'approved'} onClick={() => props.onUpdate({ status: c.status === 'approved' ? 'pending' : 'approved' })}><Icon name="check" size={15} /></button>
        <button className={`review-btn bad ${c.status === 'rejected' ? 'on' : ''}`} disabled={!canEdit} title="Reject" aria-label={`Reject ${c.id}`}
          aria-pressed={c.status === 'rejected'} onClick={() => props.onUpdate({ status: c.status === 'rejected' ? 'pending' : 'rejected' })}><Icon name="x" size={15} /></button>
        <button className="icon-btn" onClick={props.onEdit} title="Edit" aria-label={`Edit ${c.id}`}><Icon name="edit" size={15} /></button>
      </div>
    </div>
  )
}

function EditCase({ c, screen, canEdit, onClose, onSave }: {
  c: TestCase | null; screen?: Screen; canEdit: boolean; onClose: () => void; onSave: (b: Partial<TestCase>) => Promise<void>
}) {
  const [title, setTitle] = useState('')
  const [expected, setExpected] = useState('')
  const [steps, setSteps] = useState('')
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  useEffect(() => {
    if (!c) return
    setTitle(c.title); setExpected(c.expected_result); setSteps(JSON.stringify(c.steps, null, 2)); setError('')
  }, [c])

  const save = async () => {
    let parsed: Step[]
    try { parsed = JSON.parse(steps) } catch { setError('Steps must be valid JSON.'); return }
    setSaving(true); setError('')
    try { await onSave({ title, expected_result: expected, steps: parsed }) } catch (e) { setError((e as Error).message) } finally { setSaving(false) }
  }

  return (
    <Modal open={!!c} onClose={onClose} size="lg" title={c ? `Edit ${c.id}` : ''}
      description="Steps are validated against the elements discovered on this screen when you save."
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" icon="check" loading={saving} disabled={!canEdit} onClick={save}>Save changes</Button></>}>
      {c && (
        <div className="form-grid">
          {!canEdit && <Callout tone="info">This run is busy; editing is available once it finishes.</Callout>}
          <label className="field"><span className="field-label">Title</span><input value={title} onChange={(e) => setTitle(e.target.value)} disabled={!canEdit} /></label>
          <label className="field"><span className="field-label">Expected result</span><input value={expected} onChange={(e) => setExpected(e.target.value)} disabled={!canEdit} /></label>
          <label className="field"><span className="field-label">Structured steps</span>
            <textarea rows={12} value={steps} onChange={(e) => setSteps(e.target.value)} disabled={!canEdit} spellCheck={false} /></label>
          {screen && (
            <details className="small"><summary>Elements on {screen.id} ({screen.elements.length})</summary>
              <div className="log-pre mono">{screen.elements.map((e) => `${e.id}  ${e.kind.padEnd(8)}  ${e.label}`).join('\n')}</div></details>
          )}
          {error && <Callout tone="danger" title="Not saved">{error}</Callout>}
        </div>
      )}
    </Modal>
  )
}

function GenerationInfo({ run }: { run: RunDetail }) {
  const st = run.summary?.generation_stats
  const notes = run.summary?.generation_warnings ?? []
  const ex = run.summary?.exploration_warnings ?? []
  if (!st && !ex.length) return null
  const g = st?.gemini
  return (
    <div className="banner stack" style={{ gap: 10 }}>
      <div className="chips" style={{ marginTop: 0 }}>
        {st?.proposed && Object.entries(st.proposed).map(([src, n]) => (
          <span key={src} className="chip"><Icon name={src === 'gemini' ? 'sparkle' : 'list'} size={13} />
            {src === 'gemini' ? 'Gemini' : 'Rule-based'}: <b>{st.accepted?.[src] ?? 0}</b> accepted of {n} ({st.valid_pct?.[src] ?? 0}% valid)</span>))}
        {st?.duplicates_removed != null && <span className="chip"><Icon name="copy" size={13} />{st.duplicates_removed} duplicates removed</span>}
        {st?.unverified_rejected ? <span className="chip"><Icon name="slash" size={13} />{st.unverified_rejected} rejected as unverifiable</span> : null}
        {g && <span className="chip"><Icon name="zap" size={13} />{g.calls} Gemini calls · {(g.prompt_tokens + g.output_tokens).toLocaleString()} tokens{g.cost?.usd != null ? ` · ~$${g.cost.usd}` : ''}</span>}
        {(st?.fallback_screens?.length ?? 0) > 0 && <span className="chip"><Icon name="alert" size={13} />Rule-based fallback on {st!.fallback_screens!.join(', ')}</span>}
      </div>
      {ex.filter((w) => /challenge|failed|expired/i.test(w)).map((w, i) => <Callout key={i} tone="danger">{w}</Callout>)}
      {notes.length > 0 && (
        <details className="small"><summary>{notes.length} generation notes (rejected or fallback)</summary>
          <div className="log-pre">{notes.join('\n')}</div></details>
      )}
    </div>
  )
}

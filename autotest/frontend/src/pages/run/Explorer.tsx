import { useMemo, useState } from 'react'
import { fileUrl } from '../../api'
import type { RunDetail, Screen } from '../../api'
import { Badge, Button, Callout, EmptyState, Icon, Modal, SearchInput, Segmented, Spinner } from '../../ui'
import { gapRows, infraHealth, STOP_REASONS } from '../../logic'

type Kind = 'all' | 'page' | 'state' | 'error'

export function Explorer({ run, onCases }: { run: RunDetail; onCases: () => void }) {
  const [kind, setKind] = useState<Kind>('all')
  const [query, setQuery] = useState('')
  const [open, setOpen] = useState<Screen | null>(null)
  const exploring = ['queued', 'exploring'].includes(run.stage)
  const casesBy = useMemo(() => {
    const m = new Map<string, number>()
    for (const c of run.test_cases) m.set(c.screen_id, (m.get(c.screen_id) ?? 0) + 1)
    return m
  }, [run.test_cases])

  if (!run.screens.length) {
    return exploring
      ? <EmptyState icon="globe" title="Exploring the site…" description={<><Spinner /> Screens appear here as soon as discovery finishes. {run.message}</>} />
      : <EmptyState icon="globe" title="No screens discovered" description={run.error || 'Exploration found no reachable screens on this origin.'} />
  }

  const count = (k: Kind) => run.screens.filter((s) => match(s, k)).length
  const shown = run.screens.filter((s) => match(s, kind) && (!query || `${s.id} ${s.name} ${s.title} ${s.path}`.toLowerCase().includes(query.toLowerCase())))
  const warnings = run.summary?.exploration_warnings ?? []
  const gaps = run.summary?.coverage_gaps
  const gapList = gapRows(gaps)
  const infra = run.summary?.infrastructure
  const infraTone = infraHealth(infra)

  return (
    <div>
      <div className="toolbar">
        <Segmented label="Screen type" value={kind} onChange={setKind} items={[
          { id: 'all', label: 'All', count: count('all') }, { id: 'page', label: 'Pages', count: count('page') },
          { id: 'state', label: 'UI states', count: count('state') }, { id: 'error', label: 'Errors', count: count('error') }]} />
        <SearchInput value={query} onChange={setQuery} placeholder="Search screens" />
      </div>
      {warnings.length > 0 && (
        <details className="small" style={{ marginBottom: 14 }}>
          <summary>{warnings.length} exploration note{warnings.length === 1 ? '' : 's'}</summary>
          <ul className="muted" style={{ margin: '8px 0 0', paddingLeft: 18 }}>{warnings.map((w, i) => <li key={i}>{w}</li>)}</ul>
        </details>
      )}
      {infra && infra.checks?.length > 0 && (
        <details className="small" style={{ marginBottom: 14 }} data-testid="infrastructure">
          <summary>
            Infrastructure: <Badge tone={infraTone}>{infraTone === 'success' ? 'all checks passed' : infraTone === 'danger' ? 'a check failed' : 'warnings'}</Badge>
            {' '}{infra.checks.map((c) => `${c.name} ${c.status === 'ok' ? '✓' : c.status}`).join(' · ')}
          </summary>
          <div className="table-wrap" style={{ marginTop: 8 }}><table>
            <tbody>{infra.checks.map((c) => (
              <tr key={c.name}><td>{c.name}</td><td><Badge tone={c.status === 'ok' ? 'success' : c.status === 'failed' ? 'danger' : c.status === 'warning' ? 'warning' : 'neutral'}>{c.status}</Badge></td>
                <td className="muted">{c.ms != null ? `${c.ms} ms` : ''}</td><td>{c.detail}</td></tr>))}
            </tbody>
          </table></div>
          {infra.apis && infra.apis.endpoints.length > 0 && (
            <>
              <p className="muted" style={{ margin: '8px 0 4px' }}>
                API requests the application made while it was explored: {infra.apis.total_calls} calls to {infra.apis.endpoints.length} endpoints,
                {' '}{infra.apis.with_errors} with server errors, {infra.apis.slow} slow (recorded passively).
              </p>
              <div className="table-wrap"><table><tbody>{infra.apis.endpoints.slice(0, 30).map((e) => (
                <tr key={`${e.method} ${e.path}`}><td><code>{e.method} {e.path}</code></td><td>{e.count}×</td>
                  <td className="muted">{Object.entries(e.statuses).map(([k, v]) => `${k}×${v}`).join(', ')}</td>
                  <td className="muted">{e.median_ms != null ? `${e.median_ms} ms median` : ''}</td>
                  <td>{e.server_errors > 0 && <Badge tone="danger">{e.server_errors} server error{e.server_errors === 1 ? '' : 's'}</Badge>}
                    {e.slow && <Badge tone="warning">slow</Badge>}</td></tr>))}
              </tbody></table></div>
            </>
          )}
          <ul className="muted" style={{ margin: '8px 0 0', paddingLeft: 18 }}>{infra.not_checked.map((n, i) => <li key={i}>Not checked: {n}</li>)}</ul>
        </details>
      )}
      {gapList.length > 0 && (
        <div style={{ marginBottom: 14 }}>
          <Callout tone={gaps?.stopped_by ? 'warning' : 'info'} title={gaps?.stopped_by
            ? `Not everything was explored: ${STOP_REASONS[gaps.stopped_by] ?? gaps.stopped_by}`
            : 'Some parts of the site were left out on purpose'}>
            Nothing listed here has generated tests, and pass rates cover only what was explored.
          </Callout>
          <details className="small" style={{ marginTop: 8 }} data-testid="coverage-gaps">
            <summary>Not explored: {gapList.map((r) => `${r.total} ${r.what.toLowerCase()}`).join(' · ')}</summary>
            {gapList.map((r) => (
              <div key={r.what} style={{ marginTop: 8 }}>
                <b>{r.what}</b> <span className="muted">({r.total}{r.examples.length < r.total ? `, first ${r.examples.length} shown` : ''})</span>
                <ul className="muted" style={{ margin: '4px 0 0', paddingLeft: 18 }}>{r.examples.map((x, i) => <li key={i}>{x}</li>)}</ul>
              </div>
            ))}
          </details>
        </div>
      )}
      {shown.length ? (
        <div className="screen-grid">
          {shown.map((s) => (
            <button key={s.id} className={`screen-card ${s.error ? 'bad' : ''}`} onClick={() => setOpen(s)}>
              <div className="screen-thumb">
                {s.screenshot ? <img src={fileUrl(run.id, `screens/${s.screenshot}`)} alt="" loading="lazy" /> : <Icon name="image" size={22} />}
              </div>
              <div className="screen-meta">
                <div className="screen-title"><span className="screen-id">{s.id}</span><span className="ellipsis">{s.name || s.title || s.path}</span></div>
                <div className="screen-path ellipsis">{s.path}</div>
                <div className="screen-badges"><ScreenBadges s={s} /><Badge>{s.elements.length} elements</Badge>
                  {(casesBy.get(s.id) ?? 0) > 0 && <Badge tone="accent">{casesBy.get(s.id)} cases</Badge>}</div>
              </div>
            </button>
          ))}
        </div>
      ) : <EmptyState icon="search" title="No screens match" description="Try another filter or search term." />}

      <Modal open={!!open} onClose={() => setOpen(null)} size="xl" title={open ? <>{open.name || open.title || open.path} <span className="screen-id">{open.id}</span></> : ''}
        description={open?.url}
        footer={<><Button onClick={() => setOpen(null)}>Close</Button>{open && (casesBy.get(open.id) ?? 0) > 0 && <Button variant="primary" icon="list" onClick={() => { setOpen(null); onCases() }}>Open test cases</Button>}</>}>
        {open && <ScreenDetail run={run} s={open} />}
      </Modal>
    </div>
  )
}

function match(s: Screen, k: Kind) {
  return k === 'all' || (k === 'error' ? !!s.error : s.kind === k)
}

function ScreenBadges({ s }: { s: Screen }) {
  return (
    <>
      {s.error && <Badge tone="danger" icon="alert">{s.error}</Badge>}
      {s.kind === 'state' && <Badge tone="info">{s.setup?.length ? 'After write' : 'UI state'}</Badge>}
      {s.via && <Badge tone="info" icon="search">{s.via.kind === 'results' ? 'Search results' : 'No results'}</Badge>}
    </>
  )
}

function ScreenDetail({ run, s }: { run: RunDetail; s: Screen }) {
  const cases = run.test_cases.filter((c) => c.screen_id === s.id)
  return (
    <div className="stack">
      <div className="grid-2">
        <div>{s.screenshot
          ? <a href={fileUrl(run.id, `screens/${s.screenshot}`)} target="_blank" rel="noreferrer"><img className="shot-full" src={fileUrl(run.id, `screens/${s.screenshot}`)} alt={`Screenshot of ${s.name || s.path}`} /></a>
          : <EmptyState icon="image" title="No screenshot" />}</div>
        <div className="stack" style={{ alignContent: 'start' }}>
          <div className="screen-badges"><ScreenBadges s={s} /><Badge>{s.kind === 'page' ? 'Page' : 'UI state'}</Badge>{s.status_code && <Badge>HTTP {s.status_code}</Badge>}</div>
          {s.purpose && <p>{s.purpose}</p>}
          <dl className="kv">
            <dt>Path</dt><dd className="mono">{s.path}</dd>
            {s.title && <><dt>Title</dt><dd>{s.title}</dd></>}
            {s.kind === 'state' && !s.setup?.length && <><dt>Opened by</dt><dd>Click “{s.trigger_label}” on {s.parent_id}</dd></>}
            {!!s.setup?.length && <><dt>Setup</dt><dd>{s.trigger_label}</dd></>}
            {s.via && <><dt>Search term</dt><dd>“{s.via.value}”</dd></>}
            {s.headings.length > 0 && <><dt>Headings</dt><dd>{s.headings.slice(0, 4).join(' · ')}</dd></>}
          </dl>
          <div>
            <div className="detail-label">Test cases ({cases.length})</div>
            {cases.length ? <ul style={{ margin: 0, paddingLeft: 18 }} className="small">{cases.map((c) => <li key={c.id}><span className="case-id">{c.id}</span> {c.title}</li>)}</ul>
              : <span className="muted small">None for this screen.</span>}
          </div>
        </div>
      </div>
      <div>
        <div className="detail-label">Discovered elements ({s.elements.length})</div>
        <div className="table-wrap card card-flush">
          <table>
            <thead><tr><th>ID</th><th>Kind</th><th>Label</th><th>Flags</th></tr></thead>
            <tbody>{s.elements.map((e) => (
              <tr key={e.id}>
                <td className="mono muted">{e.id}</td><td>{e.kind}{e.input_type ? <span className="muted"> · {e.input_type}</span> : null}</td>
                <td>{e.label || <span className="muted">—</span>}</td>
                <td><div className="element-flags">
                  {e.destructive && <Badge tone="danger">destructive</Badge>}
                  {e.sensitive && <Badge tone="warning">sensitive</Badge>}
                  {e.writes && <Badge tone="warning">writes</Badge>}
                  {e.disabled && <Badge>disabled</Badge>}
                  {e.global_nav && <Badge>global</Badge>}
                  {e.required && <Badge tone="info">required</Badge>}
                </div></td>
              </tr>))}</tbody>
          </table>
        </div>
      </div>
    </div>
  )
}

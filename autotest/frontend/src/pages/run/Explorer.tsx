import { useMemo, useState } from 'react'
import { fileUrl } from '../../api'
import type { RunDetail, Screen } from '../../api'
import { Badge, Button, EmptyState, Icon, Modal, SearchInput, Segmented, Spinner } from '../../ui'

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

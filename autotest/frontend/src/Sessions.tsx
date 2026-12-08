import { useCallback, useEffect, useState } from 'react'
import { api } from './api'
import { CredentialsPanel } from './Credentials'
import type { AuthSession } from './api'
import { relativeTime } from './logic'
import { Badge, Button, Callout, Card, EmptyState, Icon, Modal, PageHeader, Spinner, useToast } from './ui'
import type { Tone } from './ui'

const LIVE = ['starting', 'waiting_for_user']
const TONE: Record<AuthSession['status'], Tone> = { starting: 'info', waiting_for_user: 'info', saved: 'success', cancelled: 'neutral', failed: 'danger' }

export function useSessions() {
  const [sessions, setSessions] = useState<AuthSession[]>([])
  const [loaded, setLoaded] = useState(false)
  const reload = useCallback(() => { api.sessions().then(setSessions).catch(() => {}).finally(() => setLoaded(true)) }, [])
  useEffect(() => { reload() }, [reload])
  useEffect(() => {
    if (!sessions.some((s) => LIVE.includes(s.status))) return
    const t = setTimeout(reload, 1500)
    return () => clearTimeout(t)
  }, [sessions, reload])
  return { sessions, reload, loaded }
}

export function SessionsView() {
  const toast = useToast()
  const { sessions, reload, loaded } = useSessions()
  const [name, setName] = useState('DemoShop member')
  const [url, setUrl] = useState('http://127.0.0.1:8100/login.html')
  const [authorized, setAuthorized] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState<string | null>(null)
  const [confirm, setConfirm] = useState<AuthSession | null>(null)

  const act = async (key: string, fn: () => Promise<unknown>, done?: string) => {
    setError(''); setBusy(key)
    try { await fn(); reload(); if (done) toast({ tone: 'success', title: done }) }
    catch (e) { const m = (e as Error).message; setError(m); toast({ tone: 'danger', title: 'Action failed', text: m }) }
    finally { setBusy(null) }
  }

  return (
    <div className="page">
      <div className="brand-hero">
        <PageHeader eyebrow={<span>Mage Data · AutoTest</span>} title="Logins & credentials" description="Let AutoTest sign in with a saved login, or reuse a browser session you signed in yourself. Everything is stored encrypted." />
      </div>
      <CredentialsPanel onSignIn={reload} />
      <h2 className="card-title" style={{ margin: "28px 0 12px" }}>Login sessions</h2>
      <div className="split">
        <div className="stack">
          <Card flush title="Saved and pending sessions" description="Each session is bound to one origin and stored encrypted.">
            {!loaded ? <div style={{ padding: 20 }}><Spinner /></div>
              : !sessions.length ? <div style={{ padding: 20 }}><EmptyState icon="lock" title="No sessions yet" description="Open a login browser to create one." /></div>
              : sessions.map((s) => (
                <div key={s.id} className="session-row">
                  <div style={{ minWidth: 0 }}>
                    <div className="row"><b>{s.name}</b><Badge tone={TONE[s.status]}>{LIVE.includes(s.status) && <span className="pulse" />}{s.status.replace(/_/g, ' ')}</Badge>
                      {s.credential_id && <Badge tone="info" title="AutoTest signs in again with the saved credential before every run">Signs in automatically</Badge>}</div>
                    <div className="small muted ellipsis">{s.origin}</div>
                    {s.error && <div className="small" style={{ color: 'var(--danger)' }}>{s.error}</div>}
                  </div>
                  <div className="small muted" title={s.saved_at ?? s.created_at}>
                    {s.saved_at ? `Saved ${relativeTime(s.saved_at)}` : `Started ${relativeTime(s.created_at)}`}
                    {s.cookie_count != null && <div>{s.cookie_count} cookies</div>}
                  </div>
                  <div className="row">
                    {s.status === 'waiting_for_user' && <>
                      <Button variant="primary" size="sm" icon="check" loading={busy === `save-${s.id}`} onClick={() => act(`save-${s.id}`, () => api.saveSession(s.id), 'Session saved')}>Save session</Button>
                      <Button size="sm" loading={busy === `cancel-${s.id}`} onClick={() => act(`cancel-${s.id}`, () => api.cancelSession(s.id), 'Login cancelled')}>Cancel</Button>
                    </>}
                    {s.status === 'starting' && <span className="small muted row"><Spinner />{s.credential_id ? 'Signing in…' : 'Opening browser…'}</span>}
                    {!LIVE.includes(s.status) && <Button size="sm" variant="danger" icon="trash" onClick={() => setConfirm(s)}>Delete</Button>}
                  </div>
                </div>
              ))}
          </Card>
        </div>

        <form className="card form-grid brand-card" onSubmit={(e) => { e.preventDefault(); act('start', () => api.startSession({ name, login_url: url, authorized }), 'Login browser opened') }}>
          <div>
            <h2 className="card-title">New login session</h2>
            <p className="card-description">Opens a <b>visible browser window on the machine running the backend</b>. Sign in there yourself, including OTP, MFA or SSO, then click <b>Save session</b> here.</p>
          </div>
          <label className="field"><span className="field-label">Name</span><input value={name} onChange={(e) => setName(e.target.value)} /></label>
          <label className="field"><span className="field-label">Login page URL</span>
            <span className="input-icon"><Icon name="globe" /><input value={url} onChange={(e) => setUrl(e.target.value)} required /></span></label>
          <label className="check">
            <input type="checkbox" checked={authorized} onChange={(e) => setAuthorized(e.target.checked)} />
            <span>I am authorized to test this website with this account (needed for non-local hosts).</span>
          </label>
          {error && <Callout tone="danger" title="Could not complete the action">{error}</Callout>}
          <Button variant="primary" type="submit" icon="external" loading={busy === 'start'}>Open login browser</Button>
          <p className="muted small">Use a dedicated test account. Only cookies and local storage are kept, encrypted; sessions are never sent to Gemini.</p>
        </form>
      </div>

      <Modal open={!!confirm} onClose={() => setConfirm(null)} title="Delete this session?"
        description={confirm ? `${confirm.name} · ${confirm.origin}` : ''}
        footer={<><Button onClick={() => setConfirm(null)}>Cancel</Button>
          <Button variant="danger" icon="trash" loading={!!confirm && busy === `delete-${confirm.id}`}
            onClick={async () => { const s = confirm!; await act(`delete-${s.id}`, () => api.deleteSession(s.id), 'Session deleted'); setConfirm(null) }}>Delete session</Button></>}>
        <p className="muted">The encrypted cookies are removed. Runs that used this session keep their results; new runs can no longer sign in with it.</p>
      </Modal>
    </div>
  )
}

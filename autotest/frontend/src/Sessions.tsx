import { useCallback, useEffect, useState } from 'react'
import { api } from './api'
import type { AuthSession } from './api'

const LIVE = ['starting', 'waiting_for_user']

export function useSessions() {
  const [sessions, setSessions] = useState<AuthSession[]>([])
  const reload = useCallback(() => { api.sessions().then(setSessions).catch(() => {}) }, [])
  useEffect(() => { reload() }, [reload])
  useEffect(() => {
    if (!sessions.some((s) => LIVE.includes(s.status))) return
    const t = setTimeout(reload, 1500)
    return () => clearTimeout(t)
  }, [sessions, reload])
  return { sessions, reload }
}

export function SessionsView() {
  const { sessions, reload } = useSessions()
  const [name, setName] = useState('DemoShop member')
  const [url, setUrl] = useState('http://127.0.0.1:8100/login.html')
  const [authorized, setAuthorized] = useState(false)
  const [error, setError] = useState('')

  const act = async (fn: () => Promise<unknown>) => {
    setError('')
    try { await fn(); reload() } catch (e) { setError((e as Error).message) }
  }

  return (
    <div>
      <form className="card new-run" onSubmit={(e) => { e.preventDefault(); act(() => api.startSession({ name, login_url: url, authorized })) }}>
        <h2>Login sessions</h2>
        <p className="muted">
          Opens a <b>visible browser window on the machine running the backend</b>. Sign in there yourself,
          including any OTP, MFA or SSO step, then click <b>Save session</b> here. AutoTest stores only the
          browser session (cookies and local storage), encrypted. Your password is never seen or stored.
        </p>
        <label>Name<input value={name} onChange={(e) => setName(e.target.value)} /></label>
        <label>Login page URL<input value={url} onChange={(e) => setUrl(e.target.value)} required /></label>
        <label className="check">
          <input type="checkbox" checked={authorized} onChange={(e) => setAuthorized(e.target.checked)} />
          I am authorized to test this website with this account (needed for non-local hosts).
        </label>
        {error && <div className="alert error">{error}</div>}
        <button className="primary">Open login browser</button>
        <p className="muted small">Use a dedicated test account. Sessions are tied to one origin, never sent to Gemini,
          and only handed to the browser during exploration and test runs.</p>
      </form>
      <h3>Saved and pending sessions</h3>
      {!sessions.length && <p className="muted">No sessions yet.</p>}
      <table>
        <tbody>{sessions.map((s) => (
          <tr key={s.id}>
            <td><b>{s.name}</b><div className="small muted">{s.origin}</div></td>
            <td><span className={`badge sess-${s.status}`}>{s.status.replace(/_/g, ' ')}</span>
              {s.error && <div className="small muted">{s.error}</div>}</td>
            <td className="small muted">{s.saved_at ? `saved ${s.saved_at}` : `started ${s.created_at}`}
              {s.cookie_count != null && <div>{s.cookie_count} cookies</div>}</td>
            <td className="nowrap">
              {s.status === 'waiting_for_user' && <>
                <button className="primary" onClick={() => act(() => api.saveSession(s.id))}>Save session</button>{' '}
                <button onClick={() => act(() => api.cancelSession(s.id))}>Cancel</button>
              </>}
              {s.status === 'starting' && <span className="spinner" />}
              {!LIVE.includes(s.status) && <button onClick={() => act(() => api.deleteSession(s.id))}>Delete</button>}
            </td>
          </tr>
        ))}</tbody>
      </table>
    </div>
  )
}

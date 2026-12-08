import { useCallback, useEffect, useState } from 'react'
import { api } from './api'
import type { Credential, CredentialFieldInput } from './api'
import { relativeTime } from './logic'
import { Badge, Button, Callout, Card, EmptyState, Icon, IconButton, Modal, Spinner, useToast } from './ui'

/** Mirrors the backend: these names always hold a secret, whatever the checkbox says. */
const SECRET_NAME = /password|passcode|otp|one.?time|pin\b|cvv|cvc|card.?number|ssn|secret|token|key\b|credential|passphrase|private|auth/i
const isSecretName = (name: string) => SECRET_NAME.test(name)

export type Row = { name: string; value: string; secret: boolean; stored?: boolean }

const PRESETS: Record<string, Row[]> = {
  Login: [{ name: 'Username', value: '', secret: false }, { name: 'Password', value: '', secret: true }],
  Connection: [{ name: 'Host', value: '', secret: false }, { name: 'Port', value: '', secret: false },
    { name: 'Username', value: '', secret: false }, { name: 'Password', value: '', secret: true }],
}

export function FieldsEditor({ rows, onChange, editing }: { rows: Row[]; onChange: (rows: Row[]) => void; editing?: boolean }) {
  const set = (i: number, patch: Partial<Row>) => onChange(rows.map((r, j) => (j === i ? { ...r, ...patch } : r)))
  return (
    <div className="stack" style={{ gap: 8 }}>
      {rows.map((r, i) => {
        const forced = isSecretName(r.name)
        const secret = r.secret || forced
        return (
          <div key={i} className="cred-field">
            <input aria-label={`Field ${i + 1} name`} placeholder="Field name" value={r.name}
              onChange={(e) => set(i, { name: e.target.value })} />
            <input aria-label={`${r.name || `Field ${i + 1}`} value`} type={secret ? 'password' : 'text'} autoComplete="off"
              placeholder={editing && r.stored && secret ? 'Unchanged (type to replace)' : 'Value'} value={r.value}
              onChange={(e) => set(i, { value: e.target.value })} />
            <label className="check small" title={forced ? 'This name always holds a secret' : 'Never shown again after saving'}>
              <input type="checkbox" checked={secret} disabled={forced} onChange={(e) => set(i, { secret: e.target.checked })} />
              <span>Secret</span>
            </label>
            <IconButton icon="trash" label={`Remove ${r.name || 'field'}`} type="button" disabled={rows.length <= 1}
              onClick={() => onChange(rows.filter((_, j) => j !== i))} />
          </div>
        )
      })}
      <Button type="button" size="sm" icon="plus" onClick={() => onChange([...rows, { name: '', value: '', secret: false }])}>Add field</Button>
    </div>
  )
}

export const toInput = (rows: Row[], editing: boolean): CredentialFieldInput[] => rows.map((r) => ({
  name: r.name.trim(), secret: r.secret || isSecretName(r.name),
  // on edit, an empty stored secret means "keep the saved value"
  value: editing && r.stored && (r.secret || isSecretName(r.name)) && !r.value ? null : r.value,
}))

export function CredentialsPanel({ onSignIn }: { onSignIn: () => void }) {
  const toast = useToast()
  const [items, setItems] = useState<Credential[]>([])
  const [loaded, setLoaded] = useState(false)
  const reload = useCallback(() => { api.credentials().then(setItems).catch(() => {}).finally(() => setLoaded(true)) }, [])
  useEffect(() => { reload() }, [reload])

  const [kind, setKind] = useState<'Login' | 'Connection'>('Login')
  const [purpose, setPurpose] = useState('Database')
  const [name, setName] = useState('')
  const [url, setUrl] = useState('')
  const [authorized, setAuthorized] = useState(false)
  const [rows, setRows] = useState<Row[]>(PRESETS.Login)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState<string | null>(null)
  const [editing, setEditing] = useState<{ cred: Credential; name: string; rows: Row[] } | null>(null)
  const [confirm, setConfirm] = useState<Credential | null>(null)

  const act = async (key: string, fn: () => Promise<unknown>, done?: string) => {
    setError(''); setBusy(key)
    try { await fn(); reload(); if (done) toast({ tone: 'success', title: done }); return true }
    catch (e) { const m = (e as Error).message; setError(m); toast({ tone: 'danger', title: 'Action failed', text: m }); return false }
    finally { setBusy(null) }
  }

  const pickKind = (k: 'Login' | 'Connection') => { setKind(k); setRows(PRESETS[k].map((r) => ({ ...r }))) }

  const create = async () => {
    const ok = await act('create', () => api.createCredential({
      name, purpose: kind === 'Login' ? 'Login' : purpose.trim() || 'Connection',
      login_url: kind === 'Login' ? url : null, authorized, fields: toInput(rows, false),
    }), 'Credential saved, encrypted')
    if (ok) { setName(''); setRows(PRESETS[kind].map((r) => ({ ...r }))) }
  }

  return (
    <div className="split">
      <Card flush title="Saved credentials" description="Logins and any connection the application asks for. Stored encrypted; secret values are never shown again, sent to Gemini or written to logs.">
        {!loaded ? <div style={{ padding: 20 }}><Spinner /></div>
          : !items.length ? <div style={{ padding: 20 }}><EmptyState icon="lock" title="No credentials yet" description="Save a login so AutoTest can sign in by itself, or the details of a connection." /></div>
          : items.map((c) => (
            <div key={c.id} className="session-row">
              <div style={{ minWidth: 0 }}>
                <div className="row"><b>{c.name}</b><Badge tone={c.purpose === 'Login' ? 'info' : 'neutral'}>{c.purpose}</Badge>
                  {!c.readable && <Badge tone="danger">Cannot be decrypted</Badge>}</div>
                {c.login_url && <div className="small muted ellipsis">{c.login_url}</div>}
                <div className="chips" style={{ marginTop: 4 }}>
                  {c.fields.map((f) => (
                    <span key={f.name} className="chip">{f.secret && <Icon name="lock" size={12} />}{f.name}: {f.secret ? (f.set ? '••••••' : 'not set') : (f.value || '—')}</span>
                  ))}
                </div>
              </div>
              <div className="small muted">{c.last_used_at ? `Used ${relativeTime(c.last_used_at)}` : `Saved ${relativeTime(c.updated_at)}`}</div>
              <div className="row">
                {c.login_url && <Button size="sm" variant="primary" icon="play" loading={busy === `signin-${c.id}`}
                  onClick={async () => { if (await act(`signin-${c.id}`, () => api.signIn(c.id), 'Signing in…')) onSignIn() }}>Sign in now</Button>}
                <Button size="sm" icon="edit" onClick={() => setEditing({ cred: c, name: c.name,
                  rows: c.fields.map((f) => ({ name: f.name, value: f.secret ? '' : (f.value ?? ''), secret: f.secret, stored: c.readable })) })}>Edit</Button>
                <IconButton icon="trash" label={`Delete ${c.name}`} onClick={() => setConfirm(c)} />
              </div>
            </div>
          ))}
      </Card>

      <form className="card form-grid brand-card" onSubmit={(e) => { e.preventDefault(); create() }}>
        <div>
          <h2 className="card-title">New credential</h2>
          <p className="card-description">A <b>login</b> lets AutoTest sign in by itself, headless, and again before every run. A <b>connection</b> holds whatever fields a form asks for.</p>
        </div>
        <div className="row" role="radiogroup" aria-label="Kind">
          {(['Login', 'Connection'] as const).map((k) => (
            <label key={k} className="check"><input type="radio" name="cred-kind" checked={kind === k} onChange={() => pickKind(k)} /><span>{k}</span></label>
          ))}
        </div>
        <label className="field"><span className="field-label">Name</span>
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder={kind === 'Login' ? 'Mage admin (staging)' : 'Reporting database'} required /></label>
        {kind === 'Login' ? <>
          <label className="field"><span className="field-label">Login page URL</span>
            <span className="input-icon"><Icon name="globe" /><input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://staging.example.com/login" required /></span></label>
          <label className="check">
            <input type="checkbox" checked={authorized} onChange={(e) => setAuthorized(e.target.checked)} />
            <span>I am authorized to test this website with this account (needed for non-local hosts).</span>
          </label>
        </> : <label className="field"><span className="field-label">What it connects to</span>
          <input value={purpose} onChange={(e) => setPurpose(e.target.value)} placeholder="Database, Repository, SMTP, API…" /></label>}
        <div className="field"><span className="field-label">Fields</span><FieldsEditor rows={rows} onChange={setRows} /></div>
        {error && <Callout tone="danger" title="Could not complete the action">{error}</Callout>}
        <Button variant="primary" type="submit" icon="lock" loading={busy === 'create'}>Save encrypted</Button>
        <p className="muted small">Use test accounts and test systems. AutoTest does not get past one-time codes (MFA) by itself: use a manual login session for those.</p>
      </form>

      <Modal open={!!editing} onClose={() => setEditing(null)} title={`Edit ${editing?.cred.name ?? ''}`}
        description="Leave a secret empty to keep the saved value."
        footer={<><Button onClick={() => setEditing(null)}>Cancel</Button>
          <Button variant="primary" icon="check" loading={busy === 'edit'} onClick={async () => {
            const e = editing!
            if (await act('edit', () => api.updateCredential(e.cred.id, { name: e.name, fields: toInput(e.rows, true) }), 'Credential updated')) setEditing(null)
          }}>Save</Button></>}>
        {editing && <div className="stack">
          <label className="field"><span className="field-label">Name</span>
            <input value={editing.name} onChange={(e) => setEditing({ ...editing, name: e.target.value })} /></label>
          <FieldsEditor editing rows={editing.rows} onChange={(rows) => setEditing({ ...editing, rows })} />
        </div>}
      </Modal>

      <Modal open={!!confirm} onClose={() => setConfirm(null)} title="Delete this credential?" description={confirm?.name ?? ''}
        footer={<><Button onClick={() => setConfirm(null)}>Cancel</Button>
          <Button variant="danger" icon="trash" loading={!!confirm && busy === `delete-${confirm.id}`}
            onClick={async () => { const c = confirm!; await act(`delete-${c.id}`, () => api.deleteCredential(c.id), 'Credential deleted'); setConfirm(null) }}>Delete</Button></>}>
        <p className="muted">The encrypted values are removed. Sessions it signed in keep their saved cookies but are no longer signed in again before runs.</p>
      </Modal>
    </div>
  )
}

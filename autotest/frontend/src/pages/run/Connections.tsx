import { useCallback, useEffect, useState } from 'react'
import { api } from '../../api'
import type { ConnectionForm, Credential } from '../../api'
import { FieldsEditor, toInput } from '../../Credentials'
import type { Row } from '../../Credentials'
import { Badge, Button, Callout, Icon, Modal, useToast } from '../../ui'

const KIND_LABEL: Record<string, string> = {
  host: 'host', port: 'port', database: 'database', username: 'user', password: 'password', url: 'URL',
  api_key: 'key / token', client_id: 'client id', tenant: 'tenant', region: 'region', bucket: 'storage',
  repository: 'repository', other: 'other',
}

/** Forms found while exploring that ask for connection details: AutoTest asks for them here. */
export function ConnectionsPanel({ runId, busy, onChange }: { runId: number; busy: boolean; onChange: () => void }) {
  const toast = useToast()
  const [forms, setForms] = useState<ConnectionForm[]>([])
  const [saved, setSaved] = useState<Credential[]>([])
  const [choice, setChoice] = useState<Record<string, string>>({})
  const [working, setWorking] = useState<string | null>(null)
  const [create, setCreate] = useState<{ form: ConnectionForm; name: string; purpose: string; rows: Row[] } | null>(null)
  const [error, setError] = useState('')

  const load = useCallback(() => {
    api.connections(runId).then(setForms).catch(() => {})
    api.credentials().then((c) => setSaved(c.filter((x) => !x.login_url))).catch(() => {})
  }, [runId])
  useEffect(() => { load() }, [load])

  if (!forms.length) return null
  const waiting = forms.filter((f) => !f.credential_id || f.credential_missing).length

  const link = async (form: ConnectionForm, credentialId: string | null) => {
    setWorking(form.key); setError('')
    try {
      const r = await api.linkConnection(runId, form.key, credentialId)
      toast({ tone: 'success', title: credentialId ? `Linked: ${r.added_cases.length} case(s) added for review` : 'Unlinked' })
      load(); onChange()
      return true
    } catch (e) { const m = (e as Error).message; setError(m); toast({ tone: 'danger', title: 'Could not link', text: m }); return false }
    finally { setWorking(null) }
  }

  const openCreate = (form: ConnectionForm) => setCreate({
    form, purpose: form.purpose, name: `${form.purpose} for ${form.title}`.slice(0, 60),
    rows: form.fields.filter((f) => f.kind !== 'other').map((f) => ({ name: f.label, value: '', secret: f.secret })),
  })

  return (
    <div className="banner">
      <Callout tone={waiting ? 'warning' : 'success'} icon="lock"
        title={waiting ? `AutoTest needs details for ${waiting} of ${forms.length} connection form${forms.length > 1 ? 's' : ''}`
          : `Saved details linked to all ${forms.length} connection form${forms.length > 1 ? 's' : ''}`}>
        <div className="small muted">Forms that ask for connection details (database, repository, API…). Link saved details, or save new ones with the form's own field names. Values stay encrypted and reach only the test run; generated scripts hold names, not values.</div>
        <div className="stack" style={{ gap: 10, marginTop: 10 }}>
          {forms.map((f) => {
            const options = [...f.suggestions.filter((s) => !s.missing.length).map((s) => s.credential_id),
              ...saved.map((c) => c.id)].filter((id, i, all) => all.indexOf(id) === i)
            const picked = choice[f.key] ?? options[0] ?? ''
            return (
              <div key={f.key} className="session-row" style={{ padding: '10px 0' }}>
                <div style={{ minWidth: 0 }}>
                  <div className="row"><b>{f.title}</b><span className="small muted">{f.screen_id} · {f.screen_name}</span>
                    {f.credential_id && !f.credential_missing
                      ? <Badge tone="success" icon="check">{f.linked_by === 'auto' ? 'Matched by name' : 'Linked'}: {f.credential_name}</Badge>
                      : <Badge tone="warning">{f.credential_missing ? 'Linked details were deleted' : 'Needs details'}</Badge>}</div>
                  <div className="chips" style={{ marginTop: 4 }}>
                    {f.fields.map((x) => <span key={x.element_id} className="chip">{x.secret && <Icon name="lock" size={12} />}{x.label}<span className="muted">({KIND_LABEL[x.kind] ?? x.kind})</span></span>)}
                  </div>
                  {f.credential_id && <div className="small muted" style={{ marginTop: 4 }}>{f.case_ids.length ? `Cases: ${f.case_ids.join(', ')}` : 'No case could be grounded yet: none of these fields has a browser check, and the outcome of submitting needs approved write mode.'}</div>}
                </div>
                <div />
                <div className="row">
                  {f.credential_id && !f.credential_missing
                    ? <Button size="sm" disabled={busy} loading={working === f.key} onClick={() => link(f, null)}>Unlink</Button>
                    : <>
                      {options.length > 0 && <select aria-label={`Saved details for ${f.title}`} value={picked} onChange={(e) => setChoice({ ...choice, [f.key]: e.target.value })}>
                        {options.map((id) => <option key={id} value={id}>{saved.find((c) => c.id === id)?.name ?? id}</option>)}
                      </select>}
                      {options.length > 0 && <Button size="sm" disabled={busy || !picked} loading={working === f.key} onClick={() => link(f, picked)}>Link</Button>}
                      <Button size="sm" variant="primary" icon="plus" disabled={busy} onClick={() => openCreate(f)}>Save details for this form</Button>
                    </>}
                </div>
              </div>
            )
          })}
        </div>
        {error && <div className="small" style={{ color: 'var(--danger)', marginTop: 6 }}>{error}</div>}
      </Callout>

      <Modal open={!!create} onClose={() => setCreate(null)} title={`Details for ${create?.form.title ?? ''}`}
        description="Saved encrypted. Secret values are never shown again, sent to Gemini or written to logs or scripts."
        footer={<><Button onClick={() => setCreate(null)}>Cancel</Button>
          <Button variant="primary" icon="lock" loading={working === 'create'} onClick={async () => {
            const c = create!
            setWorking('create'); setError('')
            try {
              const cred = await api.createCredential({ name: c.name, purpose: c.purpose, authorized: false, fields: toInput(c.rows, false) })
              setWorking(null)
              if (await link(c.form, cred.id)) setCreate(null)
            } catch (e) { const m = (e as Error).message; setError(m); toast({ tone: 'danger', title: 'Could not save', text: m }) }
            finally { setWorking(null) }
          }}>Save and link</Button></>}>
        {create && <div className="stack">
          <label className="field"><span className="field-label">Name</span>
            <input value={create.name} onChange={(e) => setCreate({ ...create, name: e.target.value })} /></label>
          <label className="field"><span className="field-label">What it connects to</span>
            <input value={create.purpose} onChange={(e) => setCreate({ ...create, purpose: e.target.value })} /></label>
          <FieldsEditor rows={create.rows} onChange={(rows) => setCreate({ ...create, rows })} />
          <p className="small muted">Use the details of a test system, never production.</p>
        </div>}
      </Modal>
    </div>
  )
}

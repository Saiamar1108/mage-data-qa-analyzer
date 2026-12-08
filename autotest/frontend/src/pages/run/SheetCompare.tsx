import { useRef, useState } from 'react'
import { downloadScoreReport, scoreSheet } from '../../api'
import type { RunDetail, SheetScore } from '../../api'
import { Button, Callout, useToast } from '../../ui'

/** Compare the run's cases with an official test-case sheet (the QA team's answer key). */
export function SheetCompare({ run }: { run: RunDetail }) {
  const input = useRef<HTMLInputElement>(null)
  const [file, setFile] = useState<File | null>(null)
  const [score, setScore] = useState<SheetScore | null>(null)
  const [busy, setBusy] = useState(false)
  const [showMissed, setShowMissed] = useState(false)
  const toast = useToast()

  const pick = async (f: File | undefined) => {
    if (!f) return
    setBusy(true)
    try {
      setScore(await scoreSheet(run.id, f))
      setFile(f)
    } catch (e) {
      toast({ tone: 'danger', title: 'Could not compare', text: (e as Error).message })
    } finally {
      setBusy(false)
      if (input.current) input.current.value = ''
    }
  }

  const s = score?.summary
  return (
    <div className="banner">
      <input ref={input} type="file" accept=".xlsx" hidden aria-label="Official test-case sheet (.xlsx)"
        onChange={(e) => pick(e.target.files?.[0])} />
      {!s ? (
        <div className="row">
          <Button icon="list" loading={busy} onClick={() => input.current?.click()}>Compare with official sheet</Button>
          <span className="small muted">Your team's .xlsx test cases are the answer key. The file is read in memory, never stored and never sent to Gemini.</span>
        </div>
      ) : (
        <Callout tone="info" title={`Official sheet: ${s.likely_matched} of ${s.scenarios} scenarios likely found (${s.coverage_pct}%)`}>
          <div>Mandatory (P): {s.mandatory_likely_matched} of {s.mandatory_scenarios} likely found. Not found: {s.missed}.
            AutoTest cases not in the sheet: {s.autotest_extra}.</div>
          <div className="small muted">{s.note}</div>
          <div className="row" style={{ marginTop: 8 }}>
            <Button size="sm" icon="download" onClick={async () => {
              if (!file) return
              try { await downloadScoreReport(run.id, file) } catch (e) { toast({ tone: 'danger', title: 'Download failed', text: (e as Error).message }) }
            }}>Download comparison (.xlsx)</Button>
            <Button size="sm" onClick={() => setShowMissed(!showMissed)}>{showMissed ? 'Hide' : 'Show'} not found ({s.missed})</Button>
            <Button size="sm" icon="refresh" loading={busy} onClick={() => input.current?.click()}>Another sheet</Button>
          </div>
          {showMissed && (
            <ul className="small" style={{ maxHeight: 260, overflow: 'auto', marginTop: 8 }}>
              {score!.missed.slice(0, 300).map((m) => <li key={m.row}>Row {m.row} · {m.screen || '—'}{m.priority ? ' · P' : ''} · {m.scenario}</li>)}
            </ul>
          )}
        </Callout>
      )}
    </div>
  )
}

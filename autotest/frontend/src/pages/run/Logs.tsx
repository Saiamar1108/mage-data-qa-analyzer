import { useCallback, useEffect, useState } from 'react'
import { api } from '../../api'
import type { RunDetail } from '../../api'
import { Button, Card, CopyButton, EmptyState, Icon, Skeleton } from '../../ui'

function download(name: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: 'text/plain' }))
  const a = document.createElement('a')
  a.href = url; a.download = name; a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export function Logs({ run }: { run: RunDetail }) {
  const [script, setScript] = useState<string | null>(null)
  const [log, setLog] = useState<string | null>(null)
  const load = useCallback(() => {
    setScript(null); setLog(null)
    api.script(run.id).then(setScript).catch(() => setScript(''))
    api.log(run.id).then(setLog).catch(() => setLog(''))
  }, [run.id])
  useEffect(() => { load() }, [load, run.stage])

  const hasScript = !!script && !script.startsWith('{')
  return (
    <div className="stack">
      <Card title={<span className="row"><Icon name="code" />Generated Playwright script <span className="mono muted" style={{ fontWeight: 400 }}>test_generated.py</span></span>}
        actions={<>
          <Button size="sm" variant="ghost" icon="refresh" onClick={load}>Reload</Button>
          {hasScript && <CopyButton text={script!} />}
          {hasScript && <Button size="sm" variant="ghost" icon="download" onClick={() => download(`run-${run.id}-test_generated.py`, script!)}>Download</Button>}
        </>}>
        {script === null ? <LoadingBlock /> : hasScript
          ? <pre className="code-block">{script.split('\n').map((l, i) => <div key={i}><span className="ln">{i + 1}</span>{l}</div>)}</pre>
          : <EmptyState icon="code" title="No script yet" description="Scripts are generated when approved tests are run." />}
      </Card>
      <Card title={<span className="row"><Icon name="terminal" />Pytest output</span>}
        actions={log ? <><CopyButton text={log} /><Button size="sm" variant="ghost" icon="download" onClick={() => download(`run-${run.id}-pytest.log`, log)}>Download</Button></> : undefined}>
        {log === null ? <LoadingBlock /> : log
          ? <pre className="code-block">{log}</pre>
          : <EmptyState icon="terminal" title="No execution yet" description="Pytest output appears after the first execution." />}
      </Card>
    </div>
  )
}

function LoadingBlock() {
  return <div className="stack" style={{ gap: 8 }}>{[80, 60, 72, 40].map((w, i) => <Skeleton key={i} h={12} w={`${w}%`} />)}</div>
}

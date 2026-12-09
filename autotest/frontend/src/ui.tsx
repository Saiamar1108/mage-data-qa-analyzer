/** Design-system primitives: icons, buttons, badges, cards, stats, states, tabs, dialogs, toasts and charts. */
import { createContext, useCallback, useContext, useEffect, useId, useRef, useState } from 'react'
import type { ButtonHTMLAttributes, ReactNode } from 'react'
import type { Level, Outcome, Stage } from './api'

// ---- icons -----------------------------------------------------------------------------------
const PATHS = {
  plus: 'M12 5v14M5 12h14',
  grid: 'M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z',
  play: 'M7 5l12 7-12 7z',
  check: 'M5 12.5l4.5 4.5L19 7.5',
  x: 'M6 6l12 12M18 6L6 18',
  alert: 'M12 3.5l9.5 16.5h-19zM12 10v4.5M12 17.5h.01',
  info: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 11v5M12 8h.01',
  lock: 'M6 11h12v10H6zM8.5 11V7.5a3.5 3.5 0 0 1 7 0V11',
  external: 'M14 4h6v6M20 4l-9 9M18 14v6H4V6h6',
  code: 'M8.5 8l-4.5 4 4.5 4M15.5 8l4.5 4-4.5 4M13.5 5l-3 14',
  terminal: 'M4 5h16v14H4zM8 10l3 2.5L8 15M13 15h3',
  chart: 'M5 20V11M12 20V5M19 20v-6',
  layers: 'M12 3l9 5-9 5-9-5zM3 13l9 5 9-5',
  list: 'M9 6h11M9 12h11M9 18h11M4.5 6h.01M4.5 12h.01M4.5 18h.01',
  search: 'M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM20 20l-4-4',
  chevronRight: 'M9 6l6 6-6 6',
  chevronDown: 'M6 9l6 6 6-6',
  chevronLeft: 'M15 6l-6 6 6 6',
  menu: 'M4 7h16M4 12h16M4 17h16',
  moon: 'M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z',
  sun: 'M12 16.5a4.5 4.5 0 1 0 0-9 4.5 4.5 0 0 0 0 9zM12 2.5v2M12 19.5v2M4.6 4.6l1.4 1.4M18 18l1.4 1.4M2.5 12h2M19.5 12h2M4.6 19.4L6 18M18 6l1.4-1.4',
  refresh: 'M20 11a8 8 0 0 0-14.6-4.5L4 8M4 4v4h4M4 13a8 8 0 0 0 14.6 4.5L20 16M20 20v-4h-4',
  clock: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7.5V12l3 2',
  shield: 'M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z',
  sparkle: 'M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8zM19 17l.7 1.8 1.8.7-1.8.7L19 22l-.7-1.8-1.8-.7 1.8-.7z',
  download: 'M12 4v11M7 10l5 5 5-5M5 20h14',
  copy: 'M9 9h11v11H9zM5 15H4V4h11v1',
  edit: 'M4 20h4L19 9l-4-4L4 16zM14 6l4 4',
  image: 'M4 5h16v14H4zM4 16l5-5 4 4 3-3 4 4M15 9h.01',
  trash: 'M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13',
  globe: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM3 12h18M12 3c3 3.5 3 14.5 0 18M12 3c-3 3.5-3 14.5 0 18',
  minus: 'M5 12h14',
  slash: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM5.6 5.6l12.8 12.8',
  zap: 'M13 3L5 13.5h6L10 21l8-10.5h-6z',
} as const
export type IconName = keyof typeof PATHS

export function Icon({ name, size = 16, className = '' }: { name: IconName; size?: number; className?: string }) {
  return (
    <svg className={`icon ${className}`} width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={PATHS[name]} />
    </svg>
  )
}

// AutoTest's own mark in Mage Data colours: an orange-to-gold tile with a check (not the Mage Data logo itself).
export function Logo({ size = 28 }: { size?: number }) {
  const id = `at-logo-${useId().replace(/:/g, '')}`
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden="true" className="logo-mark">
      <defs>
        <linearGradient id={id} x1="0" y1="0" x2="32" y2="32" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#e67425" /><stop offset="1" stopColor="#ffb238" />
        </linearGradient>
      </defs>
      <rect width="32" height="32" rx="8" fill={`url(#${id})`} />
      <path d="M9 17.5l4.5 4.5L23 11" stroke="#fff" strokeWidth="3.2" fill="none" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

// ---- buttons -------------------------------------------------------------------------------
type Variant = 'primary' | 'secondary' | 'ghost' | 'danger'
export function Button({ variant = 'secondary', size, icon, loading, children, className = '', ...rest }:
  ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; size?: 'sm'; icon?: IconName; loading?: boolean }) {
  return (
    <button className={`btn btn-${variant} ${size ? `btn-${size}` : ''} ${className}`} disabled={rest.disabled || loading} {...rest}>
      {loading ? <Spinner /> : icon && <Icon name={icon} size={size === 'sm' ? 14 : 16} />}
      {children}
    </button>
  )
}

export function IconButton({ icon, label, ...rest }: ButtonHTMLAttributes<HTMLButtonElement> & { icon: IconName; label: string }) {
  return <button className="icon-btn" aria-label={label} title={label} {...rest}><Icon name={icon} /></button>
}

export function Spinner({ size = 14 }: { size?: number }) {
  return <span className="spinner" style={{ width: size, height: size }} aria-label="Loading" role="status" />
}

// ---- badges --------------------------------------------------------------------------------
export type Tone = 'neutral' | 'success' | 'danger' | 'warning' | 'info' | 'accent'
export function Badge({ tone = 'neutral', icon, children, title }: { tone?: Tone; icon?: IconName; children: ReactNode; title?: string }) {
  return <span className={`badge tone-${tone}`} title={title}>{icon && <Icon name={icon} size={12} />}{children}</span>
}

const STAGE: Record<Stage, { label: string; tone: Tone }> = {
  queued: { label: 'Queued', tone: 'neutral' },
  exploring: { label: 'Exploring', tone: 'info' },
  generating: { label: 'Generating', tone: 'info' },
  awaiting_review: { label: 'Awaiting review', tone: 'warning' },
  building_scripts: { label: 'Building scripts', tone: 'info' },
  executing: { label: 'Executing', tone: 'info' },
  reporting: { label: 'Reporting', tone: 'info' },
  completed: { label: 'Completed', tone: 'neutral' },
  failed: { label: 'Did not finish', tone: 'danger' },
}
export const stageLabel = (s: Stage) => STAGE[s]?.label ?? s

export function StageBadge({ stage, busy }: { stage: Stage; busy?: boolean }) {
  const s = STAGE[stage] ?? { label: stage, tone: 'neutral' as Tone }
  return <span className={`badge tone-${s.tone}`}>{s.tone === 'info' || busy ? <span className="pulse" /> : <span className="dot" />}{s.label}</span>
}

export const OUTCOME: Record<Outcome, { label: string; tone: Tone; icon: IconName; color: string }> = {
  passed: { label: 'Passed', tone: 'success', icon: 'check', color: 'var(--viz-good)' },
  failed: { label: 'Failed', tone: 'danger', icon: 'x', color: 'var(--viz-critical)' },
  error: { label: 'Error', tone: 'danger', icon: 'alert', color: 'var(--viz-critical)' },
  blocked: { label: 'Blocked', tone: 'warning', icon: 'slash', color: 'var(--viz-warning)' },
  skipped: { label: 'Skipped', tone: 'neutral', icon: 'minus', color: 'var(--viz-neutral)' },
}

export const LEVEL: Record<Level, { label: string; hint: string; tone: Tone }> = {
  presence: { label: 'presence', tone: 'neutral', hint: 'A pass shows the page or element is there; it does not show that a feature works.' },
  state: { label: 'control state', tone: 'neutral', hint: 'A pass shows an observed attribute such as disabled, required or an accessible name.' },
  interaction: { label: 'interaction', tone: 'info', hint: 'A pass shows an action was performed and its immediate effect was checked.' },
  navigation: { label: 'navigation', tone: 'info', hint: 'A pass shows the action reached the expected screen.' },
  outcome: { label: 'outcome', tone: 'accent', hint: 'A pass shows a business result or state change was verified.' },
}

export function LevelBadge({ level }: { level?: Level | 'manual' | '' }) {
  if (!level || level === 'manual') return null
  const l = LEVEL[level]
  return <Badge tone={l.tone} title={`What a pass proves: ${l.hint}`}>proves: {l.label}</Badge>
}

export function OutcomeBadge({ outcome, title }: { outcome: Outcome; title?: string }) {
  const o = OUTCOME[outcome]
  return <Badge tone={o.tone} icon={o.icon} title={title}>{outcome === 'blocked' ? 'blocked · not verified' : outcome}</Badge>
}

// ---- layout pieces -------------------------------------------------------------------------
export function PageHeader({ title, description, actions, eyebrow }: { title: ReactNode; description?: ReactNode; actions?: ReactNode; eyebrow?: ReactNode }) {
  return (
    <header className="page-header">
      <div className="page-header-text">
        {eyebrow && <div className="eyebrow">{eyebrow}</div>}
        <h1>{title}</h1>
        {description && <p className="page-description">{description}</p>}
      </div>
      {actions && <div className="page-actions">{actions}</div>}
    </header>
  )
}

export function Card({ title, description, actions, children, className = '', flush }: {
  title?: ReactNode; description?: ReactNode; actions?: ReactNode; children?: ReactNode; className?: string; flush?: boolean
}) {
  return (
    <section className={`card ${flush ? 'card-flush' : ''} ${className}`}>
      {(title || actions) && (
        <div className="card-header">
          <div>{title && <h2 className="card-title">{title}</h2>}{description && <p className="card-description">{description}</p>}</div>
          {actions && <div className="card-actions">{actions}</div>}
        </div>
      )}
      {children}
    </section>
  )
}

export function Stat({ label, value, hint, tone, icon }: { label: string; value: ReactNode; hint?: ReactNode; tone?: Tone; icon?: IconName }) {
  return (
    <div className={`stat ${tone ? `stat-${tone}` : ''}`}>
      <div className="stat-label">{icon && <Icon name={icon} size={14} />}{label}</div>
      <div className="stat-value">{value ?? 0}</div>
      {hint && <div className="stat-hint">{hint}</div>}
    </div>
  )
}

export function EmptyState({ icon = 'layers', title, description, action }: { icon?: IconName; title: string; description?: ReactNode; action?: ReactNode }) {
  return (
    <div className="empty">
      <div className="empty-icon"><Icon name={icon} size={20} /></div>
      <div className="empty-title">{title}</div>
      {description && <p className="empty-description">{description}</p>}
      {action && <div className="empty-action">{action}</div>}
    </div>
  )
}

export function Callout({ tone = 'info', title, children, icon }: { tone?: Tone; title?: ReactNode; children?: ReactNode; icon?: IconName }) {
  const i = icon ?? (tone === 'danger' || tone === 'warning' ? 'alert' : 'info')
  return (
    <div className={`callout tone-${tone}`} role={tone === 'danger' ? 'alert' : undefined}>
      <Icon name={i} size={16} className="callout-icon" />
      <div className="callout-body">{title && <div className="callout-title">{title}</div>}{children && <div className="callout-text">{children}</div>}</div>
    </div>
  )
}

export function Skeleton({ h = 14, w = '100%', r }: { h?: number; w?: number | string; r?: number }) {
  return <span className="skeleton" style={{ height: h, width: w, borderRadius: r }} />
}

export function PageSkeleton() {
  return (
    <div className="page" aria-busy="true">
      <Skeleton h={14} w={120} /><div style={{ height: 10 }} /><Skeleton h={28} w={320} /><div style={{ height: 28 }} />
      <div className="stat-grid">{[0, 1, 2, 3].map((i) => <div key={i} className="stat"><Skeleton h={12} w={90} /><div style={{ height: 12 }} /><Skeleton h={26} w={60} /></div>)}</div>
      <div style={{ height: 20 }} /><div className="card"><Skeleton h={14} w="40%" /><div style={{ height: 16 }} />{[0, 1, 2, 3, 4].map((i) => <div key={i} style={{ marginBottom: 12 }}><Skeleton h={12} /></div>)}</div>
    </div>
  )
}

export function Tabs<T extends string>({ items, value, onChange }: { items: { id: T; label: string; count?: number; icon?: IconName }[]; value: T; onChange: (v: T) => void }) {
  return (
    <div className="tabs" role="tablist">
      {items.map((t) => (
        <button key={t.id} role="tab" aria-selected={value === t.id} className={`tab ${value === t.id ? 'active' : ''}`} onClick={() => onChange(t.id)}>
          {t.icon && <Icon name={t.icon} size={15} />}{t.label}{t.count != null && <span className="tab-count">{t.count}</span>}
        </button>
      ))}
    </div>
  )
}

export function Segmented<T extends string>({ items, value, onChange, label }: { items: { id: T; label: string; count?: number }[]; value: T; onChange: (v: T) => void; label: string }) {
  return (
    <div className="segmented" role="group" aria-label={label}>
      {items.map((t) => (
        <button key={t.id} className={value === t.id ? 'on' : ''} aria-pressed={value === t.id} onClick={() => onChange(t.id)}>
          {t.label}{t.count != null && <span className="seg-count">{t.count}</span>}
        </button>
      ))}
    </div>
  )
}

export function SearchInput({ value, onChange, placeholder }: { value: string; onChange: (v: string) => void; placeholder: string }) {
  return (
    <div className="search">
      <Icon name="search" size={15} />
      <input value={value} onChange={(e) => onChange(e.target.value)} placeholder={placeholder} aria-label={placeholder} />
      {value && <button className="search-clear" onClick={() => onChange('')} aria-label="Clear search"><Icon name="x" size={13} /></button>}
    </div>
  )
}

// ---- dialog --------------------------------------------------------------------------------
export function Modal({ open, onClose, title, description, children, footer, size }: {
  open: boolean; onClose: () => void; title: ReactNode; description?: ReactNode; children?: ReactNode; footer?: ReactNode; size?: 'lg' | 'xl'
}) {
  const ref = useRef<HTMLDivElement>(null)
  const id = useId()
  useEffect(() => {
    if (!open) return
    const prev = document.activeElement as HTMLElement | null
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    document.addEventListener('keydown', onKey)
    document.body.style.overflow = 'hidden'
    const first = ref.current?.querySelector<HTMLElement>('input, textarea, select, button:not(.modal-close)')
    ;(first ?? ref.current)?.focus()
    return () => { document.removeEventListener('keydown', onKey); document.body.style.overflow = ''; prev?.focus?.() }
  }, [open, onClose])
  if (!open) return null
  return (
    <div className="modal-backdrop" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose() }}>
      <div className={`modal ${size ? `modal-${size}` : ''}`} role="dialog" aria-modal="true" aria-labelledby={id} ref={ref} tabIndex={-1}>
        <div className="modal-header">
          <div><h2 id={id} className="modal-title">{title}</h2>{description && <p className="modal-description">{description}</p>}</div>
          <button className="icon-btn modal-close" onClick={onClose} aria-label="Close dialog"><Icon name="x" /></button>
        </div>
        <div className="modal-body">{children}</div>
        {footer && <div className="modal-footer">{footer}</div>}
      </div>
    </div>
  )
}

// ---- toasts --------------------------------------------------------------------------------
interface Toast { id: number; tone: Tone; title: string; text?: string }
const ToastCtx = createContext<(t: Omit<Toast, 'id'>) => void>(() => {})
export const useToast = () => useContext(ToastCtx)

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([])
  const push = useCallback((t: Omit<Toast, 'id'>) => {
    const id = Date.now() + Math.random()
    setToasts((all) => [...all.slice(-3), { ...t, id }])
    setTimeout(() => setToasts((all) => all.filter((x) => x.id !== id)), t.tone === 'danger' ? 7000 : 3500)
  }, [])
  return (
    <ToastCtx.Provider value={push}>
      {children}
      <div className="toasts" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className={`toast tone-${t.tone}`}>
            <Icon name={t.tone === 'danger' ? 'alert' : t.tone === 'success' ? 'check' : 'info'} className="toast-icon" />
            <div><div className="toast-title">{t.title}</div>{t.text && <div className="toast-text">{t.text}</div>}</div>
            <button className="icon-btn" aria-label="Dismiss" onClick={() => setToasts((all) => all.filter((x) => x.id !== t.id))}><Icon name="x" size={14} /></button>
          </div>
        ))}
      </div>
    </ToastCtx.Provider>
  )
}

export function CopyButton({ text, label = 'Copy' }: { text: string; label?: string }) {
  const [done, setDone] = useState(false)
  return (
    <Button size="sm" variant="ghost" icon={done ? 'check' : 'copy'} disabled={!text}
      onClick={() => { navigator.clipboard?.writeText(text).then(() => { setDone(true); setTimeout(() => setDone(false), 1500) }) }}>
      {done ? 'Copied' : label}
    </Button>
  )
}

// ---- charts --------------------------------------------------------------------------------
export interface Segment { key: string; label: string; value: number; color: string; icon?: IconName }

function useTip() {
  const [tip, setTip] = useState<{ x: number; y: number; content: ReactNode } | null>(null)
  const show = (e: React.MouseEvent, content: ReactNode) => {
    const host = (e.currentTarget as HTMLElement).closest('.viz') as HTMLElement | null
    const box = host?.getBoundingClientRect()
    setTip({ x: e.clientX - (box?.left ?? 0), y: e.clientY - (box?.top ?? 0), content })
  }
  const node = tip && <div className="viz-tip" style={{ left: tip.x, top: tip.y }}>{tip.content}</div>
  return { show, hide: () => setTip(null), node }
}

/** Part-to-whole on one row: status segments with 2px gaps, legend with values, hover tooltip. */
export function StackedBar({ segments, label }: { segments: Segment[]; label: string }) {
  const total = segments.reduce((n, s) => n + s.value, 0)
  const tip = useTip()
  const shown = segments.filter((s) => s.value > 0)
  const share = (v: number) => (total ? Math.round((1000 * v) / total) / 10 : 0)
  return (
    <div className="viz">
      <div className="stacked" role="img" aria-label={`${label}: ${segments.map((s) => `${s.label} ${s.value}`).join(', ')}`}>
        {total === 0 ? <div className="stacked-empty" /> : shown.map((s) => (
          <div key={s.key} className="stacked-seg" style={{ flexGrow: s.value, background: s.color }}
            onMouseMove={(e) => tip.show(e, <><b>{s.label}</b> {s.value} <span className="muted">({share(s.value)}%)</span></>)}
            onMouseLeave={tip.hide} />
        ))}
      </div>
      <ul className="legend">
        {segments.map((s) => (
          <li key={s.key}><span className="swatch" style={{ background: s.color }} />{s.icon && <Icon name={s.icon} size={12} />}
            <span className="legend-label">{s.label}</span><span className="legend-value">{s.value}</span>
            <span className="legend-share">{share(s.value)}%</span></li>
        ))}
      </ul>
      {tip.node}
    </div>
  )
}

/** Ranked magnitudes, one hue; values printed in text ink. */
export function BarList({ items, unit = '' }: { items: { label: string; value: number; hint?: string }[]; unit?: string }) {
  const max = Math.max(1, ...items.map((i) => i.value))
  const tip = useTip()
  if (!items.length) return <p className="muted small">No data.</p>
  return (
    <div className="viz">
      <ul className="barlist">
        {items.map((i) => (
          <li key={i.label} onMouseMove={(e) => tip.show(e, <><b>{i.label}</b> {i.value}{unit}{i.hint ? <div className="muted">{i.hint}</div> : null}</>)} onMouseLeave={tip.hide}>
            <span className="barlist-label">{i.label}</span>
            <span className="barlist-track"><span className="barlist-bar" style={{ width: `${Math.max(2, (100 * i.value) / max)}%` }} /></span>
            <span className="barlist-value">{i.value}{unit}</span>
          </li>
        ))}
      </ul>
      {tip.node}
    </div>
  )
}

/** Stacked columns on a single count axis (one entity per column). */
export function StackedColumns({ columns, keys, onPick }: {
  columns: { id: string; label: string; title: string; values: Record<string, number> }[]
  keys: { key: string; label: string; color: string }[]; onPick?: (id: string) => void
}) {
  const tip = useTip()
  const totals = columns.map((c) => keys.reduce((n, k) => n + (c.values[k.key] ?? 0), 0))
  const max = Math.max(1, ...totals)
  const step = max <= 10 ? 5 : max <= 50 ? 25 : max <= 100 ? 50 : Math.ceil(max / 2 / 50) * 50
  const top = Math.max(step, Math.ceil(max / step) * step)
  const ticks = Array.from({ length: Math.floor(top / step) + 1 }, (_, i) => i * step)
  return (
    <div className="viz">
      <ul className="legend legend-top">{keys.map((k) => <li key={k.key}><span className="swatch" style={{ background: k.color }} /><span className="legend-label">{k.label}</span></li>)}</ul>
      <div className="columns-chart">
        <div className="columns-axis">{ticks.map((t) => <span key={t} style={{ bottom: `${(100 * t) / top}%` }}>{t}</span>)}</div>
        <div className="columns-plot">
          {ticks.map((t) => <div key={t} className="gridline" style={{ bottom: `${(100 * t) / top}%` }} />)}
          <div className="columns">
            {columns.map((c, i) => (
              <button key={c.id} className="column" aria-label={`${c.title}: ${keys.map((k) => `${k.label} ${c.values[k.key] ?? 0}`).join(', ')}`}
                onClick={() => onPick?.(c.id)}
                onMouseMove={(e) => tip.show(e, <><b>{c.title}</b>{keys.map((k) => <div key={k.key} className="tip-row"><span className="swatch" style={{ background: k.color }} />{k.label}<span className="tip-v">{c.values[k.key] ?? 0}</span></div>)}</>)}
                onMouseLeave={tip.hide}>
                <span className="column-stack" style={{ height: `${(100 * totals[i]) / top}%` }}>
                  {keys.filter((k) => (c.values[k.key] ?? 0) > 0).map((k) => (
                    <span key={k.key} className="column-seg" style={{ flexGrow: c.values[k.key], background: k.color }} />
                  ))}
                </span>
                <span className="column-label">{c.label}</span>
              </button>
            ))}
          </div>
        </div>
      </div>
      {tip.node}
    </div>
  )
}

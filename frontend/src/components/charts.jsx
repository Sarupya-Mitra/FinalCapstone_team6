// Small hand-built charts (no chart library), following the data-viz method:
// thin marks (<= 24px bars, 4px rounded data-ends, 2px surface gaps), a legend
// for >= 2 series, hover/focus tooltips on every mark, a table view for every
// chart, text in text colors (never the series color), status colors only
// with a label. Palette validated: blue/orange pass CVD + normal-vision
// separation; orange is < 3:1 on white, so every chart has a table view.
import { useId, useState } from 'react'

export const SERIES = { approved: '#257de0', pending: '#f47230' }
export const STATUS = { good: '#0aac23', warning: '#fbb315', serious: '#f18a59', critical: '#dc3c3d', neutral: '#c2c2c2' }
const INK = '#191919'
const INK_2 = '#666666'
const GRID = '#e7e7e7'
const BASE = '#c2c2c2'

export function compact(value, currency) {
  const n = Number(value) || 0
  const text = Math.abs(n) >= 1e7 ? `${(n / 1e7).toFixed(1)}Cr` : Math.abs(n) >= 1e5 ? `${(n / 1e5).toFixed(1)}L`
    : Math.abs(n) >= 1e3 ? `${(n / 1e3).toFixed(1)}K` : n.toLocaleString(undefined, { maximumFractionDigits: 0 })
  return currency ? `${text} ${currency}` : text
}

export function money(value, currency) {
  const n = Number(value) || 0
  return `${n.toLocaleString(undefined, { maximumFractionDigits: 2, minimumFractionDigits: 0 })} ${currency || ''}`.trim()
}

/* ---------------------------------------------------------------- figures */

export function StatTile({ label, value, note, tone }) {
  return (
    <div className="bg-canvas border border-hairline p-5">
      <p className="text-body-sm text-muted">{label}</p>
      <p className={`mt-1 text-[28px] leading-tight font-semibold ${tone === 'critical' ? 'text-error' : 'text-ink'}`}>{value}</p>
      {note && <p className="mt-1 caption text-muted">{note}</p>}
    </div>
  )
}

export function HeroFigure({ label, value, note }) {
  return (
    <div className="bg-canvas border border-hairline p-6">
      <p className="text-body-sm text-muted">{label}</p>
      <p className="mt-1 text-[48px] leading-none font-semibold text-ink">{value}</p>
      {note && <p className="mt-2 text-body-sm text-muted">{note}</p>}
    </div>
  )
}

/* ---------------------------------------------------------------- legend & chrome */

export function Legend({ items }) {
  return (
    <ul className="flex flex-wrap gap-x-5 gap-y-1 text-body-sm" style={{ color: INK_2 }}>
      {items.map((it) => (
        <li key={it.label} className="inline-flex items-center gap-2">
          <span aria-hidden className="inline-block size-3 rounded-[2px]" style={{ background: it.color }} />
          {it.icon && <span aria-hidden>{it.icon}</span>}
          {it.label}
        </li>
      ))}
    </ul>
  )
}

// Every chart: title, optional legend, the plot, and a table view toggle.
export function ChartCard({ title, subtitle, legend, table, children }) {
  const [asTable, setAsTable] = useState(false)
  return (
    <section className="bg-canvas border border-hairline p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-title-sm" style={{ color: INK }}>{title}</h3>
          {subtitle && <p className="caption text-muted mt-0.5">{subtitle}</p>}
        </div>
        {table && (
          <button type="button" className="caption text-muted hover:text-ink underline-offset-2 hover:underline" onClick={() => setAsTable((v) => !v)}>
            {asTable ? 'Show chart' : 'Show as table'}
          </button>
        )}
      </div>
      {legend && !asTable && <div className="mt-3">{legend}</div>}
      <div className="mt-4">{asTable ? <DataTable {...table} /> : children}</div>
    </section>
  )
}

export function DataTable({ columns, rows }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-body-sm">
        <thead>
          <tr className="border-b border-hairline">
            {columns.map((c) => (
              <th key={c.key} className={`py-2 px-2 font-normal text-muted ${c.numeric ? 'text-right' : 'text-left'}`}>{c.label}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className="border-b border-hairline last:border-0">
              {columns.map((c) => (
                <td key={c.key} className={`py-2 px-2 ${c.numeric ? 'text-right tabular-nums' : ''}`}>
                  {c.format ? c.format(r[c.key], r) : r[c.key]}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/* ---------------------------------------------------------------- tooltip */

function useTooltip() {
  const [tip, setTip] = useState(null)
  const show = (e, content) => {
    const box = e.currentTarget.closest('[data-chart]').getBoundingClientRect()
    const r = e.currentTarget.getBoundingClientRect()
    setTip({ x: r.left - box.left + r.width / 2, y: r.top - box.top, content })
  }
  const node = tip && (
    <div
      role="tooltip"
      className="pointer-events-none absolute z-10 -translate-x-1/2 -translate-y-full -mt-2 bg-canvas border border-hairline px-3 py-2 text-body-sm whitespace-nowrap"
      style={{ left: tip.x, top: tip.y, boxShadow: '0 2px 8px rgba(0,0,0,0.08)' }}
    >
      {tip.content}
    </div>
  )
  return { show, hide: () => setTip(null), node }
}

function TipRows({ title, rows }) {
  return (
    <div>
      <p className="caption text-muted mb-1">{title}</p>
      {rows.map((r) => (
        <p key={r.label} className="flex items-center gap-2">
          <span aria-hidden className="inline-block w-3 h-0.5" style={{ background: r.color }} />
          <strong className="font-semibold" style={{ color: INK }}>{r.value}</strong>
          <span className="text-muted">{r.label}</span>
        </p>
      ))}
    </div>
  )
}

/* ---------------------------------------------------------------- stacked columns (time) */

// series: [{ key, label, color }]; data: [{ label, [key]: number }]
export function StackedColumns({ data, series, height = 200, format = (v) => compact(v) }) {
  const tip = useTooltip()
  const titleId = useId()
  const totals = data.map((d) => series.reduce((s, x) => s + (Number(d[x.key]) || 0), 0))
  const max = Math.max(1, ...totals)
  const ticks = [0, max / 2, max]
  const W = Math.max(320, data.length * 56)
  const H = height
  const PAD_L = 44
  const plotW = W - PAD_L
  const band = plotW / data.length
  const barW = Math.min(24, band * 0.5)
  const y = (v) => H - 20 - (v / max) * (H - 40)

  return (
    <div className="relative overflow-x-auto" data-chart>
      <svg role="img" aria-labelledby={titleId} viewBox={`0 0 ${W} ${H}`} width="100%" style={{ minWidth: 320 }}>
        <title id={titleId}>{series.map((s) => s.label).join(' and ')} by period</title>
        {ticks.map((t) => (
          <g key={t}>
            <line x1={PAD_L} x2={W} y1={y(t)} y2={y(t)} stroke={t === 0 ? BASE : GRID} strokeWidth="1" />
            <text x={PAD_L - 6} y={y(t) + 4} textAnchor="end" fontSize="11" fill={INK_2}>{format(t)}</text>
          </g>
        ))}
        {data.map((d, i) => {
          const cx = PAD_L + band * i + band / 2
          let acc = 0
          const parts = series.map((s) => {
            const v = Number(d[s.key]) || 0
            const y0 = y(acc)
            acc += v
            return { s, v, y0, y1: y(acc) }
          }).filter((p) => p.v > 0)
          return (
            <g key={d.label}>
              {parts.map((p, j) => {
                const top = j === parts.length - 1
                const h = Math.max(0, p.y0 - p.y1 - (j > 0 ? 2 : 0)) // 2px surface gap between segments
                const yTop = p.y1
                return (
                  <path
                    key={p.s.key}
                    d={roundedTop(cx - barW / 2, yTop, barW, h, top ? 4 : 0)}
                    fill={p.s.color}
                    tabIndex={0}
                    onPointerEnter={(e) => tip.show(e, <TipRows title={d.label} rows={series.map((s) => ({ label: s.label, color: s.color, value: format(d[s.key] || 0) }))} />)}
                    onFocus={(e) => tip.show(e, <TipRows title={d.label} rows={series.map((s) => ({ label: s.label, color: s.color, value: format(d[s.key] || 0) }))} />)}
                    onPointerLeave={tip.hide}
                    onBlur={tip.hide}
                    className="outline-none hover:opacity-80 focus:opacity-80"
                  />
                )
              })}
              {totals[i] > 0 && (
                <text x={cx} y={y(totals[i]) - 6} textAnchor="middle" fontSize="11" fill={INK}>{format(totals[i])}</text>
              )}
              <text x={cx} y={H - 4} textAnchor="middle" fontSize="11" fill={INK_2}>{d.label}</text>
            </g>
          )
        })}
      </svg>
      {tip.node}
    </div>
  )
}

function roundedTop(x, y, w, h, r) {
  if (h <= 0) return ''
  const rr = Math.min(r, h, w / 2)
  return `M${x},${y + h} V${y + rr} Q${x},${y} ${x + rr},${y} H${x + w - rr} Q${x + w},${y} ${x + w},${y + rr} V${y + h} Z`
}

/* ---------------------------------------------------------------- horizontal stacked bars (ranking) */

// rows: [{ label, [key]: number }], sorted by caller
export function HBars({ rows, series, format = (v) => compact(v), labelWidth = 160 }) {
  const tip = useTooltip()
  const max = Math.max(1, ...rows.map((r) => series.reduce((s, x) => s + (Number(r[x.key]) || 0), 0)))
  return (
    <div className="relative space-y-2" data-chart>
      {rows.map((r) => {
        const total = series.reduce((s, x) => s + (Number(r[x.key]) || 0), 0)
        const content = <TipRows title={r.label} rows={series.map((s) => ({ label: s.label, color: s.color, value: format(r[s.key] || 0) }))} />
        const parts = series.filter((s) => Number(r[s.key]) > 0)
        return (
          <div key={r.label} className="flex items-center gap-3">
            <span className="shrink-0 truncate text-body-sm text-ink" style={{ width: labelWidth }} title={r.label}>{r.label}</span>
            <div className="flex-1 min-w-0 flex items-center gap-2">
              <div
                className="flex h-4 gap-[2px] outline-none"
                style={{ width: `${(total / max) * 100}%`, minWidth: total > 0 ? 4 : 0 }}
                tabIndex={0}
                aria-label={`${r.label}: ${series.map((s) => `${s.label} ${format(r[s.key] || 0)}`).join(', ')}`}
                onPointerEnter={(e) => tip.show(e, content)}
                onFocus={(e) => tip.show(e, content)}
                onPointerLeave={tip.hide}
                onBlur={tip.hide}
              >
                {parts.map((s, j) => (
                  <span
                    key={s.key}
                    className="h-full hover:opacity-80"
                    style={{
                      background: s.color,
                      flexGrow: Number(r[s.key]),
                      flexBasis: 0,
                      borderRadius: j === parts.length - 1 ? '0 4px 4px 0' : 0,
                    }}
                  />
                ))}
              </div>
              <span className="shrink-0 text-body-sm tabular-nums text-ink">{format(total)}</span>
            </div>
          </div>
        )
      })}
      {tip.node}
    </div>
  )
}

/* ---------------------------------------------------------------- segmented bar (one whole) */

// parts: [{ label, value, color }]; icons/labels carry status meaning
export function SegmentedBar({ parts }) {
  const tip = useTooltip()
  const total = parts.reduce((s, p) => s + p.value, 0) || 1
  return (
    <div className="relative" data-chart>
      <div className="flex h-7 gap-[2px]">
        {parts.filter((p) => p.value > 0).map((p) => {
          const share = Math.round((p.value / total) * 100)
          const content = <TipRows title={p.label} rows={[{ label: `${share}% of invoices`, color: p.color, value: p.value }]} />
          return (
            <div
              key={p.label}
              tabIndex={0}
              aria-label={`${p.label}: ${p.value} (${share}%)`}
              className="h-full rounded-[4px] flex items-center px-2 text-[12px] font-semibold outline-none hover:opacity-85"
              style={{ flexGrow: p.value, flexBasis: 0, background: p.color, color: p.dark ? '#0b0b0b' : '#ffffff' }}
              onPointerEnter={(e) => tip.show(e, content)}
              onFocus={(e) => tip.show(e, content)}
              onPointerLeave={tip.hide}
              onBlur={tip.hide}
            >
              {share >= 12 ? `${share}%` : ''}
            </div>
          )
        })}
      </div>
      {tip.node}
    </div>
  )
}

/* ---------------------------------------------------------------- meter */

// value / max; severity drives the fill (accent -> warning -> critical)
export function Meter({ value, max, warnAt = 0.9, label }) {
  const ratio = max > 0 ? value / max : 0
  const color = ratio > 1 ? STATUS.critical : ratio >= warnAt ? STATUS.warning : SERIES.approved
  const track = ratio > 1 ? '#f9d6d6' : ratio >= warnAt ? '#feeccb' : '#cce3fd'
  return (
    <div className="h-2 rounded-full overflow-hidden" style={{ background: track }} role="meter"
      aria-valuenow={Math.round(ratio * 100)} aria-valuemin={0} aria-valuemax={100} aria-label={label}>
      <div className="h-full rounded-full" style={{ width: `${Math.min(100, ratio * 100)}%`, background: color }} />
    </div>
  )
}

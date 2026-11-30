// Invoice-specific building blocks shared by the clerk, approver and auditor views.
import { useEffect, useState } from 'react'
import { vendorsApi } from '../api/endpoints'
import {
  CHECK_LABELS,
  REVIEW_TIER_LABELS,
  fieldLabel,
  formatBytes,
  formatDate,
  formatDateTime,
  formatMoney,
  formatNumber,
  humanize,
  toNumber,
} from '../lib/format'
import { Button, EmptyState, KeyValue, StatusBadge, Table } from './ui'

/* ---------------------------------------------------------------- View PDF */

// Opens the invoice PDF in a new tab. The API needs the Bearer token, so we
// fetch the file as a Blob and open an object URL instead of linking directly.
// `load` is the role's endpoint, e.g. () => invoicesApi.pdf(id).
export function ViewPdfButton({ load, variant = 'secondary', size, className }) {
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(null)

  async function open() {
    setError(null)
    setLoading(true)
    // Open the tab synchronously in the click handler so popup blockers allow it.
    const tab = window.open('', '_blank')
    try {
      const blob = await load()
      const url = URL.createObjectURL(new Blob([blob], { type: 'application/pdf' }))
      if (tab) tab.location.href = url
      else window.location.assign(url)
      setTimeout(() => URL.revokeObjectURL(url), 60_000)
    } catch (e) {
      tab?.close()
      setError(e.message || 'Could not open the PDF')
    } finally {
      setLoading(false)
    }
  }

  return (
    <span className="inline-flex flex-col items-end gap-1">
      <Button type="button" variant={variant} size={size} className={className} loading={loading} onClick={open}>
        View PDF
      </Button>
      {error && <span className="caption" role="alert">{error}</span>}
    </span>
  )
}

/* ---------------------------------------------------------------- Vendors lookup */

let vendorCache = null
let vendorPromise = null

export function invalidateVendors() {
  vendorCache = null
  vendorPromise = null
}

// Loads the vendor list once and shares it between components.
export function useVendors() {
  const [vendors, setVendors] = useState(vendorCache)
  const [error, setError] = useState(null)

  useEffect(() => {
    if (vendorCache) return
    vendorPromise ||= vendorsApi.list().then((v) => (vendorCache = v))
    vendorPromise.then(setVendors).catch((e) => {
      vendorPromise = null
      setError(e)
    })
  }, [])

  const byId = Object.fromEntries((vendors || []).map((v) => [v.vendor_id, v]))
  return { vendors: vendors || [], byId, loading: !vendors && !error, error }
}

export function VendorName({ id, byId }) {
  const v = byId?.[id]
  return v ? v.vendor_name : `Vendor #${id}`
}

/* ---------------------------------------------------------------- Invoice summary */

export function InvoiceSummary({ invoice, vendorName }) {
  if (!invoice) return null
  return (
    <KeyValue
      cols={4}
      items={[
        ['Vendor', vendorName],
        ['Invoice number', invoice.invoice_number || '—'],
        ['Invoice date', formatDate(invoice.invoice_date)],
        ['Due date', formatDate(invoice.due_date)],
        ['Currency', invoice.currency],
        ['Subtotal', formatMoney(invoice.subtotal, invoice.currency)],
        ['Tax', formatMoney(invoice.tax_amount, invoice.currency)],
        ['Total', <strong key="t" className="font-bold">{formatMoney(invoice.total_amount, invoice.currency)}</strong>],
        ['File', `${invoice.original_filename} (${formatBytes(invoice.file_size_bytes)})`],
        ['Uploaded', formatDateTime(invoice.created_at)],
        ...(invoice.uploaded_by_name ? [['Uploaded by', invoice.uploaded_by_name]] : []),
        ['Last updated', formatDateTime(invoice.updated_at)],
        [
          'Purchase order',
          invoice.po_number
            ? invoice.po_reference && invoice.po_reference !== invoice.po_number
              ? `${invoice.po_number} (invoice quotes ${invoice.po_reference})`
              : invoice.po_number
            : invoice.po_reference
              ? `Not linked (invoice quotes ${invoice.po_reference})`
              : 'None',
        ],
        [
          'Duplicate of',
          invoice.duplicate_of_invoice_id ? (
            <span className="text-error font-normal">Invoice #{invoice.duplicate_of_invoice_id}</span>
          ) : (
            'None'
          ),
        ],
      ]}
    />
  )
}

/* ---------------------------------------------------------------- Line items */

export function ItemsTable({ items, currency }) {
  const rows = [...(items || [])].sort((a, b) => a.line_no - b.line_no)
  const sum = rows.reduce((acc, it) => acc + (toNumber(it.line_total) ?? (toNumber(it.quantity) || 0) * (toNumber(it.unit_price) || 0)), 0)
  return (
    <>
      <Table
        rowKey={(r) => r.item_id ?? r.line_no}
        rows={rows}
        empty={<EmptyState title="No line items">No line items were extracted or entered for this invoice.</EmptyState>}
        columns={[
          { key: 'line_no', header: '#', className: 'text-muted w-12' },
          { key: 'item_name', header: 'Item' },
          { key: 'quantity', header: 'Qty', align: 'right', render: (r) => formatNumber(r.quantity, 3) },
          { key: 'unit_price', header: 'Unit price', align: 'right', render: (r) => formatMoney(r.unit_price, currency) },
          { key: 'line_total', header: 'Line total', align: 'right', render: (r) => formatMoney(r.line_total, currency) },
          ...(rows.some((r) => r.source)
            ? [{ key: 'source', header: 'Source', render: (r) => <StatusBadge status={r.source} label={r.source === 'ai' ? 'AI' : 'Manual'} /> }]
            : []),
        ]}
      />
      {rows.length > 0 && (
        <p className="mt-3 text-right text-body-sm text-muted">
          Sum of line items: <span className="font-bold text-ink">{formatMoney(sum, currency)}</span>
        </p>
      )}
    </>
  )
}

/* ---------------------------------------------------------------- Totals breakdown */

// Subtotal, each discount / charge / tax line, tax total and net total.
// Net total = subtotal − discounts + charges + tax (tax lines break down the tax).
export function TotalsBreakdown({ invoice, adjustments = [] }) {
  if (!invoice) return null
  const cur = invoice.currency
  const rows = [...adjustments].sort((a, b) => a.line_no - b.line_no)
  const sum = (kind) => rows.filter((a) => a.kind === kind).reduce((acc, a) => acc + (toNumber(a.amount) ?? 0), 0)
  const expected =
    (toNumber(invoice.subtotal) ?? 0) - sum('discount') + sum('charge') + (toNumber(invoice.tax_amount) ?? 0)
  const total = toNumber(invoice.total_amount)
  const mismatch = total !== null && Math.abs(total - expected) >= 0.01
  const line = (label, value, { strong, sub, tone } = {}) => (
    <div className={`flex justify-between gap-6 py-1.5 ${strong ? 'border-t border-hairline-strong mt-1 pt-3' : ''}`}>
      <span className={`${sub ? 'pl-4 text-muted' : ''} ${strong ? 'text-title-sm' : 'text-body-sm'}`}>{label}</span>
      <span className={`tabular-nums ${strong ? 'text-title-sm font-bold' : 'text-body-sm'} ${tone || ''}`}>{value}</span>
    </div>
  )
  return (
    <div className="ml-auto max-w-md border border-hairline bg-canvas px-5 py-3">
      {line('Subtotal', formatMoney(invoice.subtotal, cur))}
      {rows.filter((a) => a.kind !== 'tax').map((a) =>
        <div key={a.adjustment_id ?? `${a.kind}${a.label}`}>
          {line(a.label, `${a.kind === 'discount' ? '− ' : '+ '}${formatMoney(a.amount, cur)}`, { tone: a.kind === 'discount' ? 'text-[#166534]' : '' })}
        </div>
      )}
      {line('Tax', `+ ${formatMoney(invoice.tax_amount, cur)}`)}
      {rows.filter((a) => a.kind === 'tax').map((a) =>
        <div key={a.adjustment_id ?? `tax${a.label}`}>{line(a.label, formatMoney(a.amount, cur), { sub: true })}</div>
      )}
      {line('Net total', formatMoney(invoice.total_amount, cur), { strong: true })}
      {mismatch && (
        <p className="caption text-error text-right pb-1">
          Doesn’t add up: the breakdown gives {formatMoney(expected, cur)}
        </p>
      )}
    </div>
  )
}

/* ---------------------------------------------------------------- Clerk's note */

// The note the clerk left when submitting, for the approver / auditor.
export function ClerkNote({ invoice }) {
  if (!invoice?.clerk_note) return null
  return (
    <div className="border-l-4 border-primary bg-surface-soft px-5 py-4">
      <p className="label-upper text-primary">
        Note from {invoice.uploaded_by_name || `clerk #${invoice.uploaded_by_clerk_id}`}
      </p>
      <p className="mt-2 text-body-md whitespace-pre-line break-words">{invoice.clerk_note}</p>
    </div>
  )
}

/* ---------------------------------------------------------------- Validation checks */

const CHECK_ICON = {
  pass: (
    <svg viewBox="0 0 20 20" className="size-5 text-success" fill="none" stroke="currentColor" strokeWidth="2">
      <path d="M4 10.5l4 4 8-9" />
    </svg>
  ),
  fail: (
    <svg viewBox="0 0 20 20" className="size-5 text-error" fill="none" stroke="currentColor" strokeWidth="2">
      <path d="M5 5l10 10M15 5L5 15" />
    </svg>
  ),
  warning: (
    <svg viewBox="0 0 20 20" className="size-5 text-warning" fill="none" stroke="currentColor" strokeWidth="2">
      <path d="M10 4v8M10 15v1" />
    </svg>
  ),
}

const RESULT_RANK = { fail: 0, warning: 1, pass: 2 }

export function ChecksList({ checks }) {
  if (!checks?.length) {
    return <EmptyState title="No checks yet">Validation checks run when the clerk submits the invoice.</EmptyState>
  }
  // Failures first, then warnings; rule checks before AI advisory ones.
  const sorted = [...checks].sort(
    (a, b) =>
      (RESULT_RANK[a.result] ?? 3) - (RESULT_RANK[b.result] ?? 3) ||
      (a.source === 'ai') - (b.source === 'ai')
  )
  return (
    <ul className="border border-hairline divide-y divide-hairline bg-canvas">
      {sorted.map((c, i) => (
        <li key={c.check_id ?? i} className="flex gap-4 px-5 py-4">
          <span className="mt-0.5 shrink-0">{CHECK_ICON[c.result]}</span>
          <div className="flex-1 min-w-0">
            <div className="flex flex-wrap items-center gap-3">
              <p className="text-title-sm">{CHECK_LABELS[c.check_type] || humanize(c.check_type)}</p>
              <StatusBadge status={c.result} />
              {c.source === 'ai' && <StatusBadge status="ai" label="AI advisory" />}
            </div>
            {c.details && <p className="mt-1 text-body-sm text-body break-words">{c.details}</p>}
            {c.evidence && Object.keys(c.evidence).length > 0 && (
              <details className="mt-2">
                <summary className="caption text-muted cursor-pointer select-none hover:text-ink">Evidence</summary>
                <pre className="mt-2 p-3 bg-surface-soft text-[12px] leading-snug overflow-x-auto whitespace-pre-wrap break-words">
                  {JSON.stringify(c.evidence, null, 2)}
                </pre>
              </details>
            )}
            {c.checked_at && <p className="mt-1 caption text-muted-soft">{formatDateTime(c.checked_at)}</p>}
          </div>
        </li>
      ))}
    </ul>
  )
}

/* ---------------------------------------------------------------- Risk */

export function RiskBadge({ level, score }) {
  if (!level) return <span className="text-muted">Not scored</span>
  return <StatusBadge status={level} label={`${level} · ${score}`} />
}

// Risk assessment: score, review tier and the checks that contributed points.
export function RiskPanel({ risk }) {
  if (!risk) {
    return (
      <div className="border border-hairline bg-surface-soft p-6">
        <p className="label-upper text-muted">Risk</p>
        <p className="mt-2 text-body-sm text-muted">This invoice was submitted before risk scoring existed.</p>
      </div>
    )
  }
  const bar = { low: 'bg-[#166534]', medium: 'bg-warning', high: 'bg-error' }[risk.level]
  return (
    <div className="border border-hairline bg-canvas p-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <p className="label-upper text-muted">Risk</p>
          <StatusBadge status={risk.level} />
          <StatusBadge status={risk.review_tier} label={REVIEW_TIER_LABELS[risk.review_tier]} />
        </div>
        <p className="text-display-sm font-bold tabular-nums">
          {risk.score}
          <span className="text-body-md font-light text-muted">/100</span>
        </p>
      </div>
      <div className="mt-3 h-1.5 bg-surface-strong" aria-hidden>
        <div className={`h-full ${bar}`} style={{ width: `${Math.max(2, risk.score)}%` }} />
      </div>
      {risk.summary && <p className="mt-4 text-body-md">{risk.summary}</p>}
      {risk.factors?.length > 0 && (
        <ul className="mt-4 space-y-2">
          {risk.factors.map((f, i) => (
            <li key={i} className="flex gap-3 text-body-sm">
              <span className="w-10 shrink-0 text-right font-bold tabular-nums">+{f.points}</span>
              <span className="min-w-0">
                <span className="font-bold">{CHECK_LABELS[f.check_type] || humanize(f.check_type)}</span>{' '}
                <span className="text-muted">({f.result})</span> {f.reason}
              </span>
            </li>
          ))}
        </ul>
      )}
      {risk.rules_version && (
        <p className="mt-4 caption text-muted-soft">
          Deterministic rules {risk.rules_version}
          {risk.created_at && ` · ${formatDateTime(risk.created_at)}`}. AI advisory checks never add points.
        </p>
      )}
    </div>
  )
}

export function checkCounts(checks = []) {
  return {
    pass: checks.filter((c) => c.result === 'pass').length,
    fail: checks.filter((c) => c.result === 'fail').length,
    warning: checks.filter((c) => c.result === 'warning').length,
  }
}

/* ---------------------------------------------------------------- How the text was read */

const TEXT_SOURCE_LABEL = {
  text_layer: 'Read from the PDF text',
  ocr: 'Read with OCR (scan or photo)',
  vision: 'Transcribed by a vision model',
  mixed: 'Read with a mix of PDF text and OCR',
  none: 'No readable text',
}
// Matches OCR_MIN_CONFIDENCE in the backend settings
const OCR_TRUSTED = 60

export function TextSourceNote({ extraction }) {
  const source = extraction?.text_source
  if (!source) return null
  const confidence = extraction.text_confidence != null ? Number(extraction.text_confidence) : null
  const low = confidence != null && confidence < OCR_TRUSTED
  return (
    <div className="mb-3">
      <p className="caption text-muted">
        {TEXT_SOURCE_LABEL[source] || source}
        {confidence != null && ` · confidence ${Math.round(confidence)}%`}
      </p>
      {(low || source === 'vision') && (
        <p className={`mt-1 text-body-sm ${low ? 'text-error' : 'text-[#92400e]'}`}>
          {low
            ? 'The scan was hard to read. Check every value against the PDF before saving.'
            : 'Transcribed by AI from the image. Check the amounts against the PDF.'}
        </p>
      )}
    </div>
  )
}

/* ---------------------------------------------------------------- AI summary */

export function AiSummary({ extraction }) {
  if (!extraction) return null
  return (
    <div className="border border-hairline bg-surface-card p-6">
      <div className="flex flex-wrap items-center gap-3 mb-3">
        <p className="label-upper text-primary">AI extraction</p>
        <StatusBadge status={extraction.status} />
        <span className="caption text-muted">
          {[extraction.provider, extraction.model_name].filter(Boolean).join(' · ')}
          {extraction.duration_ms != null && ` · ${(extraction.duration_ms / 1000).toFixed(1)}s`}
          {extraction.created_at && ` · ${formatDateTime(extraction.created_at)}`}
        </span>
      </div>
      <TextSourceNote extraction={extraction} />
      {extraction.ai_summary ? (
        <p className="text-body-md text-body-strong whitespace-pre-line">{extraction.ai_summary}</p>
      ) : (
        <p className="text-body-sm text-muted">No AI summary was recorded for this run.</p>
      )}
      {extraction.error_message && <p className="mt-3 text-body-sm text-error">{extraction.error_message}</p>}
    </div>
  )
}

/* ---------------------------------------------------------------- Audit history */

// Merges corrections, extraction runs and approvals into one timeline.
export function HistoryTimeline({ corrections = [], extractions = [], approvals = [] }) {
  const events = [
    ...extractions.map((e) => ({
      at: e.created_at,
      key: `x${e.run_id}`,
      kind: 'AI extraction',
      badge: <StatusBadge status={e.status} />,
      body: (
        <>
          <p className="text-body-sm text-muted">
            {[e.provider, e.model_name].filter(Boolean).join(' · ') || 'Unknown model'}
            {e.duration_ms != null && ` · ${(e.duration_ms / 1000).toFixed(1)}s`}
          </p>
          {e.ai_summary && <p className="mt-1 text-body-sm text-body whitespace-pre-line">{e.ai_summary}</p>}
          {e.error_message && <p className="mt-1 text-body-sm text-error">{e.error_message}</p>}
        </>
      ),
    })),
    ...corrections.map((c) => ({
      at: c.corrected_at,
      key: `c${c.correction_id}`,
      kind: 'Clerk correction',
      badge: <StatusBadge status="manual" label={c.clerk_name || `Clerk #${c.clerk_id}`} />,
      body: (
        <p className="text-body-sm text-body break-words">
          <span className="font-bold text-ink">{fieldLabel(c.field_name)}</span>:{' '}
          <span className="line-through text-muted">{shortValue(c.old_value)}</span>{' '}
          <span aria-hidden>→</span> <span className="text-ink">{shortValue(c.new_value)}</span>
        </p>
      ),
    })),
    ...approvals.map((a) => ({
      at: a.decided_at,
      key: `a${a.approval_id}`,
      kind: 'Approver decision',
      badge: <StatusBadge status={a.decision} />,
      body: (
        <p className="text-body-sm text-body whitespace-pre-line">
          <span className="text-muted">{a.approver_name || `Approver #${a.approver_id}`}: </span>
          {a.note}
        </p>
      ),
    })),
  ].sort((a, b) => new Date(a.at) - new Date(b.at))

  if (!events.length) return <EmptyState title="No history">Nothing has been recorded for this invoice yet.</EmptyState>

  return (
    <ol className="relative border-l border-hairline-strong ml-2">
      {events.map((ev) => (
        <li key={ev.key} className="pl-6 pb-6 last:pb-0 relative">
          <span className="absolute -left-[5px] top-1.5 size-2.5 bg-primary" aria-hidden />
          <div className="flex flex-wrap items-center gap-3">
            <p className="text-title-sm">{ev.kind}</p>
            {ev.badge}
            <span className="caption text-muted">{formatDateTime(ev.at)}</span>
          </div>
          <div className="mt-1">{ev.body}</div>
        </li>
      ))}
    </ol>
  )
}

// Correction values can be JSON blobs for line items; keep them readable.
function shortValue(v) {
  if (v === null || v === undefined || v === '') return '(empty)'
  const s = String(v)
  try {
    const obj = JSON.parse(s.replace(/'/g, '"'))
    if (Array.isArray(obj)) {
      // Discount / charge / tax lines
      return obj.length
        ? obj.map((a) => `${a.kind === 'discount' ? '−' : a.kind === 'charge' ? '+' : ''}${a.label} ${a.amount}`).join(', ')
        : '(none)'
    }
    if (obj && typeof obj === 'object') {
      return obj.item_name ? `${obj.item_name} × ${obj.quantity} @ ${obj.unit_price}` : JSON.stringify(obj)
    }
  } catch {
    /* not JSON */
  }
  return s.length > 140 ? `${s.slice(0, 140)}…` : s
}

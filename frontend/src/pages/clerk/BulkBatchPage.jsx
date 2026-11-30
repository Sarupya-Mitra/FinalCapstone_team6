import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link, useLocation, useParams } from 'react-router-dom'
import { bulkApi, vendorsApi } from '../../api/endpoints'
import { ViewPdfButton, invalidateVendors } from '../../components/invoice'
import {
  Alert, Button, Container, EmptyState, ErrorState, Field, Hero, Loading, Modal, Pagination, Section,
  StatusBadge, Table, Tabs,
} from '../../components/ui'
import { formatBytes, formatDate, formatMoney } from '../../lib/format'
import { useAsync } from '../../lib/useAsync'

const PAGE = 25
const POLL_MS = 2500

const TABS = [
  { value: 'attention', label: 'Needs attention', statuses: ['needs_vendor', 'failed', 'duplicate'] },
  { value: 'ready', label: 'Ready to confirm', statuses: ['ready'] },
  { value: 'processing', label: 'Processing', statuses: ['queued', 'processing'] },
  { value: 'confirmed', label: 'Confirmed', statuses: ['confirmed'] },
  { value: 'active', label: 'All open', statuses: null },
]

const STATUS_LABEL = {
  queued: ['uploaded', 'Queued'],
  processing: ['pending_approval', 'Processing'],
  ready: ['extracted', 'Ready'],
  needs_vendor: ['warning', 'Needs vendor'],
  duplicate: ['fail', 'Duplicate'],
  failed: ['fail', 'Failed'],
  confirmed: ['approved', 'Confirmed'],
  discarded: ['closed', 'Discarded'],
}
const METHOD_LABEL = {
  deterministic: 'Exact match',
  agent: 'AI agent',
  fuzzy: 'Name match',
  manual: 'Chosen by you',
  created: 'New vendor',
}
const STAGE_LABEL = { reading: 'Reading the document', extracting: 'AI extracting fields', matching: 'Finding the vendor' }

const pct = (v) => (v === null || v === undefined ? '' : `${Math.round(Number(v) * 100)}%`)

export default function BulkBatchPage() {
  const { id } = useParams()
  const location = useLocation()
  const [tab, setTab] = useState('attention')
  const [offset, setOffset] = useState(0)
  const [notice, setNotice] = useState(null)
  const [confirming, setConfirming] = useState(false)
  const [uploadReport, setUploadReport] = useState(location.state?.justUploaded ? location.state : null)
  const [creating, setCreating] = useState(null) // the vendor suggestion open in the dialog

  const batch = useAsync(() => bulkApi.get(id), [id])
  const vendors = useAsync(() => vendorsApi.list(), [])
  const suggestions = useAsync(() => bulkApi.suggestions(id), [id])
  const statusFilter = tab === 'attention' || tab === 'processing' ? null : tab
  const items = useAsync(
    () => bulkApi.items(id, { status: statusFilter || 'active', limit: tab === 'attention' || tab === 'processing' ? 200 : PAGE, offset }),
    [id, tab, offset]
  )

  // Poll progress while files are still being processed; refresh lists when counts move
  const countsKey = JSON.stringify(batch.data?.counts || {})
  useEffect(() => {
    if (!batch.data || batch.data.complete) return
    const timer = setInterval(() => batch.reload(), POLL_MS)
    return () => clearInterval(timer)
  }, [batch.data?.complete, batch.reload]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!batch.data) return
    items.reload()
    suggestions.reload()
  }, [countsKey]) // eslint-disable-line react-hooks/exhaustive-deps

  const refreshAll = useCallback(() => {
    batch.reload()
    items.reload()
    suggestions.reload()
  }, [batch, items, suggestions])

  const visible = useMemo(() => {
    const def = TABS.find((t) => t.value === tab)
    const rows = items.data?.items || []
    return def.statuses ? rows.filter((r) => def.statuses.includes(r.status)) : rows
  }, [items.data, tab])

  async function confirmAll() {
    setConfirming(true)
    setNotice(null)
    let created = 0
    const errors = []
    try {
      // The server confirms at most 50 per call: keep going while it makes progress
      for (let round = 0; round < 10; round++) {
        const r = await bulkApi.confirm(id)
        created += r.created
        errors.push(...r.results.filter((x) => x.error))
        if (!r.remaining_ready || r.created === 0) break
      }
      setNotice({ tone: errors.length ? 'warning' : 'success', created, errors })
    } catch (err) {
      setNotice({ tone: 'error', created, errors: [{ error: err.message }] })
    } finally {
      setConfirming(false)
      refreshAll()
    }
  }

  if (batch.loading && !batch.data) return <Loading />
  if (batch.error) return <Container><Section><ErrorState error={batch.error} onRetry={batch.reload} /></Section></Container>

  const b = batch.data
  const c = b.counts
  const donePct = b.total ? Math.round((b.done / b.total) * 100) : 0
  const tabCount = {
    attention: c.needs_vendor + c.failed + c.duplicate,
    ready: c.ready,
    processing: c.queued + c.processing,
    confirmed: c.confirmed,
    active: b.total - c.confirmed - c.discarded,
  }

  return (
    <>
      <Hero
        eyebrow={`Clerk · Bulk upload #${b.batch_id}`}
        title={b.name || `Batch #${b.batch_id}`}
        actions={
          <>
            <Button onClick={confirmAll} loading={confirming} disabled={!c.ready}>
              Confirm {c.ready || ''} ready invoice{c.ready === 1 ? '' : 's'}
            </Button>
          </>
        }
      >
        {b.total} file{b.total === 1 ? '' : 's'} · {c.confirmed} confirmed · {c.ready} ready ·{' '}
        {c.needs_vendor} need a vendor{c.failed + c.duplicate ? ` · ${c.failed + c.duplicate} with problems` : ''}
      </Hero>

      <Container>
        <Section>
          <div className="space-y-4">
            {uploadReport && (
              <Alert
                tone={uploadReport.rejected?.length ? 'warning' : 'success'}
                title={`${uploadReport.accepted} file${uploadReport.accepted === 1 ? '' : 's'} uploaded`}
                onClose={() => setUploadReport(null)}
              >
                {uploadReport.rejected?.length > 0 && (
                  <ul className="mt-2 space-y-1">
                    {uploadReport.rejected.map((r, i) => (
                      <li key={i}><strong>{r.filename}</strong>: {r.error}</li>
                    ))}
                  </ul>
                )}
              </Alert>
            )}

            {notice && (
              <Alert tone={notice.tone} title={notice.title || `${notice.created} invoice${notice.created === 1 ? '' : 's'} created`} onClose={() => setNotice(null)}>
                {notice.detail && <>{notice.detail} </>}
                {notice.created > 0 && (
                  <>They are now in <Link to="/clerk" className="text-primary font-bold">your invoices</Link> with their fields filled in, ready to check and submit. </>
                )}
                {notice.errors.length > 0 && (
                  <ul className="mt-2 space-y-1">
                    {notice.errors.map((e, i) => <li key={i}>{e.item_id ? `File #${e.item_id}: ` : ''}{e.error}</li>)}
                  </ul>
                )}
              </Alert>
            )}

            {!b.complete && (
              <div className="border border-hairline p-5" aria-live="polite">
                <div className="flex flex-wrap justify-between gap-2 text-body-sm mb-2">
                  <span className="font-bold">Processing {b.done} of {b.total}</span>
                  <span className="text-muted">
                    {Object.entries(b.stages).filter(([, n]) => n).map(([s, n]) => `${n} ${STAGE_LABEL[s].toLowerCase()}`).join(' · ')
                      || `${c.queued} waiting`}
                  </span>
                </div>
                <div className="h-2 bg-surface-strong">
                  <div className="h-2 bg-primary transition-[width] duration-500" style={{ width: `${donePct}%` }} />
                </div>
                <p className="mt-2 text-caption text-muted">
                  You can leave this page; processing continues on the server. Finished files appear below as they complete.
                </p>
              </div>
            )}
          </div>
        </Section>

        {suggestions.data?.length > 0 && (
          <Section
            title="Vendors to create"
            description="These invoices come from vendors that aren't in the vendor master. The details below were read from the documents. Click a row to check the details, fill in anything missing and create the vendor. It's then assigned to every invoice in that row. New vendors start as unverified until an approver verifies them."
          >
            <VendorSuggestionsTable suggestions={suggestions.data} onOpen={setCreating} />
          </Section>
        )}
        <CreateVendorDialog
          key={creating?.group_key || 'none'}
          batchId={id}
          suggestion={creating}
          onClose={() => setCreating(null)}
          onDone={(message) => {
            setCreating(null)
            invalidateVendors()
            vendors.reload()
            setNotice({ tone: 'success', created: 0, errors: [], ...message })
            refreshAll()
          }}
        />

        <Section title="Files">
          <Tabs
            tabs={TABS.map((t) => ({ value: t.value, label: t.label, count: tabCount[t.value] }))}
            value={tab}
            onChange={(v) => { setTab(v); setOffset(0) }}
          />
          <div className="mt-6 space-y-4">
            {items.error && <ErrorState error={items.error} onRetry={items.reload} />}
            {items.loading && !items.data && <Loading />}
            {items.data && !visible.length && (
              <EmptyState title="Nothing here">
                {tab === 'attention' ? 'No file needs your attention.' : 'No files in this list.'}
              </EmptyState>
            )}
            {visible.map((item) => (
              <ItemCard key={item.item_id} item={item} vendors={vendors.data || []} onChanged={refreshAll} />
            ))}
            {statusFilter && items.data && (
              <Pagination offset={offset} limit={PAGE} total={items.data.total} onChange={setOffset} />
            )}
          </div>
        </Section>
      </Container>
    </>
  )
}

/* ---------------------------------------------------------------- one file */

function ItemCard({ item, vendors, onChanged }) {
  const [busy, setBusy] = useState(null)
  const [error, setError] = useState(null)
  const [pick, setPick] = useState('')
  const [open, setOpen] = useState(item.status === 'needs_vendor')
  const ex = item.extracted_json || {}
  const evidence = item.match_evidence || {}
  const candidates = item.vendor_candidates || []
  const [tone, label] = STATUS_LABEL[item.status] || ['uploaded', item.status]
  const editable = item.status === 'ready' || item.status === 'needs_vendor'
  const agent = item.agent_trace

  async function run(kind, fn) {
    setBusy(kind)
    setError(null)
    try {
      await fn()
      onChanged()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(null)
    }
  }
  const assign = (vendorId) => run(`assign-${vendorId}`, () => bulkApi.assignVendor(item.item_id, Number(vendorId)))

  return (
    <article className="border border-hairline bg-canvas">
      <header className="flex flex-wrap items-start justify-between gap-4 p-5">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge status={tone} label={item.status === 'processing' && item.stage ? STAGE_LABEL[item.stage] : label} />
            {item.source_type && <span className="caption uppercase text-muted">{item.source_type}</span>}
          </div>
          <p className="mt-2 text-title-sm break-all">{item.original_filename}</p>
          <p className="text-body-sm text-muted">
            {formatBytes(item.file_size_bytes)}
            {ex.invoice_number && <> · Invoice <strong className="text-ink">{ex.invoice_number}</strong></>}
            {ex.invoice_date && <> · {formatDate(ex.invoice_date)}</>}
            {ex.total_amount != null && <> · {formatMoney(ex.total_amount, ex.currency)}</>}
            {item.extraction_status && item.extraction_status !== 'success' && (
              <span className="text-[#92400e]"> · AI extraction {item.extraction_status.replace('_', ' ')}; you can enter the fields after confirming</span>
            )}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {item.has_preview && <ViewPdfButton load={() => bulkApi.pdf(item.item_id)} size="sm" />}
          {['failed', 'needs_vendor', 'ready', 'duplicate'].includes(item.status) && (
            <Button size="sm" variant="secondary" loading={busy === 'retry'} onClick={() => run('retry', () => bulkApi.retry(item.item_id))}>
              {item.status === 'failed' ? 'Retry' : 'Re-run'}
            </Button>
          )}
          {!['confirmed', 'processing', 'discarded'].includes(item.status) && (
            <Button size="sm" variant="ghost" loading={busy === 'discard'} onClick={() => run('discard', () => bulkApi.discard(item.item_id))}>
              Discard
            </Button>
          )}
          {item.invoice_id && (
            <Link to={`/clerk/invoices/${item.invoice_id}`} className="label-upper self-center hover:text-primary">
              Open invoice #{item.invoice_id} ›
            </Link>
          )}
        </div>
      </header>

      {(item.error_message || error) && (
        <div className="px-5 pb-4">
          <Alert tone="error">
            {error || item.error_message}
            {item.duplicate_of_invoice_id && item.status === 'duplicate' && (
              <> <Link to={`/clerk/invoices/${item.duplicate_of_invoice_id}`} className="text-primary font-bold">Open invoice #{item.duplicate_of_invoice_id}</Link></>
            )}
          </Alert>
        </div>
      )}

      {(item.matched_vendor_id || item.status === 'needs_vendor') && (
        <div className="border-t border-hairline p-5 grid lg:grid-cols-2 gap-6">
          <div>
            <p className="caption uppercase text-muted mb-2">Vendor</p>
            {item.matched_vendor_id ? (
              <>
                <p className="text-title-sm">
                  {item.matched_vendor_name}{' '}
                  {item.matched_vendor_verification && item.matched_vendor_verification !== 'verified' && (
                    <StatusBadge status={item.matched_vendor_verification} />
                  )}
                </p>
                <p className="text-body-sm text-muted">
                  {METHOD_LABEL[item.match_method] || item.match_method}
                  {item.match_confidence != null && item.match_method !== 'manual' && item.match_method !== 'created' && <> · {pct(item.match_confidence)} confidence</>}
                </p>
              </>
            ) : (
              <p className="text-title-sm text-[#92400e]">No registered vendor matched</p>
            )}
            {(evidence.reasons || []).length > 0 && (
              <ul className="mt-3 space-y-1 text-body-sm">
                {evidence.reasons.map((r, i) => <li key={i} className="flex gap-2"><span className="text-[#166534]">✓</span>{r}</li>)}
              </ul>
            )}
            {(evidence.warnings || []).length > 0 && (
              <ul className="mt-3 space-y-1 text-body-sm">
                {evidence.warnings.map((w, i) => <li key={i} className="flex gap-2 text-[#92400e]"><span>!</span>{w}</li>)}
              </ul>
            )}
            {item.status === 'needs_vendor' && item.new_vendor_draft && (
              <p className="mt-3 text-body-sm text-muted">A prefilled vendor is suggested under “Vendors to create” above.</p>
            )}

            {editable && (
              <div className="mt-4 flex flex-wrap items-end gap-2">
                <Field label={item.matched_vendor_id ? 'Change vendor' : 'Assign an existing vendor'} className="min-w-[220px] flex-1">
                  <select className="field" value={pick} onChange={(e) => setPick(e.target.value)} disabled={!!busy}>
                    <option value="">Select a vendor</option>
                    {vendors.filter((v) => v.active).map((v) => (
                      <option key={v.vendor_id} value={v.vendor_id}>{v.vendor_name}{v.tax_id ? ` · ${v.tax_id}` : ''}</option>
                    ))}
                  </select>
                </Field>
                <Button size="sm" disabled={!pick} loading={busy === `assign-${pick}`} onClick={() => assign(pick)}>Assign</Button>
              </div>
            )}
          </div>

          <div>
            <p className="caption uppercase text-muted mb-2">Other vendors it might belong to</p>
            {candidates.length === 0 ? (
              <p className="text-body-sm text-muted">No other registered vendor resembles this invoice.</p>
            ) : (
              <ul className="space-y-3">
                {candidates.map((cand) => (
                  <li key={cand.vendor_id} className="bg-surface-soft p-3">
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0">
                        <p className="text-title-sm">
                          {cand.vendor_name} <span className="text-muted font-normal text-body-sm">· {pct(cand.score)}</span>
                        </p>
                        <p className="text-caption text-muted">{cand.reasons.join(' · ')}</p>
                      </div>
                      {editable && (
                        <Button size="sm" variant="secondary" loading={busy === `assign-${cand.vendor_id}`}
                          disabled={!cand.active} onClick={() => assign(cand.vendor_id)}>
                          Use this
                        </Button>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
            )}

            {agent && (
              <div className="mt-4">
                <button type="button" className="label-upper text-muted hover:text-ink" onClick={() => setOpen((o) => !o)}>
                  {open ? '▾' : '▸'} How the AI agent decided
                </button>
                {open && (
                  <div className="mt-2 text-body-sm space-y-1">
                    {(agent.trace || []).length === 0 && <p className="text-muted">No lookups were needed.</p>}
                    {(agent.trace || []).map((t, i) => (
                      <p key={i}>
                        <code className="text-caption">{t.tool}</code>
                        {Object.keys(t.args || {}).length > 0 && <span className="text-muted"> ({Object.values(t.args).join(', ')})</span>}
                        <span className="text-muted"> → {t.results} result{t.results === 1 ? '' : 's'}</span>
                      </p>
                    ))}
                    {agent.decision && <p><strong>Decision:</strong> {agent.decision.decision.replace('_', ' ')}: {agent.decision.reason}</p>}
                    {agent.error && <p className="text-[#92400e]">The agent was unavailable ({agent.error}); the exact lookups decided.</p>}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </article>
  )
}

/* ---------------------------------------------------------------- new vendor suggestion */

const VENDOR_FIELDS = [
  ['vendor_name', 'Vendor name', true],
  ['tax_id', 'Tax ID (GSTIN / VAT)', true],
  ['contact_reference', 'Contact (email or person)', true],
  ['email_domain', 'Email domain'],
  ['phone', 'Phone'],
  ['payment_terms_days', 'Payment terms (days)'],
  ['registered_address', 'Registered address', false, true],
  ['bank_account_number', 'Bank account number'],
]

const REQUIRED_FIELDS = VENDOR_FIELDS.filter(([, , required]) => required).map(([k]) => k)
const draftMissing = (draft = {}) => REQUIRED_FIELDS.filter((k) => !String(draft[k] ?? '').trim())

function VendorSuggestionsTable({ suggestions, onOpen }) {
  return (
    <Table
      rows={suggestions}
      rowKey={(r) => r.group_key}
      onRowClick={onOpen}
      columns={[
        {
          key: 'vendor',
          header: 'Vendor on the invoice',
          render: (r) => (
            <div className="min-w-0">
              <p className="font-bold">{r.draft?.vendor_name || <span className="text-[#92400e]">Name not found</span>}</p>
              {r.draft?.registered_address && (
                <p className="caption text-muted truncate max-w-64" title={r.draft.registered_address}>{r.draft.registered_address}</p>
              )}
            </div>
          ),
        },
        { key: 'tax_id', header: 'Tax ID', render: (r) => r.draft?.tax_id || <span className="text-muted">—</span> },
        {
          key: 'contact',
          header: 'Contact',
          render: (r) => r.draft?.contact_reference || r.draft?.phone || <span className="text-muted">—</span>,
        },
        {
          key: 'files',
          header: 'Invoices',
          render: (r) => (
            <div className="min-w-0">
              <p className="font-bold">{r.count}</p>
              <p className="caption text-muted truncate max-w-48" title={r.files.join(', ')}>{r.files.join(', ')}</p>
            </div>
          ),
        },
        {
          key: 'similar',
          header: 'Similar existing vendor',
          render: (r) => {
            const top = r.similar_vendors?.[0]
            return top
              ? <span>{top.vendor_name} <span className="text-muted">· {pct(top.score)}</span></span>
              : <span className="text-muted">None</span>
          },
        },
        {
          key: 'missing',
          header: 'Details',
          render: (r) => {
            const missing = draftMissing(r.draft)
            return missing.length
              ? <StatusBadge status="warning" label={`${missing.length} to fill in`} />
              : <StatusBadge status="approved" label="Complete" />
          },
        },
        {
          key: 'go',
          header: '',
          align: 'right',
          render: (r) => (
            <Button size="sm" onClick={(e) => { e.stopPropagation(); onOpen(r) }}>
              Create vendor
            </Button>
          ),
        },
      ]}
    />
  )
}

function CreateVendorDialog({ batchId, suggestion, onClose, onDone }) {
  const [form, setForm] = useState(() => {
    const d = suggestion?.draft || {}
    return Object.fromEntries(VENDOR_FIELDS.map(([k]) => [k, d[k] ?? (k === 'payment_terms_days' ? 30 : '')]))
  })
  const [busy, setBusy] = useState(null)
  const [error, setError] = useState(null)
  const [touched, setTouched] = useState(false)
  if (!suggestion) return null
  const missing = draftMissing(form)
  // payment_terms_days is always prefilled with the default (30), not read from the document
  const fromDocument = (k) => k !== 'payment_terms_days' && String(suggestion.draft?.[k] ?? '').trim() !== ''

  async function create() {
    setTouched(true)
    if (missing.length) return
    setBusy('create')
    setError(null)
    const vendor = {}
    for (const [k] of VENDOR_FIELDS) {
      const v = typeof form[k] === 'string' ? form[k].trim() : form[k]
      if (v !== '' && v !== null && v !== undefined) vendor[k] = k === 'payment_terms_days' ? Number(v) : v
    }
    try {
      const r = await bulkApi.createVendor(batchId, vendor, suggestion.item_ids)
      onDone({
        title: `${r.vendor.vendor_name} created`,
        detail: `Assigned to ${r.assigned} invoice${r.assigned === 1 ? '' : 's'}. They are now ready to confirm.`,
      })
    } catch (err) {
      setError(err.detail?.existing_vendor_id
        ? `${err.message} (vendor #${err.detail.existing_vendor_id})`
        : err.message)
    } finally {
      setBusy(null)
    }
  }

  async function useExisting(vendor) {
    setBusy(`use-${vendor.vendor_id}`)
    setError(null)
    try {
      for (const itemId of suggestion.item_ids) await bulkApi.assignVendor(itemId, vendor.vendor_id)
      onDone({
        title: `${vendor.vendor_name} assigned`,
        detail: `Assigned to ${suggestion.count} invoice${suggestion.count === 1 ? '' : 's'}.`,
      })
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(null)
    }
  }

  return (
    <Modal
      open
      wide
      title="Create vendor"
      onClose={busy ? () => {} : onClose}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={!!busy}>Cancel</Button>
          <Button onClick={create} loading={busy === 'create'} disabled={!!busy}>
            Create & assign{suggestion.count > 1 ? ` to ${suggestion.count} invoices` : ''}
          </Button>
        </>
      }
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <p className="text-body-sm text-muted min-w-0">
          Read from {suggestion.count === 1 ? 'the invoice' : `${suggestion.count} invoices`}:{' '}
          <span className="text-ink break-all">{suggestion.files.join(', ')}</span>
        </p>
        <ViewPdfButton load={() => bulkApi.pdf(suggestion.item_ids[0])} size="sm" />
      </div>
      <p className="mt-2 text-body-sm text-muted">
        Fields marked * are required. Values read from the document are prefilled; check them against the PDF.
      </p>

      {error && <Alert tone="error" className="mt-4">{error}</Alert>}

      <div className="mt-5 grid sm:grid-cols-2 gap-4">
        {VENDOR_FIELDS.map(([key, label, required, wide]) => (
          <Field
            key={key}
            htmlFor={`vendor-${key}`}
            label={`${label}${required ? ' *' : ''}`}
            className={wide ? 'sm:col-span-2' : ''}
            error={touched && required && missing.includes(key) ? 'Not found on the invoice: please fill in' : undefined}
            hint={
              key === 'bank_account_number' && form.bank_account_number
                ? 'Read from the invoice. An approver verifies it before payment.'
                : fromDocument(key) ? 'From the document' : undefined
            }
          >
            {wide ? (
              <textarea id={`vendor-${key}`} className="field !h-auto min-h-[72px] py-3" value={form[key]} maxLength={500}
                onChange={(e) => setForm((f) => ({ ...f, [key]: e.target.value }))} />
            ) : (
              <input id={`vendor-${key}`}
                className={`field ${touched && required && missing.includes(key) ? 'field-error' : ''}`}
                value={form[key]}
                type={key === 'payment_terms_days' ? 'number' : 'text'}
                min={key === 'payment_terms_days' ? 0 : undefined}
                max={key === 'payment_terms_days' ? 365 : undefined}
                onChange={(e) => setForm((f) => ({ ...f, [key]: e.target.value }))} />
            )}
          </Field>
        ))}
      </div>

      {suggestion.similar_vendors?.length > 0 && (
        <div className="mt-6 pt-4 border-t border-hairline">
          <p className="caption uppercase text-muted mb-2">Or is it one of these existing vendors?</p>
          <ul className="space-y-2">
            {suggestion.similar_vendors.map((v) => (
              <li key={v.vendor_id} className="flex items-center justify-between gap-3 text-body-sm bg-surface-soft p-3">
                <span className="min-w-0">
                  <strong>{v.vendor_name}</strong> <span className="text-muted">· {pct(v.score)} · {v.reasons.join(' · ')}</span>
                </span>
                <Button size="sm" variant="secondary" loading={busy === `use-${v.vendor_id}`} disabled={!v.active || !!busy}
                  onClick={() => useExisting(v)}>
                  Use this
                </Button>
              </li>
            ))}
          </ul>
        </div>
      )}
    </Modal>
  )
}

import { useState } from 'react'
import { useParams } from 'react-router-dom'
import { grnsApi, purchaseOrdersApi } from '../../api/endpoints'
import { useAuth } from '../../auth/AuthContext'
import {
  Alert,
  Button,
  ButtonLink,
  Container,
  EmptyState,
  ErrorState,
  Field,
  Hero,
  KeyValue,
  Loading,
  Modal,
  Section,
  StatusBadge,
  Table,
  TextLink,
} from '../../components/ui'
import { formatDate, formatDateTime, formatMoney, formatNumber, toNumber } from '../../lib/format'
import { useAsync } from '../../lib/useAsync'
import { PurchaseOrderModal } from './PurchaseOrdersPage'

const RECEIVABLE = ['open', 'partially_received']
const INVOICE_LINK = { clerk: (id) => `/clerk/invoices/${id}`, approver: (id) => `/approver/invoices/${id}`, auditor: (id) => `/auditor/invoices/${id}` }

export default function PurchaseOrderDetailPage() {
  const { id } = useParams()
  const { user } = useAuth()
  const canEdit = user?.role === 'clerk'
  const po = useAsync(() => purchaseOrdersApi.get(id), [id])
  const [modal, setModal] = useState(null) // 'grn' | 'edit' | 'close' | 'cancel'
  const [grnView, setGrnView] = useState(null)
  const [notice, setNotice] = useState(null)

  if (po.loading && !po.data) return <Loading />
  if (po.error && !po.data)
    return (
      <Container className="py-10">
        <ErrorState error={po.error} onRetry={po.reload} />
        <TextLink to="/purchase-orders">Back to purchase orders</TextLink>
      </Container>
    )

  const p = po.data
  const editable = canEdit && p.status === 'open' && p.grns.length === 0
  const done = (text) => (updated) => {
    setModal(null)
    setNotice(text)
    if (updated?.po_id) po.setData(updated)
    else po.reload()
  }

  return (
    <>
      <Hero
        eyebrow={
          <span className="inline-flex items-center gap-3">
            Purchase order <StatusBadge status={p.status} />
          </span>
        }
        title={p.po_number}
        actions={
          <div className="flex flex-wrap gap-3">
            {canEdit && RECEIVABLE.includes(p.status) && (
              <Button variant="on-dark" onClick={() => setModal('grn')}>
                Record goods receipt
              </Button>
            )}
            <ButtonLink to="/purchase-orders" variant="on-dark">
              ‹ All purchase orders
            </ButtonLink>
          </div>
        }
      >
        {p.vendor_name} · ordered {formatDate(p.order_date)}
      </Hero>

      <Container>
        {notice && (
          <Alert tone="success" className="mt-8" onClose={() => setNotice(null)}>
            {notice}
          </Alert>
        )}

        <Section title="Order">
          <div className="bg-surface-soft p-6">
            <KeyValue
              cols={4}
              items={[
                ['Vendor', p.vendor_name],
                ['Order date', formatDate(p.order_date)],
                ['Expected delivery', formatDate(p.expected_delivery_date)],
                ['Currency', p.currency],
                ['Subtotal', formatMoney(p.subtotal, p.currency)],
                ['Tax', formatMoney(p.tax_amount, p.currency)],
                ['Total', <strong key="t">{formatMoney(p.total_amount, p.currency)}</strong>],
                ['Last updated', formatDateTime(p.updated_at)],
              ]}
            />
            {p.notes && <p className="mt-5 text-body-sm text-muted whitespace-pre-line">{p.notes}</p>}
          </div>
          {canEdit && (editable || p.status !== 'cancelled') && p.status !== 'closed' && (
            <div className="mt-4 flex flex-wrap gap-3">
              {editable && (
                <Button variant="secondary" size="sm" onClick={() => setModal('edit')}>
                  Edit
                </Button>
              )}
              {editable && (
                <Button variant="danger" size="sm" onClick={() => setModal('cancel')}>
                  Cancel PO
                </Button>
              )}
              {p.status !== 'cancelled' && (
                <Button variant="secondary" size="sm" onClick={() => setModal('close')}>
                  Close PO
                </Button>
              )}
            </div>
          )}
        </Section>

        <Section title="Lines" description="Accepted = received minus rejected. Three-way matching compares invoiced quantities with accepted quantities.">
          <Table
            rows={p.items}
            rowKey={(r) => r.po_item_id}
            columns={[
              { key: 'line_no', header: '#', render: (r) => <span className="text-muted">{r.line_no}</span> },
              { key: 'item_name', header: 'Item', render: (r) => <span className="font-bold">{r.item_name}</span> },
              { key: 'quantity_ordered', header: 'Ordered', align: 'right', render: (r) => formatNumber(r.quantity_ordered, 3) },
              { key: 'unit_price', header: 'Unit price', align: 'right', render: (r) => formatMoney(r.unit_price, p.currency) },
              { key: 'line_total', header: 'Line total', align: 'right', render: (r) => formatMoney(r.line_total, p.currency) },
              { key: 'quantity_received', header: 'Received', align: 'right', render: (r) => formatNumber(r.quantity_received, 3) },
              {
                key: 'quantity_rejected',
                header: 'Rejected',
                align: 'right',
                render: (r) => <span className={toNumber(r.quantity_rejected) ? 'text-error' : ''}>{formatNumber(r.quantity_rejected, 3)}</span>,
              },
              {
                key: 'quantity_accepted',
                header: 'Accepted',
                align: 'right',
                render: (r) => {
                  const short = toNumber(r.quantity_accepted) < toNumber(r.quantity_ordered)
                  return <strong className={short ? 'text-[#92400e]' : 'text-[#166534]'}>{formatNumber(r.quantity_accepted, 3)}</strong>
                },
              },
            ]}
          />
        </Section>

        <div className="grid lg:grid-cols-2 gap-x-10">
          <Section title="Goods receipts">
            <Table
              rows={p.grns}
              rowKey={(r) => r.grn_id}
              onRowClick={(r) => setGrnView(r.grn_id)}
              empty={<EmptyState title="Nothing received yet" />}
              columns={[
                { key: 'grn_number', header: 'GRN', render: (r) => <span className="font-bold">{r.grn_number}</span> },
                { key: 'received_date', header: 'Received', render: (r) => formatDate(r.received_date) },
                { key: 'received_by', header: 'By' },
              ]}
            />
          </Section>
          <Section title="Invoices">
            <Table
              rows={p.invoices}
              rowKey={(r) => r.invoice_id}
              empty={<EmptyState title="No invoices linked" />}
              columns={[
                {
                  key: 'invoice_number',
                  header: 'Invoice',
                  render: (r) => <TextLink to={INVOICE_LINK[user?.role]?.(r.invoice_id)}>{r.invoice_number || `#${r.invoice_id}`}</TextLink>,
                },
                { key: 'status', header: 'Status', render: (r) => <StatusBadge status={r.status} /> },
                { key: 'total_amount', header: 'Total', align: 'right', render: (r) => formatMoney(r.total_amount, p.currency) },
              ]}
            />
          </Section>
        </div>
      </Container>

      {modal === 'grn' && <GrnModal po={p} onClose={() => setModal(null)} onSaved={done('Goods receipt recorded.')} />}
      {modal === 'edit' && <PurchaseOrderModal po={p} onClose={() => setModal(null)} onSaved={done('Purchase order updated.')} />}
      {(modal === 'close' || modal === 'cancel') && (
        <ConfirmStatus
          action={modal}
          po={p}
          onClose={() => setModal(null)}
          onDone={done(modal === 'close' ? 'Purchase order closed.' : 'Purchase order cancelled.')}
        />
      )}
      {grnView && <GrnViewModal id={grnView} currency={p.currency} onClose={() => setGrnView(null)} />}
    </>
  )
}

function ConfirmStatus({ action, po, onClose, onDone }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const run = async () => {
    setBusy(true)
    setError(null)
    try {
      onDone(await (action === 'close' ? purchaseOrdersApi.close(po.po_id) : purchaseOrdersApi.cancel(po.po_id)))
    } catch (ex) {
      setError(ex.message)
      setBusy(false)
    }
  }
  return (
    <Modal
      open
      title={action === 'close' ? `Close ${po.po_number}?` : `Cancel ${po.po_number}?`}
      onClose={onClose}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={busy}>
            Back
          </Button>
          <Button variant={action === 'cancel' ? 'danger' : 'primary'} onClick={run} loading={busy}>
            {action === 'close' ? 'Close PO' : 'Cancel PO'}
          </Button>
        </>
      }
    >
      {error && <Alert tone="error" className="mb-4">{error}</Alert>}
      <p className="text-body-md">
        {action === 'close'
          ? 'No more goods can be received against a closed purchase order. Invoices already linked stay linked.'
          : 'A cancelled purchase order cannot receive goods or be linked to invoices. This cannot be undone.'}
      </p>
    </Modal>
  )
}

function GrnModal({ po, onClose, onSaved }) {
  const open = po.items.filter((i) => toNumber(i.quantity_accepted) < toNumber(i.quantity_ordered))
  const [form, setForm] = useState({
    grn_number: '',
    received_date: new Date().toISOString().slice(0, 10),
    received_by: '',
    notes: '',
    lines: Object.fromEntries(
      open.map((i) => [i.po_item_id, { received: String(toNumber(i.quantity_ordered) - toNumber(i.quantity_accepted)), rejected: '0' }])
    ),
  })
  const [showErrors, setShowErrors] = useState(false)
  const [error, setError] = useState(null)
  const [saving, setSaving] = useState(false)

  const set = (f) => (e) => setForm((s) => ({ ...s, [f]: e.target.value }))
  const setLine = (id, f) => (e) => setForm((s) => ({ ...s, lines: { ...s.lines, [id]: { ...s.lines[id], [f]: e.target.value } } }))

  const errors = {}
  if (!form.grn_number.trim()) errors.grn_number = 'Required'
  if (!form.received_by.trim()) errors.received_by = 'Required'
  if (!form.received_date) errors.received_date = 'Required'
  else if (form.received_date < po.order_date) errors.received_date = 'Before the order date'
  let anyReceived = false
  for (const item of open) {
    const l = form.lines[item.po_item_id]
    const received = toNumber(l.received)
    const rejected = toNumber(l.rejected) ?? 0
    const remaining = toNumber(item.quantity_ordered) - toNumber(item.quantity_accepted)
    if (received === null || received < 0) errors[`r${item.po_item_id}`] = '≥ 0'
    else if (rejected < 0 || rejected > received) errors[`r${item.po_item_id}`] = 'Rejected > received'
    else if (received - rejected > remaining) errors[`r${item.po_item_id}`] = `Max ${formatNumber(remaining, 3)} accepted`
    if (received > 0) anyReceived = true
  }
  if (!anyReceived) errors.lines = 'Receive at least one item'
  const err = (k) => (showErrors ? errors[k] : undefined)

  const onSubmit = async (e) => {
    e.preventDefault()
    setShowErrors(true)
    if (Object.keys(errors).length) return
    setSaving(true)
    setError(null)
    try {
      await grnsApi.create({
        grn_number: form.grn_number.trim(),
        po_id: po.po_id,
        received_date: form.received_date,
        received_by: form.received_by.trim(),
        notes: form.notes.trim() || null,
        items: open
          .map((i) => ({ po_item_id: i.po_item_id, quantity_received: form.lines[i.po_item_id].received, quantity_rejected: form.lines[i.po_item_id].rejected || '0' }))
          .filter((l) => toNumber(l.quantity_received) > 0),
      })
      onSaved()
    } catch (ex) {
      setError(ex.message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open
      title={`Goods receipt for ${po.po_number}`}
      onClose={onClose}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button type="submit" form="grn-form" loading={saving}>
            Record receipt
          </Button>
        </>
      }
    >
      <form id="grn-form" onSubmit={onSubmit} className="space-y-5" noValidate>
        {error && <Alert tone="error">{error}</Alert>}
        <div className="grid sm:grid-cols-2 gap-4">
          <Field label="GRN number" error={err('grn_number')} htmlFor="grn-no">
            <input id="grn-no" className="field" value={form.grn_number} onChange={set('grn_number')} autoFocus />
          </Field>
          <Field label="Received date" error={err('received_date')} htmlFor="grn-date">
            <input id="grn-date" type="date" className="field" value={form.received_date} onChange={set('received_date')} />
          </Field>
          <Field label="Received by" error={err('received_by')} htmlFor="grn-by" className="sm:col-span-2">
            <input id="grn-by" className="field" value={form.received_by} onChange={set('received_by')} placeholder="e.g. Stores - Pune" />
          </Field>
        </div>

        <div>
          <p className="caption uppercase text-muted mb-2">Quantities</p>
          {err('lines') && <p className="text-caption text-error mb-2">{errors.lines}</p>}
          <div className="space-y-3">
            {open.map((i) => (
              <div key={i.po_item_id} className="grid grid-cols-[1fr_90px_90px] gap-2 items-start">
                <div className="pt-2">
                  <p className="text-body-sm font-bold">{i.item_name}</p>
                  <p className="text-caption text-muted">
                    Ordered {formatNumber(i.quantity_ordered, 3)} · accepted so far {formatNumber(i.quantity_accepted, 3)}
                  </p>
                  {err(`r${i.po_item_id}`) && <p className="text-caption text-error">{errors[`r${i.po_item_id}`]}</p>}
                </div>
                <Field label="Received">
                  <input className="field field-sm tabular-nums" inputMode="decimal" value={form.lines[i.po_item_id].received} onChange={setLine(i.po_item_id, 'received')} aria-label={`Received ${i.item_name}`} />
                </Field>
                <Field label="Rejected">
                  <input className="field field-sm tabular-nums" inputMode="decimal" value={form.lines[i.po_item_id].rejected} onChange={setLine(i.po_item_id, 'rejected')} aria-label={`Rejected ${i.item_name}`} />
                </Field>
              </div>
            ))}
          </div>
        </div>

        <Field label="Notes" htmlFor="grn-notes" hint="E.g. reason for rejected items.">
          <textarea id="grn-notes" className="field min-h-20" value={form.notes} onChange={set('notes')} maxLength={2000} />
        </Field>
      </form>
    </Modal>
  )
}

function GrnViewModal({ id, onClose }) {
  const grn = useAsync(() => grnsApi.get(id), [id])
  const g = grn.data
  return (
    <Modal open title={g ? g.grn_number : 'Goods receipt'} onClose={onClose}>
      {grn.loading && !g ? (
        <Loading />
      ) : grn.error ? (
        <ErrorState error={grn.error} onRetry={grn.reload} />
      ) : (
        <div className="space-y-5">
          <KeyValue
            cols={2}
            items={[
              ['Received', formatDate(g.received_date)],
              ['Received by', g.received_by],
              ['Recorded', formatDateTime(g.created_at)],
              ['Purchase order', g.po_number],
            ]}
          />
          <Table
            rows={g.items}
            rowKey={(r) => r.grn_item_id}
            columns={[
              { key: 'item_name', header: 'Item' },
              { key: 'quantity_received', header: 'Received', align: 'right', render: (r) => formatNumber(r.quantity_received, 3) },
              { key: 'quantity_rejected', header: 'Rejected', align: 'right', render: (r) => formatNumber(r.quantity_rejected, 3) },
            ]}
          />
          {g.notes && <p className="text-body-sm text-muted whitespace-pre-line">{g.notes}</p>}
        </div>
      )}
    </Modal>
  )
}

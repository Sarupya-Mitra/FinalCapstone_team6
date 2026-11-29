import { useState } from 'react'
import CostCenterSelect from '../../components/CostCenterSelect'
import { useNavigate } from 'react-router-dom'
import { purchaseOrdersApi } from '../../api/endpoints'
import { useAuth } from '../../auth/AuthContext'
import { useVendors } from '../../components/invoice'
import {
  Alert,
  Button,
  Container,
  EmptyState,
  ErrorState,
  Field,
  FilterChips,
  Hero,
  Loading,
  Modal,
  Section,
  StatusBadge,
  Table,
} from '../../components/ui'
import { formatDate, formatMoney, toNumber } from '../../lib/format'
import { useAsync } from '../../lib/useAsync'

export const PO_STATUSES = ['open', 'partially_received', 'received', 'closed', 'cancelled']

export default function PurchaseOrdersPage() {
  const { user } = useAuth()
  const navigate = useNavigate()
  const canEdit = user?.role === 'clerk'
  const [status, setStatus] = useState(null)
  const [query, setQuery] = useState('')
  const [creating, setCreating] = useState(false)
  const pos = useAsync(() => purchaseOrdersApi.list({ status }), [status])

  const q = query.trim().toLowerCase()
  const rows = (pos.data || []).filter(
    (p) => !q || p.po_number.toLowerCase().includes(q) || p.vendor_name.toLowerCase().includes(q)
  )

  return (
    <>
      <Hero
        eyebrow="Procurement"
        title="Purchase orders"
        actions={canEdit && <Button onClick={() => setCreating(true)}>New purchase order</Button>}
      >
        What was ordered, from whom and at what price, and how much of it has been received. Invoices are matched
        against these.
      </Hero>

      <Container>
        <Section>
          <div className="flex flex-col md:flex-row md:items-center gap-4 mb-6">
            <div className="flex-1 min-w-0">
              <FilterChips
                value={status}
                onChange={setStatus}
                options={[{ value: null, label: 'All' }, ...PO_STATUSES.map((s) => ({ value: s, label: s.replace('_', ' ') }))]}
              />
            </div>
            <input
              className="field field-sm md:w-72"
              placeholder="Search PO number or vendor"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              aria-label="Search purchase orders"
            />
          </div>

          {pos.loading && !pos.data ? (
            <Loading />
          ) : pos.error ? (
            <ErrorState error={pos.error} onRetry={pos.reload} />
          ) : (
            <Table
              rows={rows}
              rowKey={(r) => r.po_id}
              onRowClick={(r) => navigate(`/purchase-orders/${r.po_id}`)}
              empty={
                <EmptyState
                  title={pos.data?.length ? 'No purchase orders match' : 'No purchase orders yet'}
                  action={canEdit && !pos.data?.length && <Button onClick={() => setCreating(true)}>New purchase order</Button>}
                />
              }
              columns={[
                { key: 'po_number', header: 'PO number', render: (r) => <span className="font-bold">{r.po_number}</span> },
                { key: 'vendor_name', header: 'Vendor' },
                { key: 'order_date', header: 'Ordered', render: (r) => formatDate(r.order_date) },
                { key: 'status', header: 'Status', render: (r) => <StatusBadge status={r.status} /> },
                { key: 'grn_count', header: 'GRNs', align: 'right' },
                { key: 'invoice_count', header: 'Invoices', align: 'right' },
                { key: 'total_amount', header: 'Total', align: 'right', render: (r) => formatMoney(r.total_amount, r.currency) },
              ]}
            />
          )}
        </Section>
      </Container>

      {creating && (
        <PurchaseOrderModal
          onClose={() => setCreating(false)}
          onSaved={(po) => navigate(`/purchase-orders/${po.po_id}`)}
        />
      )}
    </>
  )
}

const emptyLine = () => ({ item_name: '', quantity: '', unit_price: '' })
const today = () => new Date().toISOString().slice(0, 10)

// Used for both "new" and "edit" (only open POs without GRNs can be edited).
export function PurchaseOrderModal({ po, onClose, onSaved }) {
  const { vendors } = useVendors()
  const [form, setForm] = useState(() =>
    po
      ? {
          po_number: po.po_number,
          vendor_id: String(po.vendor_id),
          order_date: po.order_date,
          expected_delivery_date: po.expected_delivery_date || '',
          cost_center_id: po.cost_center_id ?? null,
          currency: po.currency,
          tax_amount: String(po.tax_amount),
          notes: po.notes || '',
          items: po.items.map((i) => ({
            item_name: i.item_name,
            quantity: String(toNumber(i.quantity_ordered)),
            unit_price: String(i.unit_price),
          })),
        }
      : { po_number: '', vendor_id: '', order_date: today(), expected_delivery_date: '', currency: 'INR', tax_amount: '0', notes: '', cost_center_id: null, items: [emptyLine()] }
  )
  const [showErrors, setShowErrors] = useState(false)
  const [error, setError] = useState(null)
  const [saving, setSaving] = useState(false)

  const selectable = vendors.filter((v) => (v.active && v.verification_status !== 'suspended') || String(v.vendor_id) === form.vendor_id)
  const set = (f) => (e) => setForm((s) => ({ ...s, [f]: e.target.value }))
  const setLine = (i, f) => (e) =>
    setForm((s) => ({ ...s, items: s.items.map((l, j) => (j === i ? { ...l, [f]: e.target.value } : l)) }))

  const lineTotal = (l) => (toNumber(l.quantity) || 0) * (toNumber(l.unit_price) || 0)
  const subtotal = form.items.reduce((sum, l) => sum + lineTotal(l), 0)
  const total = subtotal + (toNumber(form.tax_amount) || 0)

  const errors = {}
  if (!form.po_number.trim()) errors.po_number = 'Required'
  if (!form.vendor_id) errors.vendor_id = 'Choose a vendor'
  if (!form.order_date) errors.order_date = 'Required'
  if (form.expected_delivery_date && form.expected_delivery_date < form.order_date) errors.expected_delivery_date = 'Before the order date'
  if (!/^[A-Za-z]{3}$/.test(form.currency)) errors.currency = '3-letter code'
  if (!(toNumber(form.tax_amount) >= 0)) errors.tax_amount = 'Zero or more'
  form.items.forEach((l, i) => {
    if (!l.item_name.trim()) errors[`item_name_${i}`] = 'Required'
    if (!(toNumber(l.quantity) > 0)) errors[`quantity_${i}`] = '> 0'
    if (!(toNumber(l.unit_price) >= 0) || l.unit_price === '') errors[`unit_price_${i}`] = '≥ 0'
  })
  const err = (k) => (showErrors ? errors[k] : undefined)

  const onSubmit = async (e) => {
    e.preventDefault()
    setShowErrors(true)
    if (Object.keys(errors).length) return
    const payload = {
      po_number: form.po_number.trim(),
      vendor_id: Number(form.vendor_id),
      order_date: form.order_date,
      expected_delivery_date: form.expected_delivery_date || null,
      currency: form.currency.toUpperCase(),
      tax_amount: form.tax_amount,
      notes: form.notes.trim() || null,
      cost_center_id: form.cost_center_id,
      items: form.items.map((l) => ({ item_name: l.item_name.trim(), quantity: l.quantity, unit_price: l.unit_price })),
    }
    setSaving(true)
    setError(null)
    try {
      onSaved(po ? await purchaseOrdersApi.update(po.po_id, payload) : await purchaseOrdersApi.create(payload))
    } catch (ex) {
      setError(ex.message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open
      title={po ? `Edit ${po.po_number}` : 'New purchase order'}
      onClose={onClose}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button type="submit" form="po-form" loading={saving}>
            {po ? 'Save changes' : 'Create purchase order'}
          </Button>
        </>
      }
    >
      <form id="po-form" onSubmit={onSubmit} className="space-y-5" noValidate>
        {error && <Alert tone="error">{error}</Alert>}
        <div className="grid sm:grid-cols-2 gap-4">
          <Field label="PO number" error={err('po_number')} htmlFor="po-number">
            <input id="po-number" className="field" value={form.po_number} onChange={set('po_number')} autoFocus placeholder="PO-2026-0201" />
          </Field>
          <Field label="Vendor" error={err('vendor_id')} htmlFor="po-vendor">
            <select id="po-vendor" className="field" value={form.vendor_id} onChange={set('vendor_id')}>
              <option value="">Select…</option>
              {selectable.map((v) => (
                <option key={v.vendor_id} value={v.vendor_id}>
                  {v.vendor_name}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Order date" error={err('order_date')} htmlFor="po-date">
            <input id="po-date" type="date" className="field" value={form.order_date} onChange={set('order_date')} />
          </Field>
          <Field label="Expected delivery" error={err('expected_delivery_date')} htmlFor="po-exp">
            <input id="po-exp" type="date" className="field" value={form.expected_delivery_date} onChange={set('expected_delivery_date')} />
          </Field>
          <Field label="Currency" error={err('currency')} htmlFor="po-cur">
            <input id="po-cur" className="field uppercase" maxLength={3} value={form.currency} onChange={set('currency')} />
          </Field>
          <Field label="Tax amount" error={err('tax_amount')} htmlFor="po-tax">
            <input id="po-tax" className="field tabular-nums" inputMode="decimal" value={form.tax_amount} onChange={set('tax_amount')} />
          </Field>
        </div>

        <div>
          <p className="caption uppercase text-muted mb-2">Line items</p>
          <div className="space-y-3">
            {form.items.map((l, i) => (
              <div key={i} className="grid grid-cols-[1fr_70px_100px_auto] gap-2 items-start">
                <Field error={err(`item_name_${i}`)}>
                  <input className="field field-sm" placeholder="Item" aria-label={`Item ${i + 1}`} value={l.item_name} onChange={setLine(i, 'item_name')} />
                </Field>
                <Field error={err(`quantity_${i}`)}>
                  <input className="field field-sm tabular-nums" placeholder="Qty" aria-label={`Quantity ${i + 1}`} inputMode="decimal" value={l.quantity} onChange={setLine(i, 'quantity')} />
                </Field>
                <Field error={err(`unit_price_${i}`)}>
                  <input className="field field-sm tabular-nums" placeholder="Unit price" aria-label={`Unit price ${i + 1}`} inputMode="decimal" value={l.unit_price} onChange={setLine(i, 'unit_price')} />
                </Field>
                <button
                  type="button"
                  className="h-10 px-2 text-muted hover:text-error disabled:opacity-30"
                  disabled={form.items.length === 1}
                  onClick={() => setForm((s) => ({ ...s, items: s.items.filter((_, j) => j !== i) }))}
                  aria-label={`Remove line ${i + 1}`}
                >
                  ✕
                </button>
              </div>
            ))}
          </div>
          <Button type="button" variant="ghost" size="sm" className="mt-2" onClick={() => setForm((s) => ({ ...s, items: [...s.items, emptyLine()] }))}>
            + Add line
          </Button>
        </div>

        <Field label="Cost center (budget)" htmlFor="po-cc" hint="Invoices against this PO are charged to this budget.">
          <CostCenterSelect id="po-cc" value={form.cost_center_id} onChange={(v) => setForm((s) => ({ ...s, cost_center_id: v }))} />
        </Field>

        <Field label="Notes" htmlFor="po-notes">
          <textarea id="po-notes" className="field min-h-20" value={form.notes} onChange={set('notes')} maxLength={2000} />
        </Field>

        <div className="bg-surface-soft p-4 text-body-sm flex justify-between">
          <span className="text-muted">Subtotal {formatMoney(subtotal, form.currency || 'INR')} + tax</span>
          <strong className="tabular-nums">{formatMoney(total, form.currency || 'INR')}</strong>
        </div>
      </form>
    </Modal>
  )
}

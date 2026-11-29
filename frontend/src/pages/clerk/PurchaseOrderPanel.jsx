import { useState } from 'react'
import CostCenterSelect from '../../components/CostCenterSelect'
import { invoicesApi, purchaseOrdersApi } from '../../api/endpoints'
import { Alert, Button, StatusBadge, TextLink } from '../../components/ui'
import { formatDate, formatMoney } from '../../lib/format'
import { useAsync } from '../../lib/useAsync'

// Shows / changes the purchase order an invoice is billed against.
// The PO number printed on the invoice (po_reference) is filled by the AI
// extraction, and the matching PO of the same vendor is linked automatically.
export default function PurchaseOrderPanel({ invoice, editable, onChanged }) {
  const options = useAsync(
    () => (editable ? purchaseOrdersApi.list({ vendor_id: invoice.vendor_id }) : Promise.resolve([])),
    [invoice.vendor_id, editable]
  )
  const [choice, setChoice] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)

  const selectable = (options.data || []).filter((p) => p.status !== 'cancelled' && p.po_id !== invoice.po_id)
  const unmatchedReference =
    invoice.po_reference && !invoice.po_id
      ? `The invoice quotes ${invoice.po_reference}, but no purchase order with that number exists for this vendor.`
      : invoice.po_reference && invoice.po_number && normalize(invoice.po_reference) !== normalize(invoice.po_number)
        ? `The invoice quotes ${invoice.po_reference}, but it is linked to ${invoice.po_number}.`
        : null

  const link = async (poId) => {
    setBusy(true)
    setError(null)
    try {
      await invoicesApi.linkPurchaseOrder(invoice.invoice_id, poId)
      setChoice('')
      await onChanged()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="border border-hairline bg-canvas p-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <p className="label-upper text-muted">Purchase order</p>
          {invoice.po_id ? (
            <p className="mt-2 text-title-md">
              <TextLink to={`/purchase-orders/${invoice.po_id}`}>{invoice.po_number}</TextLink>
            </p>
          ) : (
            <p className="mt-2 text-title-md text-muted">Not linked</p>
          )}
          <p className="mt-1 text-body-sm text-muted">
            Quoted on the invoice: {invoice.po_reference || 'none'}
          </p>
        </div>
        {editable && invoice.po_id && (
          <Button variant="secondary" size="sm" onClick={() => link(null)} loading={busy}>
            Unlink
          </Button>
        )}
      </div>

      {unmatchedReference && (
        <Alert tone="warning" className="mt-4">
          {unmatchedReference}
        </Alert>
      )}
      {error && (
        <Alert tone="error" className="mt-4" onClose={() => setError(null)}>
          {error}
        </Alert>
      )}

      {editable && (
        <div className="mt-5 flex flex-col sm:flex-row gap-3">
          <select
            className="field field-sm flex-1"
            value={choice}
            onChange={(e) => setChoice(e.target.value)}
            disabled={busy || options.loading}
            aria-label="Choose a purchase order"
          >
            <option value="">
              {options.loading ? 'Loading purchase orders…' : selectable.length ? `${invoice.po_id ? 'Change to' : 'Link'} a purchase order of this vendor…` : 'No other purchase orders for this vendor'}
            </option>
            {selectable.map((p) => (
              <option key={p.po_id} value={p.po_id}>
                {p.po_number} · {formatDate(p.order_date)} · {formatMoney(p.total_amount, p.currency)} · {p.status.replace('_', ' ')}
              </option>
            ))}
          </select>
          <Button size="sm" disabled={!choice || busy} loading={busy} onClick={() => link(Number(choice))}>
            Link
          </Button>
        </div>
      )}
      <div className="mt-5 pt-5 border-t border-hairline">
        <label htmlFor="inv-cc" className="label-upper text-muted">Cost center (budget)</label>
        <p className="mt-1 mb-2 text-body-sm text-muted">Taken from the purchase order when it has one. The budget check warns if this invoice would overspend it.</p>
        <CostCenterSelect id="inv-cc" value={invoice.cost_center_id} disabled={!editable || busy}
          onChange={async (ccId) => {
            setBusy(true)
            setError(null)
            try {
              await invoicesApi.setCostCenter(invoice.invoice_id, ccId)
              await onChanged?.()
            } catch (err) {
              setError(err.message)
            } finally {
              setBusy(false)
            }
          }} />
      </div>
      {!editable && invoice.po_id && (
        <p className="mt-3 text-caption text-muted">
          <StatusBadge status="received" label="Linked" /> The approver sees this purchase order as evidence.
        </p>
      )}
    </div>
  )
}

function normalize(value) {
  return (value || '').replace(/[^A-Za-z0-9]/g, '').toUpperCase()
}

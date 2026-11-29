import { useState } from 'react'
import { adminApi } from '../../api/endpoints'
import { useAuth } from '../../auth/AuthContext'
import { money } from '../../components/charts'
import { Alert, Button, Container, EmptyState, ErrorState, Field, FilterChips, Hero, Loading, Modal, Section, StatusBadge, Table, TextLink } from '../../components/ui'
import { formatDate } from '../../lib/format'
import { useAsync } from '../../lib/useAsync'

const today = () => new Date().toISOString().slice(0, 10)

export default function PaymentsPage() {
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin'
  const payables = useAsync(() => adminApi.payables(), [])
  const [status, setStatus] = useState(null)
  const payments = useAsync(() => adminApi.payments(status), [status])
  const [modal, setModal] = useState(null)
  const [flash, setFlash] = useState(null)
  const [error, setError] = useState(null)

  const refresh = (text) => { setModal(null); setFlash(text); payables.reload(); payments.reload() }
  const schedule = async (inv) => {
    setError(null)
    try { await adminApi.schedulePayment({ invoice_id: inv.invoice_id }); refresh(`Payment scheduled for ${inv.invoice_number}.`) }
    catch (ex) { setError(ex.message) }
  }
  const cancel = async (p) => {
    setError(null)
    try { await adminApi.cancelPayment(p.payment_id); refresh('Payment cancelled.') } catch (ex) { setError(ex.message) }
  }

  return (
    <>
      <Hero eyebrow={isAdmin ? 'Admin' : 'Insights'} title="Payments">
        Approved invoices are paid only to the vendor's registered bank account (AP-POL 5.2), and only when the vendor is
        verified. Unverified or suspended vendors are blocked here.
      </Hero>
      <Container>
        {flash && <Alert tone="success" className="mt-8" onClose={() => setFlash(null)}>{flash}</Alert>}
        {error && <Alert tone="error" className="mt-8" onClose={() => setError(null)}>{error}</Alert>}
        <Section title="Approved, not yet paid">
          {payables.loading && !payables.data ? <Loading /> : payables.error ? <ErrorState error={payables.error} onRetry={payables.reload} /> : (
            <Table rows={payables.data} rowKey={(p) => p.invoice_id} empty={<EmptyState title="Nothing to pay" />}
              columns={[
                { key: 'invoice_number', header: 'Invoice', render: (p) => <span className="font-bold">{p.invoice_number}</span> },
                { key: 'vendor_name', header: 'Vendor' },
                { key: 'due_date', header: 'Due', render: (p) => (
                  <span className={p.days_overdue > 0 ? 'text-error' : ''}>{formatDate(p.due_date)}{p.days_overdue > 0 ? ` (${p.days_overdue} days late)` : ''}</span>
                ) },
                { key: 'bank', header: 'Pays into', render: (p) => (p.vendor_has_bank ? `•••• ${p.bank_account_last4}` : '—') },
                { key: 'total_amount', header: 'Amount', align: 'right', render: (p) => money(p.total_amount, p.currency) },
                { key: 'a', header: '', align: 'right', render: (p) => (
                  p.payable ? (isAdmin && <Button size="sm" onClick={() => schedule(p)}>Schedule</Button>)
                    : <span className="caption text-error">{p.blocked_reason}</span>
                ) },
              ]} />
          )}
        </Section>

        <Section title="Payments" actions={<FilterChips value={status} onChange={setStatus}
          options={[{ value: null, label: 'All' }, { value: 'scheduled', label: 'Scheduled' }, { value: 'paid', label: 'Paid' }, { value: 'cancelled', label: 'Cancelled' }]} />}>
          {payments.loading && !payments.data ? <Loading /> : payments.error ? <ErrorState error={payments.error} onRetry={payments.reload} /> : (
            <Table rows={payments.data} rowKey={(p) => p.payment_id} empty={<EmptyState title="No payments" />}
              columns={[
                { key: 'invoice_number', header: 'Invoice', render: (p) => <span className="font-bold">{p.invoice_number}</span> },
                { key: 'vendor_name', header: 'Vendor' },
                { key: 'status', header: 'Status', render: (p) => <StatusBadge status={p.status === 'paid' ? 'approved' : p.status === 'cancelled' ? 'inactive' : 'pending_approval'} label={p.status} /> },
                { key: 'scheduled_date', header: 'Scheduled', render: (p) => formatDate(p.scheduled_date) },
                { key: 'paid_date', header: 'Paid', render: (p) => (p.paid_date ? `${formatDate(p.paid_date)} · ${p.reference}` : '—') },
                { key: 'amount', header: 'Amount', align: 'right', render: (p) => money(p.amount, p.currency) },
                { key: 'a', header: '', align: 'right', render: (p) => isAdmin && p.status === 'scheduled' && (
                  <div className="flex justify-end gap-4">
                    <TextLink onClick={() => setModal(p)}>Mark paid</TextLink>
                    <TextLink className="!text-error" onClick={() => cancel(p)}>Cancel</TextLink>
                  </div>
                ) },
              ]} />
          )}
        </Section>
      </Container>
      {modal && <PaidModal payment={modal} onClose={() => setModal(null)} onSaved={() => refresh('Payment recorded as paid.')} />}
    </>
  )
}

function PaidModal({ payment, onClose, onSaved }) {
  const [form, setForm] = useState({ paid_date: today(), reference: '' })
  const [error, setError] = useState(null)
  const [saving, setSaving] = useState(false)
  const submit = async (e) => {
    e.preventDefault(); setSaving(true); setError(null)
    try { await adminApi.markPaid(payment.payment_id, form); onSaved() } catch (ex) { setError(ex.message) } finally { setSaving(false) }
  }
  return (
    <Modal open title={`Mark ${payment.invoice_number} paid`} onClose={onClose}
      footer={<><Button variant="secondary" onClick={onClose} disabled={saving}>Cancel</Button><Button type="submit" form="paid-form" loading={saving}>Record payment</Button></>}>
      <form id="paid-form" onSubmit={submit} className="space-y-4" noValidate>
        {error && <Alert tone="error">{error}</Alert>}
        <p className="text-body-md">{money(payment.amount, payment.currency)} to •••• {payment.bank_account_last4}</p>
        <Field label="Paid on" htmlFor="p-date"><input id="p-date" type="date" max={today()} className="field" value={form.paid_date} onChange={(e) => setForm((s) => ({ ...s, paid_date: e.target.value }))} /></Field>
        <Field label="Bank reference (UTR)" htmlFor="p-ref"><input id="p-ref" className="field" maxLength={100} value={form.reference} onChange={(e) => setForm((s) => ({ ...s, reference: e.target.value }))} autoFocus /></Field>
      </form>
    </Modal>
  )
}

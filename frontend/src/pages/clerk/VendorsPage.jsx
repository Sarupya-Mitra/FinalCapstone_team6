import { useState } from 'react'
import { vendorsApi } from '../../api/endpoints'
import { useAuth } from '../../auth/AuthContext'
import { invalidateVendors } from '../../components/invoice'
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
  TextLink,
} from '../../components/ui'
import { formatDate } from '../../lib/format'
import { useAsync } from '../../lib/useAsync'

const EMPTY = {
  vendor_name: '',
  contact_reference: '',
  tax_id: '',
  active: true,
  registered_address: '',
  email_domain: '',
  phone: '',
  payment_terms_days: '30',
  bank_account_number: '',
}
const TEXT_FIELDS = ['vendor_name', 'contact_reference', 'tax_id', 'registered_address', 'email_domain', 'phone']

export default function VendorsPage() {
  const { user } = useAuth()
  const isClerk = user?.role === 'clerk'
  const isApprover = user?.role === 'approver'
  const vendors = useAsync(() => vendorsApi.list(), [])
  const [verifying, setVerifying] = useState(null) // vendor_id being updated
  const [actionError, setActionError] = useState(null)
  const [filter, setFilter] = useState('all')
  const [query, setQuery] = useState('')
  const [editing, setEditing] = useState(null) // null | 'new' | vendor
  const [flash, setFlash] = useState(null)

  const rows = (vendors.data || [])
    .filter((v) =>
      filter === 'all' ? true : filter === 'active' ? v.active : filter === 'inactive' ? !v.active : v.verification_status !== 'verified'
    )
    .filter((v) => {
      const q = query.trim().toLowerCase()
      return !q || [v.vendor_name, v.contact_reference, v.tax_id].some((s) => s?.toLowerCase().includes(q))
    })
    .sort((a, b) => a.vendor_name.localeCompare(b.vendor_name))

  const onSaved = (v, isNew) => {
    invalidateVendors()
    setEditing(null)
    setFlash(`${v.vendor_name} ${isNew ? 'added' : 'updated'}.`)
    vendors.setData((list) => (isNew ? [...(list || []), v] : list.map((x) => (x.vendor_id === v.vendor_id ? v : x))))
  }

  const setVerification = async (v, status) => {
    setVerifying(v.vendor_id)
    setActionError(null)
    try {
      const saved = await vendorsApi.setVerification(v.vendor_id, status)
      invalidateVendors()
      vendors.setData((list) => list.map((x) => (x.vendor_id === saved.vendor_id ? saved : x)))
      setFlash(`${saved.vendor_name} is now ${saved.verification_status}.`)
    } catch (err) {
      setFlash(null)
      setActionError(err.message)
    } finally {
      setVerifying(null)
    }
  }

  const total = vendors.data?.length ?? 0
  const activeCount = vendors.data?.filter((v) => v.active).length ?? 0
  const unverifiedCount = vendors.data?.filter((v) => v.verification_status !== 'verified').length ?? 0

  return (
    <>
      <Hero
        eyebrow={isApprover ? 'Approver · Vendor verification' : 'Clerk · Master data'}
        title="Vendors"
        actions={
          isClerk && (
            <Button variant="primary" onClick={() => setEditing('new')}>
              Add vendor
            </Button>
          )
        }
      >
        {isApprover
          ? 'Verify vendors before paying them. Invoices from unverified or suspended vendors are flagged. Changing bank details resets a vendor to unverified.'
          : 'Vendors that issue invoices. Only active vendors appear on the upload form. Approvers verify vendors.'}
      </Hero>

      <Container>
        <Section>
          {flash && (
            <Alert tone="success" className="mb-6" onClose={() => setFlash(null)}>
              {flash}
            </Alert>
          )}
          {actionError && (
            <Alert tone="error" className="mb-6" onClose={() => setActionError(null)}>
              {actionError}
            </Alert>
          )}
          <div className="flex flex-col md:flex-row md:items-center gap-4 mb-6">
            <div className="flex-1">
              <FilterChips
                value={filter}
                onChange={setFilter}
                options={[
                  { value: 'all', label: `All (${total})` },
                  { value: 'active', label: `Active (${activeCount})` },
                  { value: 'inactive', label: `Inactive (${total - activeCount})` },
                  { value: 'unverified', label: `Not verified (${unverifiedCount})` },
                ]}
              />
            </div>
            <input
              className="field field-sm md:w-72"
              placeholder="Search name, contact or tax ID"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              aria-label="Search vendors"
            />
          </div>

          {vendors.loading && !vendors.data ? (
            <Loading />
          ) : vendors.error ? (
            <ErrorState error={vendors.error} onRetry={vendors.reload} />
          ) : (
            <Table
              rows={rows}
              rowKey={(r) => r.vendor_id}
              empty={
                <EmptyState
                  title={total ? 'No vendors match' : 'No vendors yet'}
                  action={isClerk && !total && <Button onClick={() => setEditing('new')}>Add vendor</Button>}
                />
              }
              columns={[
                { key: 'vendor_id', header: 'ID', render: (r) => <span className="text-muted">#{r.vendor_id}</span> },
                { key: 'vendor_name', header: 'Vendor', render: (r) => <span className="font-bold">{r.vendor_name}</span> },
                { key: 'contact_reference', header: 'Contact' },
                { key: 'tax_id', header: 'Tax ID', render: (r) => <span className="tabular-nums">{r.tax_id}</span> },
                {
                  key: 'bank',
                  header: 'Bank account',
                  render: (r) =>
                    r.has_bank_details ? (
                      <span className="tabular-nums">•••• {r.bank_account_last4 || '????'}</span>
                    ) : (
                      <span className="text-muted">None</span>
                    ),
                },
                {
                  key: 'active',
                  header: 'Status',
                  render: (r) => <StatusBadge status={r.active ? 'active' : 'inactive'} />,
                },
                {
                  key: 'verification_status',
                  header: 'Verification',
                  render: (r) => <StatusBadge status={r.verification_status} />,
                },
                { key: 'updated_at', header: 'Updated', render: (r) => <span className="text-muted">{formatDate(r.updated_at)}</span> },
                {
                  key: 'actions',
                  header: '',
                  align: 'right',
                  render: (r) =>
                    isClerk ? (
                      <TextLink onClick={() => setEditing(r)}>Edit</TextLink>
                    ) : isApprover ? (
                      <div className="flex justify-end gap-4">
                        {r.verification_status !== 'verified' && (
                          <TextLink disabled={verifying === r.vendor_id} onClick={() => setVerification(r, 'verified')}>
                            Verify
                          </TextLink>
                        )}
                        {r.verification_status !== 'suspended' && (
                          <TextLink className="!text-error" disabled={verifying === r.vendor_id} onClick={() => setVerification(r, 'suspended')}>
                            Suspend
                          </TextLink>
                        )}
                        {r.verification_status === 'suspended' && (
                          <TextLink disabled={verifying === r.vendor_id} onClick={() => setVerification(r, 'unverified')}>
                            Reinstate
                          </TextLink>
                        )}
                      </div>
                    ) : null,
                },
              ]}
            />
          )}
        </Section>
      </Container>

      {isClerk && editing && (
        <VendorModal vendor={editing === 'new' ? null : editing} onClose={() => setEditing(null)} onSaved={onSaved} />
      )}
    </>
  )
}

function VendorModal({ vendor, onClose, onSaved }) {
  const isNew = !vendor
  const [form, setForm] = useState(() =>
    vendor
      ? {
          ...EMPTY,
          ...Object.fromEntries(Object.entries(vendor).map(([k, v]) => [k, v ?? ''])),
          payment_terms_days: String(vendor.payment_terms_days ?? 30),
          bank_account_number: '',
        }
      : EMPTY
  )
  const [errors, setErrors] = useState({})
  const [error, setError] = useState(null)
  const [saving, setSaving] = useState(false)

  const set = (f) => (e) => setForm((s) => ({ ...s, [f]: e.target.type === 'checkbox' ? e.target.checked : e.target.value }))

  const validate = () => {
    const e = {}
    if (!form.vendor_name.trim()) e.vendor_name = 'Required'
    else if (form.vendor_name.length > 100) e.vendor_name = 'At most 100 characters'
    if (!form.contact_reference.trim()) e.contact_reference = 'Required'
    else if (form.contact_reference.length > 150) e.contact_reference = 'At most 150 characters'
    if (!form.tax_id.trim()) e.tax_id = 'Required'
    else if (form.tax_id.length > 50) e.tax_id = 'At most 50 characters'
    if (form.email_domain.trim() && !/^@?[^\s@]+\.[^\s@]+$/.test(form.email_domain.trim())) e.email_domain = 'Like example.com'
    const terms = Number(form.payment_terms_days)
    if (!Number.isInteger(terms) || terms < 0 || terms > 365) e.payment_terms_days = '0–365 days'
    const bank = form.bank_account_number.replace(/[^A-Za-z0-9]/g, '')
    if (form.bank_account_number.trim() && (bank.length < 6 || bank.length > 34)) e.bank_account_number = '6–34 letters or digits'
    setErrors(e)
    return !Object.keys(e).length
  }

  const onSubmit = async (e) => {
    e.preventDefault()
    if (!validate()) return
    const data = Object.fromEntries(TEXT_FIELDS.map((f) => [f, form[f].trim()]))
    data.active = form.active
    data.payment_terms_days = Number(form.payment_terms_days)
    if (!data.email_domain) delete data.email_domain // optional, cannot be blank
    // Write-only: an empty box keeps the current bank details.
    if (form.bank_account_number.trim()) data.bank_account_number = form.bank_account_number.trim()
    // The update endpoint rejects nulls, so send only changed fields.
    const payload = isNew
      ? data
      : Object.fromEntries(Object.entries(data).filter(([k, v]) => k === 'bank_account_number' || v !== (vendor[k] ?? '')))
    if (!isNew && !Object.keys(payload).length) return onClose()

    setSaving(true)
    setError(null)
    try {
      const saved = isNew ? await vendorsApi.create(payload) : await vendorsApi.update(vendor.vendor_id, payload)
      onSaved(saved, isNew)
    } catch (err) {
      setError(err.status === 409 ? 'A vendor with this name already exists.' : err.message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open
      title={isNew ? 'Add vendor' : `Edit ${vendor.vendor_name}`}
      onClose={onClose}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button type="submit" form="vendor-form" loading={saving}>
            {isNew ? 'Add vendor' : 'Save changes'}
          </Button>
        </>
      }
    >
      <form id="vendor-form" onSubmit={onSubmit} className="space-y-5" noValidate>
        {error && <Alert tone="error">{error}</Alert>}
        <Field label="Vendor name" error={errors.vendor_name} htmlFor="vn">
          <input id="vn" className={`field ${errors.vendor_name ? 'field-error' : ''}`} value={form.vendor_name} onChange={set('vendor_name')} autoFocus />
        </Field>
        <Field label="Contact reference" error={errors.contact_reference} hint="Billing email or phone. Must be unique." htmlFor="vc">
          <input id="vc" className={`field ${errors.contact_reference ? 'field-error' : ''}`} value={form.contact_reference} onChange={set('contact_reference')} />
        </Field>
        <Field label="Tax ID" error={errors.tax_id} htmlFor="vt">
          <input id="vt" className={`field ${errors.tax_id ? 'field-error' : ''}`} value={form.tax_id} onChange={set('tax_id')} />
        </Field>
        <Field label="Registered address" htmlFor="va">
          <textarea id="va" className="field min-h-16" value={form.registered_address} onChange={set('registered_address')} maxLength={500} />
        </Field>
        <div className="grid sm:grid-cols-2 gap-4">
          <Field label="Email domain" error={errors.email_domain} hint="Invoices from other domains are flagged." htmlFor="vd">
            <input id="vd" className={`field ${errors.email_domain ? 'field-error' : ''}`} value={form.email_domain} onChange={set('email_domain')} placeholder="example.com" />
          </Field>
          <Field label="Phone" htmlFor="vp">
            <input id="vp" className="field" value={form.phone} onChange={set('phone')} maxLength={30} />
          </Field>
          <Field label="Payment terms (days)" error={errors.payment_terms_days} htmlFor="vterms">
            <input id="vterms" className={`field tabular-nums ${errors.payment_terms_days ? 'field-error' : ''}`} inputMode="numeric" value={form.payment_terms_days} onChange={set('payment_terms_days')} />
          </Field>
          <Field
            label="Bank account number"
            error={errors.bank_account_number}
            hint={vendor?.has_bank_details ? `Current: •••• ${vendor.bank_account_last4 || '????'}. Leave blank to keep it.` : 'Stored securely; only the last 4 digits are shown.'}
            htmlFor="vbank"
          >
            <input id="vbank" className={`field tabular-nums ${errors.bank_account_number ? 'field-error' : ''}`} value={form.bank_account_number} onChange={set('bank_account_number')} autoComplete="off" />
          </Field>
        </div>
        {!isNew && form.bank_account_number.trim() && (
          <Alert tone="warning">Changing bank details sets this vendor back to unverified until an approver verifies it again.</Alert>
        )}
        <label className="flex items-center gap-3 cursor-pointer select-none">
          <input type="checkbox" className="size-4 accent-primary" checked={form.active} onChange={set('active')} />
          <span className="text-title-sm">Active</span>
          <span className="text-body-sm text-muted">Inactive vendors are hidden from the upload form.</span>
        </label>
      </form>
    </Modal>
  )
}

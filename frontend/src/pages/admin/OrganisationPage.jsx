import { useState } from 'react'
import { adminApi } from '../../api/endpoints'
import { useAuth } from '../../auth/AuthContext'
import { Meter, money } from '../../components/charts'
import { Alert, Button, Container, EmptyState, ErrorState, Field, FilterChips, Hero, Loading, Modal, Section, StatusBadge, Table, TextLink } from '../../components/ui'
import { useAsync } from '../../lib/useAsync'

const THIS_FY = (() => { const d = new Date(); return d.getMonth() >= 3 ? d.getFullYear() : d.getFullYear() - 1 })()

export default function OrganisationPage() {
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin'
  const [year, setYear] = useState(THIS_FY)
  const budgets = useAsync(() => adminApi.budgets(year), [year])
  const departments = useAsync(() => adminApi.departments(), [])
  const costCenters = useAsync(() => adminApi.costCenters(), [])
  const [modal, setModal] = useState(null)
  const [flash, setFlash] = useState(null)

  const saved = (text, reload) => () => { setModal(null); setFlash(text); reload.forEach((r) => r.reload()) }

  return (
    <>
      <Hero eyebrow={isAdmin ? 'Admin' : 'Insights'} title="Budgets & cost centers"
        actions={isAdmin && <div className="flex gap-3">
          <Button variant="on-dark" onClick={() => setModal({ type: 'dept' })}>Add department</Button>
          <Button variant="on-dark" onClick={() => setModal({ type: 'cc' })}>Add cost center</Button>
        </div>}>
        Budget vs actual per cost center for the fiscal year (April to March). Spend counts invoices that are approved or awaiting approval.
      </Hero>
      <Container>
        {flash && <Alert tone="success" className="mt-8" onClose={() => setFlash(null)}>{flash}</Alert>}
        <Section title={`FY ${year}-${String(year + 1).slice(2)}`}
          actions={<FilterChips value={year} onChange={setYear} options={[THIS_FY - 1, THIS_FY, THIS_FY + 1].map((y) => ({ value: y, label: `FY ${y}` }))} />}>
          {budgets.loading && !budgets.data ? <Loading /> : budgets.error ? <ErrorState error={budgets.error} onRetry={budgets.reload} /> : (
            <div className="bg-canvas border border-hairline divide-y divide-hairline">
              {budgets.data.cost_centers.map((cc) => {
                const spent = Number(cc.approved) + Number(cc.pending)
                return (
                  <div key={`${cc.cost_center_id}-${cc.currency}`} className="grid gap-3 p-4 md:grid-cols-[220px_1fr_260px] md:items-center">
                    <div>
                      <p className="font-bold">{cc.code} <span className="font-normal text-muted">{cc.currency || ''}</span></p>
                      <p className="caption text-muted">{cc.name} · {cc.department}</p>
                    </div>
                    {cc.amount != null ? (
                      <div>
                        <Meter value={spent} max={Number(cc.amount)} label={`${cc.code} budget used`} />
                        <p className="mt-1 caption text-muted">
                          {cc.used_pct}% used{cc.used_pct > 100 ? ' (over budget)' : cc.used_pct >= 90 ? ' (nearly spent)' : ''}
                        </p>
                      </div>
                    ) : <p className="text-body-sm text-muted">No budget set</p>}
                    <div className="flex items-center justify-between gap-3 text-body-sm tabular-nums">
                      <span>{money(spent, cc.currency)} of {cc.amount != null ? money(cc.amount, cc.currency) : '—'}</span>
                      {isAdmin && <TextLink onClick={() => setModal({ type: 'budget', cc })}>Set</TextLink>}
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </Section>

        <div className="grid gap-x-10 lg:grid-cols-2">
          <Section title="Departments">
            {departments.data ? (
              <Table rows={departments.data} rowKey={(d) => d.department_id} empty={<EmptyState title="No departments" />}
                columns={[
                  { key: 'code', header: 'Code', render: (d) => <span className="font-bold">{d.code}</span> },
                  { key: 'name', header: 'Name' },
                  { key: 'head_name', header: 'Head' },
                  { key: 'cost_centers', header: 'Cost centers', align: 'right' },
                  ...(isAdmin ? [{ key: 'e', header: '', align: 'right', render: (d) => <TextLink onClick={() => setModal({ type: 'dept', item: d })}>Edit</TextLink> }] : []),
                ]} />
            ) : <Loading />}
          </Section>
          <Section title="Cost centers">
            {costCenters.data ? (
              <Table rows={costCenters.data} rowKey={(c) => c.cost_center_id} empty={<EmptyState title="No cost centers" />}
                columns={[
                  { key: 'code', header: 'Code', render: (c) => <span className="font-bold">{c.code}</span> },
                  { key: 'name', header: 'Name' },
                  { key: 'department_code', header: 'Department' },
                  { key: 'active', header: 'Status', render: (c) => <StatusBadge status={c.active ? 'active' : 'inactive'} /> },
                  ...(isAdmin ? [{ key: 'e', header: '', align: 'right', render: (c) => <TextLink onClick={() => setModal({ type: 'cc', item: c })}>Edit</TextLink> }] : []),
                ]} />
            ) : <Loading />}
          </Section>
        </div>
      </Container>

      {modal?.type === 'budget' && <BudgetModal cc={modal.cc} year={year} onClose={() => setModal(null)} onSaved={saved('Budget saved.', [budgets])} />}
      {modal?.type === 'dept' && <OrgModal kind="dept" item={modal.item} onClose={() => setModal(null)} onSaved={saved('Department saved.', [departments, budgets])} />}
      {modal?.type === 'cc' && <OrgModal kind="cc" item={modal.item} departments={departments.data || []} onClose={() => setModal(null)} onSaved={saved('Cost center saved.', [costCenters, budgets])} />}
    </>
  )
}

function BudgetModal({ cc, year, onClose, onSaved }) {
  const [amount, setAmount] = useState(cc.amount ?? '')
  const [currency, setCurrency] = useState(cc.currency || 'INR')
  const [error, setError] = useState(null)
  const [saving, setSaving] = useState(false)
  const submit = async (e) => {
    e.preventDefault(); setSaving(true); setError(null)
    try { await adminApi.setBudget({ cost_center_id: cc.cost_center_id, fiscal_year: year, currency, amount: String(amount) }); onSaved() }
    catch (ex) { setError(ex.message) } finally { setSaving(false) }
  }
  return (
    <Modal open title={`Budget: ${cc.code}, FY ${year}`} onClose={onClose}
      footer={<><Button variant="secondary" onClick={onClose} disabled={saving}>Cancel</Button><Button type="submit" form="budget-form" loading={saving}>Save</Button></>}>
      <form id="budget-form" onSubmit={submit} className="grid grid-cols-[1fr_100px] gap-4" noValidate>
        {error && <Alert tone="error" className="col-span-2">{error}</Alert>}
        <Field label="Annual budget" htmlFor="b-amt"><input id="b-amt" className="field tabular-nums" inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} autoFocus /></Field>
        <Field label="Currency" htmlFor="b-cur"><input id="b-cur" className="field uppercase" maxLength={3} value={currency} onChange={(e) => setCurrency(e.target.value.toUpperCase())} /></Field>
      </form>
    </Modal>
  )
}

function OrgModal({ kind, item, departments, onClose, onSaved }) {
  const [form, setForm] = useState(() => kind === 'dept'
    ? { code: item?.code || '', name: item?.name || '', head_name: item?.head_name || '', active: item?.active ?? true }
    : { code: item?.code || '', name: item?.name || '', department_id: item?.department_id || '', active: item?.active ?? true })
  const [error, setError] = useState(null)
  const [saving, setSaving] = useState(false)
  const set = (k) => (e) => setForm((s) => ({ ...s, [k]: e.target.type === 'checkbox' ? e.target.checked : e.target.value }))
  const submit = async (e) => {
    e.preventDefault(); setSaving(true); setError(null)
    try {
      if (kind === 'dept') await adminApi.saveDepartment({ ...form, head_name: form.head_name || null }, item?.department_id)
      else await adminApi.saveCostCenter({ ...form, department_id: Number(form.department_id) }, item?.cost_center_id)
      onSaved()
    } catch (ex) { setError(ex.message) } finally { setSaving(false) }
  }
  return (
    <Modal open title={`${item ? 'Edit' : 'Add'} ${kind === 'dept' ? 'department' : 'cost center'}`} onClose={onClose}
      footer={<><Button variant="secondary" onClick={onClose} disabled={saving}>Cancel</Button><Button type="submit" form="org-form" loading={saving}>Save</Button></>}>
      <form id="org-form" onSubmit={submit} className="space-y-4" noValidate>
        {error && <Alert tone="error">{error}</Alert>}
        <Field label="Code" htmlFor="o-code"><input id="o-code" className="field uppercase" value={form.code} onChange={set('code')} maxLength={20} autoFocus /></Field>
        <Field label="Name" htmlFor="o-name"><input id="o-name" className="field" value={form.name} onChange={set('name')} maxLength={100} /></Field>
        {kind === 'dept' ? (
          <Field label="Head of department" htmlFor="o-head"><input id="o-head" className="field" value={form.head_name} onChange={set('head_name')} maxLength={100} /></Field>
        ) : (
          <Field label="Department" htmlFor="o-dept">
            <select id="o-dept" className="field" value={form.department_id} onChange={set('department_id')}>
              <option value="">Select…</option>
              {departments.map((d) => <option key={d.department_id} value={d.department_id}>{d.code} · {d.name}</option>)}
            </select>
          </Field>
        )}
        <label className="flex items-center gap-3"><input type="checkbox" className="size-4 accent-primary" checked={form.active} onChange={set('active')} /> Active</label>
      </form>
    </Modal>
  )
}

import { useState } from 'react'
import { adminApi } from '../../api/endpoints'
import { useAuth } from '../../auth/AuthContext'
import { money } from '../../components/charts'
import { Alert, Button, Container, EmptyState, ErrorState, Field, FilterChips, Hero, Loading, Pagination, Section, StatusBadge, Table, Tabs } from '../../components/ui'
import { formatDateTime, humanize } from '../../lib/format'
import { useAsync } from '../../lib/useAsync'

const PAGE = 50

export default function OversightPage() {
  const { user } = useAuth()
  const [tab, setTab] = useState('audit')
  return (
    <>
      <Hero eyebrow={user?.role === 'admin' ? 'Admin' : 'Insights'} title="Oversight">
        Every change and every refused attempt, by whom and when, plus escalated invoices and how they were resolved.
      </Hero>
      <Container>
        <div className="pt-8">
          <Tabs value={tab} onChange={setTab} tabs={[{ value: 'audit', label: 'Audit log' }, { value: 'escalations', label: 'Escalations' }]} />
        </div>
        {tab === 'audit' ? <AuditLog /> : <Escalations />}
      </Container>
    </>
  )
}

function AuditLog() {
  const [filters, setFilters] = useState({ entity_type: '', actor_role: '', action: '', failed_only: false })
  const [applied, setApplied] = useState(filters)
  const [offset, setOffset] = useState(0)
  const log = useAsync(() => adminApi.auditLog({ ...applied, failed_only: applied.failed_only || undefined, limit: PAGE, offset }), [applied, offset])
  const set = (k) => (e) => setFilters((s) => ({ ...s, [k]: e.target.type === 'checkbox' ? e.target.checked : e.target.value }))

  return (
    <Section>
      <form className="grid gap-3 sm:grid-cols-2 lg:grid-cols-[1fr_1fr_1fr_auto_auto] items-end mb-6" onSubmit={(e) => { e.preventDefault(); setOffset(0); setApplied(filters) }}>
        <Field label="Record type" htmlFor="a-et">
          <select id="a-et" className="field field-sm" value={filters.entity_type} onChange={set('entity_type')}>
            <option value="">Any</option>
            {['invoice', 'vendor', 'purchase_order', 'grn', 'payment', 'user', 'policy', 'setting', 'budget', 'session'].map((t) => <option key={t} value={t}>{humanize(t)}</option>)}
          </select>
        </Field>
        <Field label="Role" htmlFor="a-role">
          <select id="a-role" className="field field-sm" value={filters.actor_role} onChange={set('actor_role')}>
            <option value="">Any</option>
            {['clerk', 'approver', 'auditor', 'admin', 'anonymous'].map((r) => <option key={r} value={r}>{humanize(r)}</option>)}
          </select>
        </Field>
        <Field label="Action contains" htmlFor="a-act"><input id="a-act" className="field field-sm" value={filters.action} onChange={set('action')} placeholder="e.g. decide, payment" /></Field>
        <label className="flex items-center gap-2 h-10 text-body-sm"><input type="checkbox" className="size-4 accent-primary" checked={filters.failed_only} onChange={set('failed_only')} /> Refused only</label>
        <Button type="submit" size="sm">Filter</Button>
      </form>
      {log.loading && !log.data ? <Loading /> : log.error ? <ErrorState error={log.error} onRetry={log.reload} /> : (
        <>
          <Table rows={log.data.entries} rowKey={(e) => e.audit_id} empty={<EmptyState title="No entries" />}
            columns={[
              { key: 'occurred_at', header: 'When', render: (e) => <span className="whitespace-nowrap">{formatDateTime(e.occurred_at)}</span> },
              { key: 'actor', header: 'Who', render: (e) => <span>{e.actor_name || (e.actor_role === 'anonymous' ? 'Not signed in' : `#${e.actor_id}`)} <span className="text-muted capitalize">· {e.actor_role}</span></span> },
              { key: 'action', header: 'Action', render: (e) => humanize(e.action) },
              { key: 'entity', header: 'Record', render: (e) => `${humanize(e.entity_type)}${e.entity_id ? ` ${e.entity_id}` : ''}` },
              { key: 'status', header: 'Result', render: (e) => {
                const code = Number(e.details?.status)
                return <StatusBadge status={code >= 400 ? 'fail' : 'pass'} label={code >= 400 ? `refused ${code}` : 'done'} />
              } },
              { key: 'details', header: 'Details', render: (e) => {
                const { method, path, status, ...rest } = e.details || {}
                const text = Object.entries(rest).map(([k, v]) => `${k}: ${typeof v === 'object' ? JSON.stringify(v) : v}`).join(', ')
                return <span className="caption text-muted break-words">{text || path}</span>
              } },
            ]} />
          <Pagination offset={offset} limit={PAGE} total={log.data.total} onChange={setOffset} />
        </>
      )}
    </Section>
  )
}

function Escalations() {
  const [status, setStatus] = useState('open')
  const esc = useAsync(() => adminApi.escalations(status ?? ''), [status])
  return (
    <Section actions={<FilterChips value={status} onChange={setStatus} options={[{ value: 'open', label: 'Open' }, { value: 'resolved', label: 'Resolved' }, { value: null, label: 'All' }]} />}>
      {esc.loading && !esc.data ? <Loading /> : esc.error ? <ErrorState error={esc.error} onRetry={esc.reload} /> : (
        esc.data.length === 0 ? <EmptyState title={status === 'open' ? 'No open escalations' : 'No escalations'} /> : (
          <div className="space-y-3">
            {esc.data.map((e) => (
              <div key={e.escalation_id} className={`bg-canvas border-l-4 border border-hairline p-5 ${e.status === 'open' ? 'border-l-error' : 'border-l-success'}`}>
                <div className="flex flex-wrap items-center gap-3">
                  <p className="text-title-sm">{e.invoice_number} · {e.vendor_name}</p>
                  <StatusBadge status={e.status === 'open' ? 'escalated' : 'resolved'} label={e.status} />
                  <span className="caption text-muted">raised by {e.raised_by === 'agent' ? 'the AI agent' : 'risk rules'} · {formatDateTime(e.created_at)}</span>
                  <span className="ml-auto text-body-sm tabular-nums">{money(e.total_amount, e.currency)} · risk {e.risk_score ?? '—'}</span>
                </div>
                <p className="mt-2 text-body-sm">{e.reason}</p>
                {e.status === 'resolved' ? (
                  <Alert tone={e.resolution === 'approved' ? 'success' : 'warning'} className="mt-3">
                    {humanize(e.resolution)} by {e.resolved_by_name} after {Math.round(e.hours_open)} h: {e.resolution_note}
                  </Alert>
                ) : <p className="mt-2 caption text-muted">Open for {Math.round(e.hours_open)} h. Waiting for an approver.</p>}
              </div>
            ))}
          </div>
        )
      )}
    </Section>
  )
}

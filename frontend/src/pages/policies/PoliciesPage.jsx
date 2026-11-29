import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { policiesApi } from '../../api/endpoints'
import { useAuth } from '../../auth/AuthContext'
import {
  Alert,
  Button,
  Container,
  EmptyState,
  ErrorState,
  Field,
  Hero,
  Loading,
  Modal,
  Section,
  StatusBadge,
  Table,
  Tabs,
  TextLink,
} from '../../components/ui'
import { formatDate, humanize } from '../../lib/format'
import { useAsync } from '../../lib/useAsync'

export default function PoliciesPage() {
  const { user } = useAuth()
  const navigate = useNavigate()
  const isAuditor = user?.role === 'auditor'
  const [tab, setTab] = useState('search')
  const [uploading, setUploading] = useState(false)
  const [notice, setNotice] = useState(null)
  const docs = useAsync(() => policiesApi.list(), [])
  const rules = useAsync(() => policiesApi.rules(), [])

  return (
    <>
      <Hero
        eyebrow="Compliance"
        title="Procurement policies"
        actions={isAuditor && <Button onClick={() => setUploading(true)}>Upload policy</Button>}
      >
        The organisation's policies. Invoices are checked against the policy rules on submission, and every finding
        cites the clause it comes from.
      </Hero>

      <Container>
        {notice && (
          <Alert tone="success" className="mt-8" onClose={() => setNotice(null)}>
            {notice}
          </Alert>
        )}
        <div className="pt-8">
          <Tabs
            value={tab}
            onChange={setTab}
            tabs={[
              { value: 'search', label: 'Ask the policies' },
              { value: 'documents', label: 'Documents', count: docs.data?.length },
              { value: 'rules', label: 'Enforced rules', count: rules.data?.length },
            ]}
          />
        </div>

        {tab === 'search' && <PolicySearch />}

        {tab === 'documents' && (
          <Section>
            {docs.loading && !docs.data ? (
              <Loading />
            ) : docs.error ? (
              <ErrorState error={docs.error} onRetry={docs.reload} />
            ) : (
              <Table
                rows={docs.data}
                rowKey={(r) => r.document_id}
                onRowClick={(r) => navigate(`/policies/${r.document_id}`)}
                empty={<EmptyState title="No policies yet" />}
                columns={[
                  { key: 'code', header: 'Code', render: (r) => <span className="font-bold">{r.code}</span> },
                  { key: 'title', header: 'Title' },
                  { key: 'version', header: 'Version' },
                  { key: 'effective_date', header: 'Effective', render: (r) => formatDate(r.effective_date) },
                  { key: 'chunk_count', header: 'Clauses', align: 'right' },
                  { key: 'status', header: 'Status', render: (r) => <StatusBadge status={r.status === 'active' ? 'active' : 'inactive'} label={r.status} /> },
                ]}
              />
            )}
          </Section>
        )}

        {tab === 'rules' && (
          <RulesTable rules={rules} canEdit={isAuditor} onSaved={(r) => setNotice(`Rule "${humanize(r.rule_key)}" updated.`)} />
        )}
      </Container>

      {uploading && (
        <UploadPolicyModal
          onClose={() => setUploading(false)}
          onSaved={(doc) => {
            setUploading(false)
            navigate(`/policies/${doc.document_id}`)
          }}
        />
      )}
    </>
  )
}

const EXAMPLES = [
  'Do we need a purchase order for a 12,000 rupee invoice?',
  'A supplier asks us to pay a new bank account',
  'How much can we spend on lunch per person?',
  'Some delivered chairs were damaged. Do we pay for them?',
]

function PolicySearch() {
  const [query, setQuery] = useState('')
  const [state, setState] = useState({ loading: false, hits: null, error: null })

  const run = async (q) => {
    const text = (q ?? query).trim()
    if (text.length < 2) return
    setQuery(text)
    setState({ loading: true, hits: null, error: null })
    try {
      setState({ loading: false, hits: await policiesApi.search(text, 5), error: null })
    } catch (error) {
      setState({ loading: false, hits: null, error })
    }
  }

  return (
    <Section description="Semantic search over every active policy clause. Ask in your own words.">
      <form
        className="flex flex-col sm:flex-row gap-3"
        onSubmit={(e) => {
          e.preventDefault()
          run()
        }}
      >
        <input
          className="field flex-1"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="e.g. Is a PO needed for a 15,000 rupee invoice?"
          aria-label="Policy question"
          maxLength={500}
        />
        <Button type="submit" loading={state.loading}>
          Search
        </Button>
      </form>
      <div className="mt-3 flex flex-wrap gap-2">
        {EXAMPLES.map((ex) => (
          <button key={ex} type="button" className="caption px-3 py-1.5 border border-hairline-strong hover:border-ink" onClick={() => run(ex)}>
            {ex}
          </button>
        ))}
      </div>

      <div className="mt-8">
        {state.error && <ErrorState error={state.error} onRetry={() => run()} />}
        {state.hits && !state.hits.length && <EmptyState title="No matching clauses" />}
        {state.hits?.length > 0 && (
          <ol className="space-y-4">
            {state.hits.map((h) => (
              <li key={h.chunk_id} className="border border-hairline bg-canvas p-5">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <p className="text-title-sm">
                    <TextLink to={`/policies/${h.document_id}`}>{h.citation}</TextLink>
                    <span className="ml-3 font-light text-muted">{h.title}</span>
                  </p>
                  <span className="caption text-muted tabular-nums" title="Relevance (semantic + keyword)">
                    relevance {Math.round(h.score * 100)}%
                  </span>
                </div>
                {h.heading && <p className="mt-1 caption text-muted">{h.heading}</p>}
                <p className="mt-2 text-body-md whitespace-pre-line">{h.content}</p>
              </li>
            ))}
          </ol>
        )}
      </div>
    </Section>
  )
}

function formatParams(params) {
  return Object.entries(params || {})
    .map(([k, v]) =>
      typeof v === 'object' && !Array.isArray(v)
        ? Object.entries(v).map(([c, a]) => `${c} ${Number(a).toLocaleString()}`).join(' · ')
        : Array.isArray(v)
          ? v.join(', ')
          : `${humanize(k)}: ${v}`
    )
    .join('; ')
}

function RulesTable({ rules, canEdit, onSaved }) {
  const [editing, setEditing] = useState(null)
  return (
    <Section description="The machine-checkable parts of the policies. They run on every submitted invoice and cannot be overridden by the AI.">
      {rules.loading && !rules.data ? (
        <Loading />
      ) : rules.error ? (
        <ErrorState error={rules.error} onRetry={rules.reload} />
      ) : (
        <Table
          rows={rules.data}
          rowKey={(r) => r.rule_key}
          empty={<EmptyState title="No rules configured" />}
          columns={[
            { key: 'description', header: 'Rule', render: (r) => <span className="font-bold">{r.description}</span> },
            { key: 'params', header: 'Threshold', render: (r) => <span className="tabular-nums">{formatParams(r.params) || '—'}</span> },
            { key: 'citation', header: 'Clause', render: (r) => (r.document_id ? <TextLink to={`/policies/${r.document_id}`}>{r.citation}</TextLink> : '—') },
            { key: 'severity', header: 'If breached', render: (r) => <StatusBadge status={r.severity} /> },
            { key: 'active', header: 'Status', render: (r) => <StatusBadge status={r.active ? 'active' : 'inactive'} /> },
            ...(canEdit ? [{ key: 'edit', header: '', align: 'right', render: (r) => <TextLink onClick={() => setEditing(r)}>Edit</TextLink> }] : []),
          ]}
        />
      )}
      {editing && (
        <RuleModal
          rule={editing}
          onClose={() => setEditing(null)}
          onSaved={(saved) => {
            rules.setData((list) => list.map((r) => (r.rule_key === saved.rule_key ? saved : r)))
            setEditing(null)
            onSaved(saved)
          }}
        />
      )}
    </Section>
  )
}

function RuleModal({ rule, onClose, onSaved }) {
  const [params, setParams] = useState(() => JSON.stringify(rule.params, null, 2))
  const [severity, setSeverity] = useState(rule.severity)
  const [active, setActive] = useState(rule.active)
  const [error, setError] = useState(null)
  const [saving, setSaving] = useState(false)

  const submit = async (e) => {
    e.preventDefault()
    let parsed
    try {
      parsed = JSON.parse(params)
    } catch {
      setError('Thresholds must be valid JSON.')
      return
    }
    setSaving(true)
    setError(null)
    try {
      onSaved(await policiesApi.updateRule(rule.rule_key, { params: parsed, severity, active }))
    } catch (ex) {
      setError(ex.message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open
      title={humanize(rule.rule_key)}
      onClose={onClose}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button type="submit" form="rule-form" loading={saving}>
            Save rule
          </Button>
        </>
      }
    >
      <form id="rule-form" onSubmit={submit} className="space-y-5" noValidate>
        {error && <Alert tone="error">{error}</Alert>}
        <p className="text-body-md">{rule.description}</p>
        <Field label="Thresholds (JSON)" htmlFor="rule-params" hint="Amounts are per currency, e.g. {&quot;amounts&quot;: {&quot;INR&quot;: 10000}}">
          <textarea id="rule-params" className="field font-mono text-[13px] min-h-32" value={params} onChange={(e) => setParams(e.target.value)} />
        </Field>
        <Field label="If breached" htmlFor="rule-sev">
          <select id="rule-sev" className="field" value={severity} onChange={(e) => setSeverity(e.target.value)}>
            <option value="fail">Fail (adds full risk points)</option>
            <option value="warning">Warning</option>
          </select>
        </Field>
        <label className="flex items-center gap-3 cursor-pointer select-none">
          <input type="checkbox" className="size-4 accent-primary" checked={active} onChange={(e) => setActive(e.target.checked)} />
          <span className="text-title-sm">Active</span>
          <span className="text-body-sm text-muted">Inactive rules are not checked.</span>
        </label>
      </form>
    </Modal>
  )
}

function UploadPolicyModal({ onClose, onSaved }) {
  const [form, setForm] = useState({ code: '', title: '', version: '1.0', category: 'procurement', effective_date: '' })
  const [file, setFile] = useState(null)
  const [error, setError] = useState(null)
  const [saving, setSaving] = useState(false)
  const set = (f) => (e) => setForm((s) => ({ ...s, [f]: e.target.value }))

  const submit = async (e) => {
    e.preventDefault()
    if (!file) return setError('Choose a .pdf, .md or .txt file.')
    if (!/^[A-Za-z0-9][A-Za-z0-9\-_]{1,19}$/.test(form.code.trim())) return setError('Code: 2–20 letters, digits, - or _.')
    if (form.title.trim().length < 2) return setError('Enter a title.')
    setSaving(true)
    setError(null)
    try {
      onSaved(await policiesApi.upload(file, { ...form, code: form.code.trim(), title: form.title.trim() }))
    } catch (ex) {
      setError(ex.message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open
      title="Upload policy"
      onClose={onClose}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button type="submit" form="policy-form" loading={saving}>
            {saving ? 'Indexing…' : 'Upload & index'}
          </Button>
        </>
      }
    >
      <form id="policy-form" onSubmit={submit} className="space-y-5" noValidate>
        {error && <Alert tone="error">{error}</Alert>}
        <p className="text-body-sm text-muted">
          Number the clauses (1.1, 1.2 …) so findings can cite them exactly. Uploading an existing code replaces that
          policy.
        </p>
        <Field label="File" htmlFor="policy-file">
          <input id="policy-file" type="file" accept=".pdf,.md,.txt" className="field" onChange={(e) => setFile(e.target.files?.[0] || null)} />
        </Field>
        <div className="grid sm:grid-cols-2 gap-4">
          <Field label="Code" htmlFor="policy-code">
            <input id="policy-code" className="field uppercase" value={form.code} onChange={set('code')} placeholder="TRV-POL" maxLength={20} />
          </Field>
          <Field label="Version" htmlFor="policy-version">
            <input id="policy-version" className="field" value={form.version} onChange={set('version')} maxLength={20} />
          </Field>
          <Field label="Title" htmlFor="policy-title" className="sm:col-span-2">
            <input id="policy-title" className="field" value={form.title} onChange={set('title')} maxLength={200} />
          </Field>
          <Field label="Category" htmlFor="policy-cat">
            <input id="policy-cat" className="field" value={form.category} onChange={set('category')} maxLength={50} />
          </Field>
          <Field label="Effective date" htmlFor="policy-date">
            <input id="policy-date" type="date" className="field" value={form.effective_date} onChange={set('effective_date')} />
          </Field>
        </div>
      </form>
    </Modal>
  )
}

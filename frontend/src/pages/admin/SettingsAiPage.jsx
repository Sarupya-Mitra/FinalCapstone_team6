import { useState } from 'react'
import { adminApi, analyticsApi } from '../../api/endpoints'
import { useAuth } from '../../auth/AuthContext'
import { ChartCard, DataTable, Meter, StatTile, compact } from '../../components/charts'
import { Alert, Button, Container, ErrorState, FilterChips, Hero, Loading, Section, Tabs } from '../../components/ui'
import { humanize } from '../../lib/format'
import { useAsync } from '../../lib/useAsync'

// Admin: AI observability + extraction accuracy + editable control thresholds.
// Auditors see the same page read-only.
export default function SettingsAiPage() {
  const { user } = useAuth()
  const [tab, setTab] = useState('ai')
  return (
    <>
      <Hero eyebrow={user?.role === 'admin' ? 'Admin' : 'Insights'} title="AI & controls">
        How the AI performs (speed, tokens, cost, failures, extraction accuracy from clerks' corrections) and the
        thresholds the deterministic controls use.
      </Hero>
      <Container>
        <div className="pt-8">
          <Tabs value={tab} onChange={setTab} tabs={[
            { value: 'ai', label: 'AI observability' },
            { value: 'accuracy', label: 'Extraction accuracy' },
            { value: 'settings', label: 'Control settings' },
          ]} />
        </div>
        {tab === 'ai' && <Observability />}
        {tab === 'accuracy' && <Accuracy />}
        {tab === 'settings' && <Settings canEdit={user?.role === 'admin'} />}
      </Container>
    </>
  )
}

function Observability() {
  const [days, setDays] = useState(30)
  const ai = useAsync(() => analyticsApi.ai(days), [days])
  if (ai.loading && !ai.data) return <Loading />
  if (ai.error) return <ErrorState error={ai.error} onRetry={ai.reload} />
  const { runs, steps, briefings } = ai.data
  const total = runs.reduce((s, r) => s + r.runs, 0)
  const failed = runs.reduce((s, r) => s + r.failed, 0)
  const tokens = runs.reduce((s, r) => s + (r.prompt_tokens || 0) + (r.completion_tokens || 0), 0)
  const cost = runs.reduce((s, r) => s + Number(r.cost_usd || 0), 0)
  const briefTotal = (briefings?.ai || 0) + (briefings?.rule || 0)
  return (
    <Section actions={<FilterChips value={days} onChange={setDays} options={[7, 30, 90].map((d) => ({ value: d, label: `${d} days` }))} />}>
      <div className="grid gap-4 grid-cols-2 lg:grid-cols-4 mb-6">
        <StatTile label="AI runs" value={total.toLocaleString()} note={`${failed} failed`} tone={failed ? 'critical' : undefined} />
        <StatTile label="Tokens" value={compact(tokens)} />
        <StatTile label="Cost" value={`$${cost.toFixed(2)}`} note={cost === 0 ? 'local model: no API cost' : null} />
        <StatTile label="Briefings written by AI" value={briefTotal ? `${Math.round((briefings.ai / briefTotal) * 100)}%` : '—'} note={`${briefings?.rule || 0} fell back to rules`} />
      </div>
      <div className="grid gap-6">
        <ChartCard title="Runs by task and model" subtitle="Latency is per run (p50 = typical, p95 = slowest 5%)">
          <DataTable rows={runs} columns={[
            { key: 'run_type', label: 'Task', format: humanize },
            { key: 'model_name', label: 'Model', format: (v, r) => `${r.provider} · ${v}` },
            { key: 'runs', label: 'Runs', numeric: true },
            { key: 'failed', label: 'Failed', numeric: true },
            { key: 'p50_ms', label: 'p50', numeric: true, format: (v) => (v == null ? '—' : `${(v / 1000).toFixed(1)} s`) },
            { key: 'p95_ms', label: 'p95', numeric: true, format: (v) => (v == null ? '—' : `${(v / 1000).toFixed(1)} s`) },
            { key: 'llm_calls', label: 'LLM calls', numeric: true },
            { key: 'tool_calls', label: 'Tool calls', numeric: true },
            { key: 'prompt_tokens', label: 'Tokens in/out', numeric: true, format: (v, r) => `${compact(v)} / ${compact(r.completion_tokens)}` },
          ]} />
        </ChartCard>
        <ChartCard title="Steps: model calls, controls and lookups">
          <DataTable rows={steps} columns={[
            { key: 'name', label: 'Step', format: humanize },
            { key: 'step_type', label: 'Type', format: (v) => (v === 'llm' ? 'Model call' : 'Tool') },
            { key: 'calls', label: 'Calls', numeric: true },
            { key: 'failed', label: 'Failed', numeric: true },
            { key: 'avg_ms', label: 'Avg time', numeric: true, format: (v) => (v == null ? '—' : v >= 1000 ? `${(v / 1000).toFixed(1)} s` : `${v} ms`) },
          ]} />
        </ChartCard>
      </div>
    </Section>
  )
}

function Accuracy() {
  const acc = useAsync(() => analyticsApi.extractionAccuracy(), [])
  if (acc.loading && !acc.data) return <Loading />
  if (acc.error) return <ErrorState error={acc.error} onRetry={acc.reload} />
  const { by_field, by_text_source, recent_corrections } = acc.data
  if (!by_field.length) {
    return <Section><Alert tone="info">No feedback yet. Accuracy is measured when clerks submit AI-extracted invoices: every field the clerk had to correct counts as a miss.</Alert></Section>
  }
  return (
    <Section>
      <div className="grid gap-6 lg:grid-cols-[1.4fr_1fr]">
        <ChartCard title="Fields the AI got right" subtitle="Share of submitted invoices where the clerk kept the AI's value"
          table={{ rows: by_field, columns: [
            { key: 'field_name', label: 'Field', format: humanize },
            { key: 'correct', label: 'Correct', numeric: true },
            { key: 'invoices', label: 'Invoices', numeric: true },
            { key: 'accuracy_pct', label: 'Accuracy', numeric: true, format: (v) => `${v}%` },
          ] }}>
          <div className="space-y-3">
            {by_field.map((f) => (
              <div key={f.field_name} className="grid grid-cols-[140px_1fr_56px] items-center gap-3 text-body-sm">
                <span>{humanize(f.field_name)}</span>
                {/* higher is better: plain accent fill (warnAt > 1 never switches to warning) */}
                <Meter value={Number(f.accuracy_pct)} max={100} warnAt={2} label={`${f.field_name} accuracy`} />
                <span className="text-right tabular-nums">{f.accuracy_pct}%</span>
              </div>
            ))}
          </div>
        </ChartCard>
        <ChartCard title="By how the text was read">
          <DataTable rows={by_text_source} columns={[
            { key: 'text_source', label: 'Read by', format: humanize },
            { key: 'invoices', label: 'Invoices', numeric: true },
            { key: 'accuracy_pct', label: 'Field accuracy', numeric: true, format: (v) => `${v}%` },
          ]} />
        </ChartCard>
      </div>
      {recent_corrections.length > 0 && (
        <div className="mt-6">
          <ChartCard title="Recent corrections by clerks">
            <DataTable rows={recent_corrections} columns={[
              { key: 'invoice_id', label: 'Invoice', format: (v) => `#${v}` },
              { key: 'field_name', label: 'Field', format: humanize },
              { key: 'ai_value', label: 'AI read', format: (v) => <span className="text-error break-all">{String(v ?? '—').slice(0, 80)}</span> },
              { key: 'final_value', label: 'Clerk entered', format: (v) => <span className="break-all">{String(v ?? '—').slice(0, 80)}</span> },
            ]} />
          </ChartCard>
        </div>
      )}
    </Section>
  )
}

function Settings({ canEdit }) {
  const settings = useAsync(() => adminApi.settings(), [])
  const [draft, setDraft] = useState({})
  const [msg, setMsg] = useState(null)
  const save = async (key) => {
    setMsg(null)
    try {
      const saved = await adminApi.updateSetting(key, Number(draft[key]))
      settings.setData((list) => list.map((s) => (s.key === key ? { ...s, value: saved.value, customised: true } : s)))
      setDraft((d) => { const n = { ...d }; delete n[key]; return n })
      setMsg({ tone: 'success', text: `${humanize(key)} set to ${saved.value}. The controls use it from the next submission.` })
    } catch (ex) {
      setMsg({ tone: 'error', text: ex.message })
    }
  }
  if (settings.loading && !settings.data) return <Loading />
  if (settings.error) return <ErrorState error={settings.error} onRetry={settings.reload} />
  return (
    <Section description="Thresholds of the deterministic controls. Every change is in the audit log.">
      {msg && <Alert tone={msg.tone} className="mb-4" onClose={() => setMsg(null)}>{msg.text}</Alert>}
      <div className="bg-canvas border border-hairline divide-y divide-hairline">
        {settings.data.map((s) => (
          <div key={s.key} className="grid gap-3 p-4 md:grid-cols-[1fr_260px] md:items-center">
            <div>
              <p className="font-bold">{humanize(s.key)}</p>
              <p className="text-body-sm text-muted">{s.description}</p>
              <p className="caption text-muted-soft">Allowed {s.min}–{s.max} · default {s.default}{s.customised ? ' · customised' : ''}</p>
            </div>
            <div className="flex items-center gap-2">
              <input className="field field-sm tabular-nums" inputMode="decimal" disabled={!canEdit} aria-label={humanize(s.key)}
                value={draft[s.key] ?? s.value} onChange={(e) => setDraft((d) => ({ ...d, [s.key]: e.target.value }))} />
              {canEdit && <Button size="sm" disabled={draft[s.key] === undefined} onClick={() => save(s.key)}>Save</Button>}
            </div>
          </div>
        ))}
      </div>
    </Section>
  )
}

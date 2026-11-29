// Agentic review building blocks: the orchestrator's briefing, the
// investigations it ran, escalations and the step-by-step agent trace.
import { useState } from 'react'
import { formatDateTime, humanize } from '../lib/format'
import { useAsync } from '../lib/useAsync'
import { EmptyState, ErrorState, Loading, StatusBadge } from './ui'

const TOOL_LABELS = {
  get_purchase_order_details: 'Looked up the purchase order',
  get_goods_received_notes: 'Looked up goods received',
  get_vendor_billing_history: "Looked up the vendor's billing history",
  get_related_invoice: 'Compared with a related invoice',
  search_finance_policy: 'Searched the policies',
  escalate_for_review: 'Requested escalated review',
}

export function AgentBriefing({ risk }) {
  if (!risk?.briefing) return null
  const ai = risk.briefing_source === 'ai'
  const investigations = risk.investigations || []
  return (
    <div className="border border-hairline bg-surface-card p-6">
      <div className="flex flex-wrap items-center gap-3">
        <p className="label-upper text-primary">Reviewer briefing</p>
        <StatusBadge status={ai ? 'ai' : 'manual'} label={ai ? 'AI agent' : 'Rule-based'} />
      </div>
      <ul className="mt-3 space-y-2">
        {risk.briefing.split('\n').filter(Boolean).map((line, i) => (
          <li key={i} className="flex gap-2 text-body-md">
            <span aria-hidden className="text-muted">•</span>
            <span className="min-w-0 break-words">{line.replace(/^[-*•]\s*/, '')}</span>
          </li>
        ))}
      </ul>
      {investigations.length > 0 && (
        <div className="mt-5">
          <p className="caption uppercase text-muted mb-2">What the agent checked</p>
          <ul className="space-y-1">
            {investigations.map((inv, i) => (
              <li key={i} className="text-body-sm">
                <details>
                  <summary className="cursor-pointer select-none hover:text-primary">
                    {TOOL_LABELS[inv.tool] || humanize(inv.tool)}
                    {inv.args && Object.keys(inv.args).length > 0 && (
                      <span className="text-muted"> · {Object.values(inv.args).join(', ')}</span>
                    )}
                  </summary>
                  <pre className="mt-1 p-2 bg-canvas text-[12px] whitespace-pre-wrap break-words">{inv.summary}</pre>
                </details>
              </li>
            ))}
          </ul>
        </div>
      )}
      <p className="mt-4 caption text-muted-soft">
        {ai
          ? 'Written by the review agent from the control results and its own lookups. Advisory: it cannot change any check or decide.'
          : 'Generated from the control results (the AI agent was unavailable or disabled).'}
      </p>
    </div>
  )
}

export function EscalationBanner({ escalation }) {
  if (!escalation) return null
  const open = escalation.status === 'open'
  return (
    <div className={`border-l-4 p-5 ${open ? 'border-error bg-[#fdf2f2]' : 'border-success bg-surface-card'}`}>
      <div className="flex flex-wrap items-center gap-3">
        <p className="text-title-sm">{open ? 'Escalated review' : 'Escalation resolved'}</p>
        <StatusBadge status={open ? 'escalated' : 'resolved'} label={`raised by ${escalation.raised_by === 'agent' ? 'AI agent' : 'risk rules'}`} />
      </div>
      <p className="mt-2 text-body-sm break-words">{escalation.reason}</p>
      {open ? (
        <p className="mt-2 caption text-muted">
          Check every failed control and its evidence. Your decision note must explain how (AP-POL 4.2).
        </p>
      ) : (
        <p className="mt-2 caption text-muted">
          {humanize(escalation.resolution)} by approver #{escalation.resolved_by_approver} on {formatDateTime(escalation.resolved_at)}:{' '}
          {escalation.resolution_note}
        </p>
      )}
    </div>
  )
}

const STEP_ICON = { llm: 'AI', tool: '⚙' }

// Step-by-step record of the review graph: controls, LLM calls and lookups.
export function AgentTrace({ load }) {
  const trace = useAsync(load, [])
  const [showAll, setShowAll] = useState(false)
  if (trace.loading && !trace.data) return <Loading />
  if (trace.error)
    return trace.error.status === 404 ? (
      <EmptyState title="No agent run recorded">This invoice was submitted before the review agent existed.</EmptyState>
    ) : (
      <ErrorState error={trace.error} onRetry={trace.reload} />
    )
  const t = trace.data
  const steps = showAll ? t.steps : t.steps.filter((s) => !s.name.startsWith('embed_'))
  return (
    <div>
      <div className="flex flex-wrap gap-x-6 gap-y-1 text-body-sm text-muted mb-4">
        <span>
          <StatusBadge status={t.status === 'success' ? 'success' : 'failed'} label={t.status} />
        </span>
        <span>{(t.duration_ms / 1000).toFixed(1)} s</span>
        <span>{t.llm_calls} LLM calls</span>
        <span>{t.tool_calls} tool calls</span>
        <span>
          {t.prompt_tokens + t.completion_tokens} tokens ({t.prompt_tokens} in / {t.completion_tokens} out)
        </span>
        <span>{[t.provider, t.model_name].filter(Boolean).join(' · ')}</span>
      </div>
      <ol className="border border-hairline divide-y divide-hairline bg-canvas">
        {steps.map((s, i) => (
          <li key={s.step_id} className="flex items-start gap-4 px-4 py-3">
            <span className="w-6 shrink-0 text-right caption text-muted tabular-nums">{i + 1}</span>
            <span className={`w-8 shrink-0 text-center text-[11px] font-bold ${s.step_type === 'llm' ? 'text-primary' : 'text-ink'}`}>
              {STEP_ICON[s.step_type]}
            </span>
            <div className="flex-1 min-w-0">
              <p className="text-body-sm">
                <span className="font-bold">{s.step_type === 'llm' ? 'Model call' : TOOL_LABELS[s.name] || humanize(s.name)}</span>
                {s.metadata?.result && <span className="ml-2"><StatusBadge status={s.metadata.result} /></span>}
                {s.metadata?.tool_calls?.length > 0 && (
                  <span className="ml-2 text-muted">→ chose {s.metadata.tool_calls.map((n) => TOOL_LABELS[n] || n).join(', ').toLowerCase()}</span>
                )}
              </p>
              {s.error_message && <p className="caption text-error break-words">{s.error_message}</p>}
            </div>
            <span className="shrink-0 caption text-muted tabular-nums">
              {s.latency_ms != null && `${s.latency_ms} ms`}
              {s.prompt_tokens != null && ` · ${s.prompt_tokens + (s.completion_tokens || 0)} tok`}
            </span>
          </li>
        ))}
      </ol>
      {t.steps.some((s) => s.name.startsWith('embed_')) && (
        <button type="button" className="mt-2 caption text-muted hover:text-ink" onClick={() => setShowAll((v) => !v)}>
          {showAll ? 'Hide' : 'Show'} embedding steps
        </button>
      )}
    </div>
  )
}

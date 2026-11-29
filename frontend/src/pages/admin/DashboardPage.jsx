import { useState } from 'react'
import { analyticsApi } from '../../api/endpoints'
import {
  ChartCard,
  HBars,
  HeroFigure,
  Legend,
  SERIES,
  STATUS,
  SegmentedBar,
  StackedColumns,
  StatTile,
  compact,
  money,
} from '../../components/charts'
import { Container, ErrorState, FilterChips, Hero, Loading, Section } from '../../components/ui'
import { CHECK_LABELS } from '../../lib/format'
import { useAsync } from '../../lib/useAsync'

const SPEND_SERIES = [
  { key: 'approved', label: 'Approved', color: SERIES.approved },
  { key: 'pending', label: 'Awaiting approval', color: SERIES.pending },
]
const RISK_PARTS = {
  high: { label: 'High risk', color: STATUS.critical, icon: '▲' },
  medium: { label: 'Medium risk', color: STATUS.warning, icon: '●', dark: true },
  low: { label: 'Low risk', color: STATUS.good, icon: '✓' },
  'not scored': { label: 'Not scored', color: STATUS.neutral, icon: '–', dark: true },
}

export default function DashboardPage() {
  const [currency, setCurrency] = useState('INR')
  const overview = useAsync(() => analyticsApi.overview(), [])
  const months = useAsync(() => analyticsApi.spendByMonth(currency, 12), [currency])
  const vendors = useAsync(() => analyticsApi.spendByVendor(currency), [currency])
  const exceptions = useAsync(() => analyticsApi.exceptions(), [])
  const risk = useAsync(() => analyticsApi.risk(), [])
  const aging = useAsync(() => analyticsApi.aging(), [])

  if (overview.loading && !overview.data) return <Loading />
  if (overview.error) return <Container className="py-10"><ErrorState error={overview.error} onRetry={overview.reload} /></Container>
  const o = overview.data
  const spend = (o.spend_by_currency || []).find((s) => s.currency === currency) || { approved: 0, pending: 0 }
  const currencies = (o.spend_by_currency || []).map((s) => s.currency)

  return (
    <>
      <Hero eyebrow="Insights" title="Accounts payable overview">
        Spend, approvals, exceptions and risk across every invoice. Figures update as invoices move through the workflow.
      </Hero>
      <Container>
        <Section>
          <div className="flex flex-wrap items-center justify-between gap-4 mb-6">
            <FilterChips value={currency} onChange={setCurrency}
              options={(currencies.length ? currencies : ['INR']).map((c) => ({ value: c, label: c }))} />
            <p className="caption text-muted">Spend excludes duplicates and rejected invoices.</p>
          </div>

          <div className="grid gap-4 lg:grid-cols-[1.2fr_2fr]">
            <HeroFigure
              label={`Approved spend (${currency})`}
              value={compact(spend.approved, currency)}
              note={`${compact(spend.pending, currency)} awaiting approval`}
            />
            <div className="grid gap-4 grid-cols-2 lg:grid-cols-3">
              <StatTile label="Awaiting approval" value={o.pending_approval} note={`${o.escalated_pending} escalated`} />
              <StatTile label="Open escalations" value={o.open_escalations} tone={o.open_escalations ? 'critical' : undefined} />
              <StatTile label="Approval rate" value={o.approval_rate_pct == null ? '—' : `${o.approval_rate_pct}%`}
                note={`${o.approved} approved · ${o.rejected} rejected`} />
              <StatTile label="In progress (clerks)" value={o.in_progress} />
              <StatTile label="Approved, not yet paid" value={o.payables.invoices} note={o.payables.invoices ? compact(o.payables.amount) : null} />
              <StatTile label="Median upload to decision"
                value={o.cycle_time?.median_upload_to_decision_h == null ? '—' : `${o.cycle_time.median_upload_to_decision_h} h`}
                note={`${o.cycle_time?.decided_invoices || 0} decided invoices`} />
            </div>
          </div>
        </Section>

        <div className="grid gap-6 lg:grid-cols-2 pb-6">
          <ChartCard
            title={`Spend by invoice month (${currency})`}
            subtitle="Last 12 months"
            legend={<Legend items={SPEND_SERIES} />}
            table={months.data && {
              columns: [
                { key: 'month', label: 'Month' },
                { key: 'invoices', label: 'Invoices', numeric: true },
                { key: 'approved', label: 'Approved', numeric: true, format: (v) => money(v) },
                { key: 'pending', label: 'Awaiting approval', numeric: true, format: (v) => money(v) },
              ],
              rows: months.data,
            }}
          >
            {months.data ? <StackedColumns data={months.data.map((m) => ({ ...m, label: m.month.slice(2) }))} series={SPEND_SERIES} /> : <Loading />}
          </ChartCard>

          <ChartCard
            title={`Top vendors by spend (${currency})`}
            legend={<Legend items={SPEND_SERIES} />}
            table={vendors.data && {
              columns: [
                { key: 'vendor_name', label: 'Vendor' },
                { key: 'invoices', label: 'Invoices', numeric: true },
                { key: 'approved', label: 'Approved', numeric: true, format: (v) => money(v) },
                { key: 'pending', label: 'Awaiting approval', numeric: true, format: (v) => money(v) },
              ],
              rows: vendors.data,
            }}
          >
            {vendors.data ? (
              vendors.data.length ? <HBars rows={vendors.data.map((v) => ({ ...v, label: v.vendor_name }))} series={SPEND_SERIES} />
                : <p className="text-body-sm text-muted">No {currency} spend yet.</p>
            ) : <Loading />}
          </ChartCard>

          <ChartCard
            title="Where controls fail"
            subtitle="Deterministic checks on submitted invoices"
            legend={<Legend items={[
              { label: 'Failed', color: STATUS.critical, icon: '✕' },
              { label: 'Warning', color: STATUS.warning, icon: '!' },
            ]} />}
            table={exceptions.data && {
              columns: [
                { key: 'check_type', label: 'Control', format: (v) => CHECK_LABELS[v] || v },
                { key: 'fail', label: 'Failed', numeric: true },
                { key: 'warning', label: 'Warning', numeric: true },
                { key: 'pass', label: 'Passed', numeric: true },
              ],
              rows: exceptions.data,
            }}
          >
            {exceptions.data ? (
              <HBars
                labelWidth={190}
                format={(v) => String(v)}
                series={[
                  { key: 'fail', label: 'Failed', color: STATUS.critical },
                  { key: 'warning', label: 'Warning', color: STATUS.warning },
                ]}
                rows={exceptions.data
                  .filter((e) => e.fail + e.warning > 0)
                  .sort((a, b) => b.fail + b.warning - (a.fail + a.warning))
                  .map((e) => ({ ...e, label: CHECK_LABELS[e.check_type] || e.check_type }))}
              />
            ) : <Loading />}
          </ChartCard>

          <ChartCard
            title="Risk of submitted invoices"
            legend={risk.data && <Legend items={risk.data.map((r) => ({ label: `${RISK_PARTS[r.level]?.label} (${r.invoices})`, color: RISK_PARTS[r.level]?.color, icon: RISK_PARTS[r.level]?.icon }))} />}
            table={risk.data && {
              columns: [
                { key: 'level', label: 'Risk', format: (v) => RISK_PARTS[v]?.label || v },
                { key: 'invoices', label: 'Invoices', numeric: true },
                { key: 'avg_score', label: 'Average score', numeric: true, format: (v) => (v == null ? '—' : v) },
                { key: 'approved', label: 'Approved', numeric: true },
                { key: 'rejected', label: 'Rejected', numeric: true },
              ],
              rows: risk.data,
            }}
          >
            {risk.data ? (
              <>
                <SegmentedBar parts={risk.data.map((r) => ({ label: RISK_PARTS[r.level]?.label || r.level, value: r.invoices, color: RISK_PARTS[r.level]?.color, dark: RISK_PARTS[r.level]?.dark }))} />
                <p className="mt-3 caption text-muted">High risk goes to escalated review; medium to detailed review.</p>
              </>
            ) : <Loading />}
          </ChartCard>
        </div>

        <Section title="Payables aging" description="Approved invoices not yet paid, by days past their due date.">
          {aging.data ? (
            aging.data.length ? (
              <div className="bg-canvas border border-hairline">
                <table className="w-full text-body-sm">
                  <thead><tr className="border-b border-hairline text-muted">
                    <th className="text-left font-normal p-3">Currency</th><th className="text-left font-normal p-3">Past due</th>
                    <th className="text-right font-normal p-3">Invoices</th><th className="text-right font-normal p-3">Amount</th>
                  </tr></thead>
                  <tbody>
                    {aging.data.map((a) => (
                      <tr key={a.currency + a.bucket} className="border-b border-hairline last:border-0">
                        <td className="p-3">{a.currency}</td><td className="p-3">{a.bucket}</td>
                        <td className="p-3 text-right tabular-nums">{a.invoices}</td>
                        <td className="p-3 text-right tabular-nums">{money(a.amount, a.currency)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="text-body-sm text-muted">Nothing is waiting to be paid.</p>
          ) : <Loading />}
        </Section>
      </Container>
    </>
  )
}

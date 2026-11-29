import { useState } from 'react'
import { useParams } from 'react-router-dom'
import { policiesApi } from '../../api/endpoints'
import { useAuth } from '../../auth/AuthContext'
import { Alert, Button, ButtonLink, Container, ErrorState, Hero, KeyValue, Loading, Section, StatusBadge, TextLink } from '../../components/ui'
import { formatDate, formatDateTime } from '../../lib/format'
import { useAsync } from '../../lib/useAsync'

export default function PolicyDetailPage() {
  const { id } = useParams()
  const { user } = useAuth()
  const doc = useAsync(() => policiesApi.get(id), [id])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)

  if (doc.loading && !doc.data) return <Loading />
  if (doc.error && !doc.data)
    return (
      <Container className="py-10">
        <ErrorState error={doc.error} onRetry={doc.reload} />
        <TextLink to="/policies">Back to policies</TextLink>
      </Container>
    )

  const d = doc.data
  const toggle = async () => {
    setBusy(true)
    setError(null)
    try {
      doc.setData(await (d.status === 'active' ? policiesApi.retire(d.document_id) : policiesApi.activate(d.document_id)))
    } catch (ex) {
      setError(ex.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <Hero
        eyebrow={
          <span className="inline-flex items-center gap-3">
            {d.code} <StatusBadge status={d.status === 'active' ? 'active' : 'inactive'} label={d.status} />
          </span>
        }
        title={d.title}
        actions={
          <div className="flex flex-wrap gap-3">
            {user?.role === 'auditor' && (
              <Button variant="on-dark" onClick={toggle} loading={busy}>
                {d.status === 'active' ? 'Retire policy' : 'Re-activate'}
              </Button>
            )}
            <ButtonLink to="/policies" variant="on-dark">
              ‹ All policies
            </ButtonLink>
          </div>
        }
      >
        Version {d.version}
        {d.effective_date && `, effective ${formatDate(d.effective_date)}`}
      </Hero>

      <Container>
        {error && (
          <Alert tone="error" className="mt-8" onClose={() => setError(null)}>
            {error}
          </Alert>
        )}
        {d.status === 'retired' && (
          <Alert tone="warning" className="mt-8">
            This policy is retired: it is no longer searched or cited.
          </Alert>
        )}
        <Section>
          <div className="bg-surface-soft p-6">
            <KeyValue
              cols={4}
              items={[
                ['Code', d.code],
                ['Category', d.category],
                ['Source file', d.source_filename],
                ['Last updated', formatDateTime(d.updated_at)],
              ]}
            />
          </div>
        </Section>
        <Section title="Clauses" description={`${d.clauses.length} indexed for search · ${d.clauses[0]?.embedding_model || ''}`}>
          <ol className="border border-hairline divide-y divide-hairline bg-canvas">
            {d.clauses.map((c) => (
              <li key={c.chunk_id} className="grid sm:grid-cols-[110px_1fr] gap-2 sm:gap-6 px-5 py-4">
                <p className="font-bold tabular-nums">{c.clause_ref ? `${d.code} ${c.clause_ref}` : '—'}</p>
                <div className="min-w-0">
                  {c.heading && <p className="caption text-muted mb-1">{c.heading}</p>}
                  <p className="text-body-md whitespace-pre-line break-words">{c.content}</p>
                </div>
              </li>
            ))}
          </ol>
        </Section>
      </Container>
    </>
  )
}

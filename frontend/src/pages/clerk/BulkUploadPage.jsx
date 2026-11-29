import { useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { bulkApi } from '../../api/endpoints'
import { Alert, Button, Container, EmptyState, Field, Hero, Section, StatusBadge, Table } from '../../components/ui'
import { formatBytes, formatDateTime } from '../../lib/format'
import { useAsync } from '../../lib/useAsync'
import { ACCEPT_ATTR, FORMATS_LABEL, fileProblem, uploadInChunks } from '../../lib/invoiceFiles'

const MAX_FILES = 200 // BULK_MAX_FILES_PER_BATCH in backend/app/core/config.py
const fileKey = (f) => `${f.webkitRelativePath || f.name}:${f.size}:${f.lastModified}`

export default function BulkUploadPage() {
  const navigate = useNavigate()
  const filesRef = useRef(null)
  const folderRef = useRef(null)
  const [name, setName] = useState('')
  const [files, setFiles] = useState([])
  const [dragging, setDragging] = useState(false)
  const [progress, setProgress] = useState(null)
  const [error, setError] = useState(null)
  const batches = useAsync(() => bulkApi.list(), [])

  const checked = useMemo(() => files.map((f) => ({ file: f, problem: fileProblem(f) })), [files])
  const good = checked.filter((c) => !c.problem).map((c) => c.file)
  const totalBytes = good.reduce((n, f) => n + f.size, 0)
  const busy = progress !== null

  function addFiles(list) {
    setError(null)
    const incoming = Array.from(list || [])
    setFiles((current) => {
      const seen = new Set(current.map(fileKey))
      const merged = [...current]
      for (const f of incoming) if (!seen.has(fileKey(f))) merged.push(f)
      return merged.slice(0, MAX_FILES)
    })
    if (files.length + incoming.length > MAX_FILES) setError(`A batch holds at most ${MAX_FILES} files; the rest were left out.`)
  }

  async function start() {
    if (!good.length) return
    setError(null)
    setProgress({ sent: 0, total: good.length, accepted: 0, rejected: [] })
    try {
      const batch = await bulkApi.create(name.trim())
      const result = await uploadInChunks(batch.batch_id, good, {
        chunkSize: 5,
        parallel: 2,
        onProgress: setProgress,
      })
      const skipped = checked.filter((c) => c.problem).map((c) => ({ filename: c.file.name, error: c.problem }))
      navigate(`/clerk/bulk/${batch.batch_id}`, {
        state: { justUploaded: true, accepted: result.accepted, rejected: [...skipped, ...result.rejected] },
      })
    } catch (err) {
      setError(err.message)
      setProgress(null)
    }
  }

  const pct = progress ? Math.round((progress.sent / Math.max(progress.total, 1)) * 100) : 0

  return (
    <>
      <Hero eyebrow="Clerk · Bulk upload" title="Upload many invoices at once">
        Drop a stack of invoices in any common format. Each file is read and extracted in the background, and the
        system works out which vendor sent it. You confirm the results, and add vendors that aren't registered yet
        from prefilled suggestions.
      </Hero>

      <Container>
        <Section>
          <div className="grid lg:grid-cols-[1fr_360px] gap-10">
            <div className="space-y-6">
              {error && <Alert tone="error">{error}</Alert>}

              <Field label="Batch name (optional)" htmlFor="batch-name">
                <input
                  id="batch-name"
                  className="field"
                  placeholder="e.g. November courier pack"
                  value={name}
                  maxLength={200}
                  onChange={(e) => setName(e.target.value)}
                  disabled={busy}
                />
              </Field>

              <div
                onDragOver={(e) => { e.preventDefault(); setDragging(true) }}
                onDragLeave={() => setDragging(false)}
                onDrop={(e) => { e.preventDefault(); setDragging(false); if (!busy) addFiles(e.dataTransfer.files) }}
                className={`border border-dashed px-6 py-12 text-center transition-colors ${
                  dragging ? 'border-primary bg-[#eff5fd]' : 'border-hairline-strong bg-surface-card'
                }`}
              >
                <input ref={filesRef} type="file" multiple accept={ACCEPT_ATTR} className="hidden"
                  onChange={(e) => { addFiles(e.target.files); e.target.value = '' }} />
                <input ref={folderRef} type="file" multiple webkitdirectory="" directory="" className="hidden"
                  onChange={(e) => { addFiles(e.target.files); e.target.value = '' }} />
                <svg viewBox="0 0 24 24" className="size-10 mx-auto text-muted" fill="none" stroke="currentColor" strokeWidth="1.4">
                  <path d="M12 16V4M7 9l5-5 5 5M4 16v4h16v-4" />
                </svg>
                <p className="mt-4 text-title-sm">Drop invoice files here</p>
                <p className="mt-1 text-body-sm text-muted">{FORMATS_LABEL}. Up to 10 MB each, {MAX_FILES} per batch.</p>
                <div className="mt-6 flex flex-wrap justify-center gap-3">
                  <Button type="button" variant="secondary" size="sm" onClick={() => filesRef.current?.click()} disabled={busy}>
                    Choose files
                  </Button>
                  <Button type="button" variant="secondary" size="sm" onClick={() => folderRef.current?.click()} disabled={busy}>
                    Choose a folder
                  </Button>
                </div>
              </div>

              {checked.length > 0 && (
                <div className="border border-hairline">
                  <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 bg-surface-soft border-b border-hairline">
                    <p className="text-body-sm">
                      <strong>{good.length}</strong> file{good.length === 1 ? '' : 's'} ready ({formatBytes(totalBytes)})
                      {checked.length > good.length && (
                        <span className="text-error"> · {checked.length - good.length} will be skipped</span>
                      )}
                    </p>
                    <Button type="button" variant="ghost" size="sm" onClick={() => setFiles([])} disabled={busy}>
                      Clear
                    </Button>
                  </div>
                  <ul className="max-h-72 overflow-y-auto divide-y divide-hairline">
                    {checked.map(({ file, problem }) => (
                      <li key={fileKey(file)} className="flex items-center justify-between gap-4 px-4 py-2 text-body-sm">
                        <span className="min-w-0 truncate" title={file.webkitRelativePath || file.name}>
                          {file.webkitRelativePath || file.name}
                        </span>
                        <span className="shrink-0 flex items-center gap-3">
                          {problem ? <span className="text-error text-caption">{problem}</span>
                            : <span className="text-muted">{formatBytes(file.size)}</span>}
                          {!busy && (
                            <button type="button" className="text-muted hover:text-ink" aria-label={`Remove ${file.name}`}
                              onClick={() => setFiles((fs) => fs.filter((f) => f !== file))}>✕</button>
                          )}
                        </span>
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {progress && (
                <div aria-live="polite">
                  <div className="flex justify-between text-body-sm mb-2">
                    <span>Uploading {progress.sent} of {progress.total}…</span>
                    <span className="tabular-nums">{pct}%</span>
                  </div>
                  <div className="h-2 bg-surface-strong">
                    <div className="h-2 bg-primary transition-[width]" style={{ width: `${pct}%` }} />
                  </div>
                </div>
              )}

              <div className="flex flex-wrap gap-3">
                <Button type="button" onClick={start} loading={busy} disabled={!good.length}>
                  {busy ? 'Uploading…' : `Upload ${good.length || ''} file${good.length === 1 ? '' : 's'}`}
                </Button>
                <Button type="button" variant="secondary" onClick={() => navigate('/clerk/upload')} disabled={busy}>
                  Single upload instead
                </Button>
              </div>
            </div>

            <aside className="bg-surface-soft p-6 h-fit">
              <p className="label-upper text-muted mb-5">How it works</p>
              <ol className="space-y-5">
                {[
                  ['Upload', 'Files go up a few at a time, so a big stack never stalls your browser or the server.'],
                  ['Read & extract', 'In the background each file is converted, read (OCR for scans) and its fields extracted by AI.'],
                  ['Find the vendor', 'Tax ID, bank account, PO number and email are matched directly. The AI agent only steps in when those don\'t settle it.'],
                  ['Confirm', 'Check the matches, create any missing vendors from the prefilled suggestions, then confirm to create the invoices.'],
                ].map(([t, d], i) => (
                  <li key={t} className="flex gap-4">
                    <span className="grid place-items-center size-7 shrink-0 text-[12px] font-bold bg-canvas text-ink border border-hairline-strong">
                      {i + 1}
                    </span>
                    <div>
                      <p className="text-title-sm">{t}</p>
                      <p className="text-body-sm text-muted">{d}</p>
                    </div>
                  </li>
                ))}
              </ol>
            </aside>
          </div>
        </Section>

        <Section title="Recent batches">
          <Table
            rowKey={(b) => b.batch_id}
            onRowClick={(b) => navigate(`/clerk/bulk/${b.batch_id}`)}
            rows={batches.data || []}
            empty={<EmptyState title="No batches yet">Batches you upload appear here.</EmptyState>}
            columns={[
              { key: 'batch_id', header: '#', render: (b) => `#${b.batch_id}` },
              { key: 'name', header: 'Name', render: (b) => b.name || '—' },
              { key: 'created_at', header: 'Uploaded', render: (b) => formatDateTime(b.created_at) },
              { key: 'total', header: 'Files', align: 'right' },
              {
                key: 'state', header: 'State', render: (b) => (
                  <span className="flex flex-wrap gap-1">
                    {b.pending > 0 && <StatusBadge status="pending_approval" label={`${b.pending} processing`} />}
                    {b.ready > 0 && <StatusBadge status="extracted" label={`${b.ready} ready`} />}
                    {b.needs_vendor > 0 && <StatusBadge status="warning" label={`${b.needs_vendor} need vendor`} />}
                    {b.confirmed > 0 && <StatusBadge status="approved" label={`${b.confirmed} confirmed`} />}
                    {b.problems > 0 && <StatusBadge status="fail" label={`${b.problems} problems`} />}
                  </span>
                ),
              },
            ]}
          />
        </Section>
      </Container>
    </>
  )
}

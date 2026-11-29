// Invoice file types the backend accepts (backend/app/services/document_converter.py)
// and the chunked bulk uploader.
import { bulkApi } from '../api/endpoints'

export const MAX_FILE_BYTES = 10 * 1024 * 1024 // MAX_FILE_SIZE in backend/app/core/config.py

export const ACCEPTED_EXTENSIONS = [
  '.pdf', '.jpg', '.jpeg', '.png', '.tif', '.tiff', '.bmp', '.gif', '.webp',
  '.docx', '.odt', '.xlsx', '.rtf', '.txt', '.csv', '.html', '.htm',
]
export const ACCEPT_ATTR = ACCEPTED_EXTENSIONS.join(',')
export const FORMATS_LABEL = 'PDF, images (JPG, PNG, TIFF, BMP, GIF, WEBP), DOCX, ODT, XLSX, RTF, TXT, CSV or HTML'

const LEGACY = ['.doc', '.xls']

function extension(name) {
  const i = name.lastIndexOf('.')
  return i >= 0 ? name.slice(i).toLowerCase() : ''
}

// null when the file looks fine, otherwise a message for the clerk
export function fileProblem(file) {
  const ext = extension(file.name)
  if (LEGACY.includes(ext)) return `Old ${ext.slice(1).toUpperCase()} files are not supported. Save as ${ext === '.doc' ? 'DOCX' : 'XLSX'} or PDF.`
  if (!ACCEPTED_EXTENSIONS.includes(ext)) return 'Unsupported file type.'
  if (file.size === 0) return 'The file is empty.'
  if (file.size > MAX_FILE_BYTES) return 'Larger than 10 MB.'
  return null
}

/**
 * Upload files to a batch in small chunks so neither the browser nor the server
 * holds everything at once: `chunkSize` files per request, `parallel` requests
 * in flight. onProgress({ sent, total, accepted, rejected: [{filename, error}] }).
 */
export async function uploadInChunks(batchId, files, { chunkSize = 5, parallel = 2, onProgress, signal } = {}) {
  const chunks = []
  for (let i = 0; i < files.length; i += chunkSize) chunks.push(files.slice(i, i + chunkSize))

  const state = { sent: 0, total: files.length, accepted: 0, rejected: [] }
  let next = 0

  async function lane() {
    while (next < chunks.length) {
      if (signal?.aborted) return
      const chunk = chunks[next++]
      try {
        const result = await bulkApi.addFiles(batchId, chunk)
        state.accepted += result.accepted
        for (const f of result.files) if (!f.accepted) state.rejected.push({ filename: f.filename, error: f.error })
      } catch (err) {
        // A failed request (network, 413 ...) rejects only this chunk
        for (const f of chunk) state.rejected.push({ filename: f.name, error: err.message })
      }
      state.sent += chunk.length
      onProgress?.({ ...state, rejected: [...state.rejected] })
    }
  }

  await Promise.all(Array.from({ length: Math.min(parallel, chunks.length) }, lane))
  return state
}

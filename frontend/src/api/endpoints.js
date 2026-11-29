// One function per backend endpoint. If the backend contract changes,
// this is the only file that should need updating.
import { request, requestBlob } from './client'

export const authApi = {
  // OAuth2 password flow: form-encoded username/password
  login: (email, password) =>
    request('/auth/login', { method: 'POST', form: { username: email, password } }),
  me: () => request('/auth/me'),
}

export const vendorsApi = {
  list: () => request('/vendors/'),
  get: (id) => request(`/vendors/${id}`),
  create: (data) => request('/vendors/', { method: 'POST', body: data }),
  update: (id, data) => request(`/vendors/${id}`, { method: 'PUT', body: data }),
  // approver only: 'verified' | 'unverified' | 'suspended'
  setVerification: (id, status) =>
    request(`/vendors/${id}/verification`, { method: 'PUT', body: { verification_status: status } }),
}

export const purchaseOrdersApi = {
  // query: { vendor_id, status, q }
  list: (query) => request('/purchase-orders/', { query }),
  get: (id) => request(`/purchase-orders/${id}`),
  create: (data) => request('/purchase-orders/', { method: 'POST', body: data }),
  update: (id, data) => request(`/purchase-orders/${id}`, { method: 'PUT', body: data }),
  cancel: (id) => request(`/purchase-orders/${id}/cancel`, { method: 'POST' }),
  close: (id) => request(`/purchase-orders/${id}/close`, { method: 'POST' }),
}

export const grnsApi = {
  // query: { po_id }
  list: (query) => request('/grns/', { query }),
  get: (id) => request(`/grns/${id}`),
  create: (data) => request('/grns/', { method: 'POST', body: data }),
}

export const invoicesApi = {
  // query: { vendor_id, status, limit, offset }
  list: (query) => request('/invoices/', { query }),
  get: (id) => request(`/invoices/${id}`),
  upload: (vendorId, file) => {
    const fd = new FormData()
    fd.append('vendor_id', vendorId)
    fd.append('file', file)
    return request('/invoices/', { method: 'POST', formData: fd })
  },
  extract: (id) => request(`/invoices/${id}/extract`, { method: 'POST' }),
  review: (id) => request(`/invoices/${id}/review`),
  saveCorrections: (id, data) => request(`/invoices/${id}/review`, { method: 'PUT', body: data }),
  submit: (id) => request(`/invoices/${id}/submit`, { method: 'POST' }),
  pdf: (id) => requestBlob(`/invoices/${id}/pdf`),
  // po_id = null unlinks
  linkPurchaseOrder: (id, poId) =>
    request(`/invoices/${id}/purchase-order`, { method: 'PUT', body: { po_id: poId } }),
}

export const policiesApi = {
  list: () => request('/policies/'),
  get: (id) => request(`/policies/${id}`),
  search: (query, k = 5) => request('/policies/search', { method: 'POST', body: { query, k } }),
  rules: () => request('/policies/rules'),
  updateRule: (key, data) => request(`/policies/rules/${key}`, { method: 'PUT', body: data }),
  retire: (id) => request(`/policies/${id}/retire`, { method: 'POST' }),
  activate: (id) => request(`/policies/${id}/activate`, { method: 'POST' }),
  upload: (file, meta) => {
    const fd = new FormData()
    fd.append('file', file)
    for (const [k, v] of Object.entries(meta)) if (v) fd.append(k, v)
    return request('/policies/', { method: 'POST', formData: fd })
  },
}

export const approvalsApi = {
  // query: { limit, offset }
  pending: (query) => request('/approvals/', { query }),
  get: (id) => request(`/approvals/${id}`),
  checks: (id) => request(`/approvals/${id}/checks`),
  history: (id) => request(`/approvals/${id}/history`),
  decide: (id, decision, note) =>
    request(`/approvals/${id}/decision`, { method: 'POST', body: { decision, note } }),
  pdf: (id) => requestBlob(`/approvals/${id}/pdf`),
  agentTrace: (id) => request(`/approvals/${id}/agent-trace`),
}

export const auditorApi = {
  // query: { status, limit, offset }
  list: (query) => request('/auditor/invoices', { query }),
  get: (id) => request(`/auditor/invoices/${id}`),
  pdf: (id) => requestBlob(`/auditor/invoices/${id}/pdf`),
  agentTrace: (id) => request(`/auditor/invoices/${id}/agent-trace`),
}

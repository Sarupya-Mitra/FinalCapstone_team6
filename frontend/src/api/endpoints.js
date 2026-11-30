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
  // note: optional message for the approver
  submit: (id, note) => request(`/invoices/${id}/submit`, { method: 'POST', body: { note: note || null } }),
  pdf: (id) => requestBlob(`/invoices/${id}/pdf`),
  // po_id = null unlinks
  setCostCenter: (id, costCenterId) =>
    request(`/invoices/${id}/cost-center`, { method: 'PUT', body: { cost_center_id: costCenterId } }),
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

export const adminApi = {
  users: (role) => request('/admin/users', { query: { role } }),
  createUser: (data) => request('/admin/users', { method: 'POST', body: data }),
  updateUser: (role, id, data) => request(`/admin/users/${role}/${id}`, { method: 'PUT', body: data }),
  resetPassword: (role, id, newPassword) =>
    request(`/admin/users/${role}/${id}/reset-password`, { method: 'POST', body: { new_password: newPassword } }),
  departments: () => request('/admin/departments'),
  saveDepartment: (data, id) =>
    request(id ? `/admin/departments/${id}` : '/admin/departments', { method: id ? 'PUT' : 'POST', body: data }),
  costCenters: () => request('/admin/cost-centers'),
  saveCostCenter: (data, id) =>
    request(id ? `/admin/cost-centers/${id}` : '/admin/cost-centers', { method: id ? 'PUT' : 'POST', body: data }),
  budgets: (fiscalYear) => request('/admin/budgets', { query: { fiscal_year: fiscalYear } }),
  setBudget: (data) => request('/admin/budgets', { method: 'PUT', body: data }),
  payables: () => request('/admin/payables'),
  payments: (status) => request('/admin/payments', { query: { status } }),
  schedulePayment: (data) => request('/admin/payments', { method: 'POST', body: data }),
  markPaid: (id, data) => request(`/admin/payments/${id}/mark-paid`, { method: 'POST', body: data }),
  cancelPayment: (id) => request(`/admin/payments/${id}/cancel`, { method: 'POST' }),
  settings: () => request('/admin/settings'),
  updateSetting: (key, value) => request(`/admin/settings/${key}`, { method: 'PUT', body: { value } }),
  escalations: (status) => request('/admin/escalations', { query: { status } }),
  auditLog: (query) => request('/admin/audit-log', { query }),
}

export const analyticsApi = {
  overview: () => request('/admin/analytics/overview'),
  spendByVendor: (currency) => request('/admin/analytics/spend-by-vendor', { query: { currency } }),
  spendByMonth: (currency, months = 12) => request('/admin/analytics/spend-by-month', { query: { currency, months } }),
  exceptions: () => request('/admin/analytics/exceptions'),
  risk: () => request('/admin/analytics/risk'),
  aging: () => request('/admin/analytics/aging'),
  ai: (days = 30) => request('/admin/analytics/ai', { query: { days } }),
  extractionAccuracy: () => request('/admin/analytics/extraction-accuracy'),
}

export const assistantApi = {
  chat: (message, conversationId) =>
    request('/assistant/chat', { method: 'POST', body: { message, conversation_id: conversationId || null } }),
  conversations: () => request('/assistant/conversations'),
  conversation: (id) => request(`/assistant/conversations/${id}`),
}

export const bulkApi = {
  create: (name) => request('/bulk-uploads/', { method: 'POST', body: { name: name || null } }),
  list: () => request('/bulk-uploads/'),
  get: (id) => request(`/bulk-uploads/${id}`),
  addFiles: (id, files) => {
    const fd = new FormData()
    for (const f of files) fd.append('files', f, f.name)
    return request(`/bulk-uploads/${id}/files`, { method: 'POST', formData: fd })
  },
  // query: { status: 'active' | 'ready' | 'needs_vendor' | ..., limit, offset }
  items: (id, query) => request(`/bulk-uploads/${id}/items`, { query }),
  suggestions: (id) => request(`/bulk-uploads/${id}/vendor-suggestions`),
  createVendor: (id, vendor, itemIds) =>
    request(`/bulk-uploads/${id}/vendors`, { method: 'POST', body: { vendor, item_ids: itemIds } }),
  // itemIds omitted = every ready file (the server does at most 50 per call)
  confirm: (id, itemIds) => request(`/bulk-uploads/${id}/confirm`, { method: 'POST', body: { item_ids: itemIds ?? null } }),
  assignVendor: (itemId, vendorId) =>
    request(`/bulk-uploads/items/${itemId}/vendor`, { method: 'PUT', body: { vendor_id: vendorId } }),
  retry: (itemId) => request(`/bulk-uploads/items/${itemId}/retry`, { method: 'POST' }),
  discard: (itemId) => request(`/bulk-uploads/items/${itemId}`, { method: 'DELETE' }),
  pdf: (itemId) => requestBlob(`/bulk-uploads/items/${itemId}/pdf`),
}

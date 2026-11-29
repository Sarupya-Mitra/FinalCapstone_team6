import { Route, Routes } from 'react-router-dom'
import Layout from './components/Layout'
import { HomeRedirect, RequireAuth } from './auth/guards'
import LoginPage from './pages/LoginPage'
import NotFoundPage from './pages/NotFoundPage'
import ClerkInvoicesPage from './pages/clerk/ClerkInvoicesPage'
import UploadInvoicePage from './pages/clerk/UploadInvoicePage'
import InvoiceReviewPage from './pages/clerk/InvoiceReviewPage'
import VendorsPage from './pages/clerk/VendorsPage'
import BulkUploadPage from './pages/clerk/BulkUploadPage'
import BulkBatchPage from './pages/clerk/BulkBatchPage'
import ApprovalQueuePage from './pages/approver/ApprovalQueuePage'
import ApprovalDetailPage from './pages/approver/ApprovalDetailPage'
import AuditListPage from './pages/auditor/AuditListPage'
import AuditDetailPage from './pages/auditor/AuditDetailPage'
import PurchaseOrdersPage from './pages/procurement/PurchaseOrdersPage'
import PurchaseOrderDetailPage from './pages/procurement/PurchaseOrderDetailPage'
import PoliciesPage from './pages/policies/PoliciesPage'
import PolicyDetailPage from './pages/policies/PolicyDetailPage'
import DashboardPage from './pages/admin/DashboardPage'
import UsersPage from './pages/admin/UsersPage'
import OrganisationPage from './pages/admin/OrganisationPage'
import PaymentsPage from './pages/admin/PaymentsPage'
import OversightPage from './pages/admin/OversightPage'
import SettingsAiPage from './pages/admin/SettingsAiPage'

export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route path="/" element={<HomeRedirect />} />

      <Route element={<RequireAuth role="clerk" />}>
        <Route element={<Layout />}>
          <Route path="/clerk" element={<ClerkInvoicesPage />} />
          <Route path="/clerk/upload" element={<UploadInvoicePage />} />
          <Route path="/clerk/bulk" element={<BulkUploadPage />} />
          <Route path="/clerk/bulk/:id" element={<BulkBatchPage />} />
          <Route path="/clerk/invoices/:id" element={<InvoiceReviewPage />} />
          <Route path="/clerk/vendors" element={<VendorsPage />} />
        </Route>
      </Route>

      <Route element={<RequireAuth role="approver" />}>
        <Route element={<Layout />}>
          <Route path="/approver" element={<ApprovalQueuePage />} />
          <Route path="/approver/invoices/:id" element={<ApprovalDetailPage />} />
          <Route path="/approver/vendors" element={<VendorsPage />} />
        </Route>
      </Route>

      <Route element={<RequireAuth role="auditor" />}>
        <Route element={<Layout />}>
          <Route path="/auditor" element={<AuditListPage />} />
          <Route path="/auditor/invoices/:id" element={<AuditDetailPage />} />
        </Route>
      </Route>

      {/* Admin portal: admins manage, auditors read (oversight) */}
      <Route element={<RequireAuth roles={['admin', 'auditor']} />}>
        <Route element={<Layout />}>
          <Route path="/insights" element={<DashboardPage />} />
          <Route path="/insights/budgets" element={<OrganisationPage />} />
          <Route path="/insights/payments" element={<PaymentsPage />} />
          <Route path="/insights/oversight" element={<OversightPage />} />
          <Route path="/insights/ai" element={<SettingsAiPage />} />
        </Route>
      </Route>
      <Route element={<RequireAuth role="admin" />}>
        <Route element={<Layout />}>
          <Route path="/admin/users" element={<UsersPage />} />
          <Route path="/admin/vendors" element={<VendorsPage />} />
        </Route>
      </Route>

      {/* Shared by every role: read for all, write actions for clerks only */}
      <Route element={<RequireAuth />}>
        <Route element={<Layout />}>
          <Route path="/purchase-orders" element={<PurchaseOrdersPage />} />
          <Route path="/purchase-orders/:id" element={<PurchaseOrderDetailPage />} />
          <Route path="/policies" element={<PoliciesPage />} />
          <Route path="/policies/:id" element={<PolicyDetailPage />} />
        </Route>
      </Route>

      <Route path="*" element={<NotFoundPage />} />
    </Routes>
  )
}

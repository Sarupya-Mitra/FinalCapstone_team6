from fastapi import FastAPI
from app.services.audit import AuditMiddleware
from app.routers.auth import router as auth_router
from app.routers.vendors import router as vendor_router
from app.routers.invoices import router as invoice_router
from app.routers.approvals import router as approval_router
from app.routers.auditors import router as auditor_router
from app.routers.purchase_orders import router as purchase_order_router
from app.routers.grns import router as grn_router
from app.routers.policies import router as policy_router
from app.routers.admin import router as admin_router
from app.routers.analytics import router as analytics_router
from app.routers.assistant import router as assistant_router

app = FastAPI()

# Records every write request in audit_log (app/services/audit.py)
app.add_middleware(AuditMiddleware)

app.include_router(auth_router)
app.include_router(vendor_router)
app.include_router(invoice_router)
app.include_router(approval_router)
app.include_router(auditor_router)
app.include_router(purchase_order_router)
app.include_router(grn_router)
app.include_router(policy_router)
app.include_router(admin_router)
app.include_router(analytics_router)
app.include_router(assistant_router)

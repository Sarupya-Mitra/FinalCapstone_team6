from fastapi import FastAPI
from app.routers.auth import router as auth_router
from app.routers.vendors import router as vendor_router
from app.routers.invoices import router as invoice_router
from app.routers.approvals import router as approval_router
from app.routers.auditors import router as auditor_router
from app.routers.purchase_orders import router as purchase_order_router
from app.routers.grns import router as grn_router
from app.routers.policies import router as policy_router

app = FastAPI()

app.include_router(auth_router)
app.include_router(vendor_router)
app.include_router(invoice_router)
app.include_router(approval_router)
app.include_router(auditor_router)
app.include_router(purchase_order_router)
app.include_router(grn_router)
app.include_router(policy_router)

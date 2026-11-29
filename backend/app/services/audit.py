"""
Audit log: who did what, when, to which record.

AuditMiddleware records EVERY write request (POST/PUT/PATCH/DELETE): the
actor (from the bearer token), the action (the endpoint's name, e.g.
submit_invoice), the record (from the URL), the HTTP status and any details
the endpoint attached with audit_details(). Refused attempts are logged
too (status 4xx), which matters for security reviews.

Endpoints add context without needing the Request object:
    from app.services.audit import audit_details
    audit_details(entity_id=new_id, decision="approved")

The log is append-only by convention: no API updates or deletes it.
"""
import json
import logging
from contextvars import ContextVar

import jwt
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.config import settings
from app.db.database import get_connection_db

logger = logging.getLogger(__name__)

WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

# One mutable dict per request: sync endpoints run in a worker thread with a
# COPY of the context, so they mutate this shared dict instead of setting
# the variable (which the middleware would not see).
_details: ContextVar[dict | None] = ContextVar("audit_details", default=None)

# URL prefix -> entity type
ENTITY_TYPES = {
    "invoices": "invoice",
    "approvals": "invoice",
    "auditor": "invoice",
    "vendors": "vendor",
    "purchase-orders": "purchase_order",
    "grns": "grn",
    "policies": "policy",
    "auth": "session",
    "assistant": "assistant",
}
ADMIN_ENTITY_TYPES = {
    "users": "user",
    "departments": "department",
    "cost-centers": "cost_center",
    "budgets": "budget",
    "payments": "payment",
    "settings": "setting",
    "escalations": "escalation",
}
# Never copied into the log
SECRET_KEYS = {"password", "new_password", "bank_account_number", "access_token", "token"}


def audit_details(**values) -> None:
    """Attach details to the current request's audit entry."""
    current = _details.get()
    if current is not None:
        current.update({k: v for k, v in values.items() if k not in SECRET_KEYS})


def actor_from_token(authorization: str | None) -> tuple[str, int | None]:
    if not authorization or not authorization.lower().startswith("bearer "):
        return "anonymous", None
    try:
        payload = jwt.decode(authorization[7:], settings.JWT_SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])
        return str(payload.get("role") or "anonymous"), int(payload.get("sub"))
    except Exception:
        return "anonymous", None


def entity_for(path: str, path_params: dict) -> tuple[str, str | None]:
    parts = [p for p in path.strip("/").split("/") if p]
    entity = "other"
    if parts:
        if parts[0] == "admin" and len(parts) > 1:
            entity = ADMIN_ENTITY_TYPES.get(parts[1], parts[1])
        else:
            entity = ENTITY_TYPES.get(parts[0], parts[0])
    entity_id = next((str(v) for k, v in path_params.items() if k.endswith("id") or k in ("id", "rule_key", "key")), None)
    return entity, entity_id


def write_audit(actor_role, actor_id, action, entity_type, entity_id, details) -> None:
    """Separate autocommit connection: the request's transaction is already over."""
    try:
        conn = get_connection_db()
        try:
            conn.autocommit = True
            with conn.cursor() as cursor:
                cursor.execute("SET statement_timeout = '5s'")
                cursor.execute(
                    """
                    INSERT INTO audit_log (actor_role, actor_id, actor_name, action, entity_type, entity_id, details)
                    VALUES (%s, %s,
                            (SELECT name FROM app_users WHERE role = %s AND id = %s),
                            %s, %s, %s, %s::jsonb)
                    """,
                    (actor_role, actor_id, actor_role, actor_id, action[:60], entity_type[:40],
                     (entity_id or None) and str(entity_id)[:60], json.dumps(details, default=str)),
                )
        finally:
            conn.close()
    except Exception as e:
        logger.error("Audit log write failed for %s: %s", action, e)


class AuditMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if request.method not in WRITE_METHODS:
            return await call_next(request)
        details: dict = {}
        token = _details.set(details)
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            _details.reset(token)
            route = request.scope.get("route")
            action = getattr(getattr(route, "endpoint", None), "__name__", None) or f"{request.method} {request.url.path}"
            entity_type, entity_id = entity_for(request.url.path, request.scope.get("path_params") or {})
            entity_id = details.pop("entity_id", None) or entity_id
            role, actor_id = details.pop("actor", None) or actor_from_token(request.headers.get("authorization"))
            details.update(method=request.method, path=request.url.path, status=status)
            write_audit(role, actor_id, action, entity_type, entity_id, details)

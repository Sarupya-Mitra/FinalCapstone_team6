import jwt
from fastapi import Depends, HTTPException, APIRouter
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm

from app.core.config import settings
from app.core.security import (verify_password, create_access_token)
from app.db.database import get_connection_db
from app.services.audit import audit_details

router = APIRouter(
    prefix="/auth",
    tags=["Authentication"]
)

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")

# One table per role; columns keep each table's own prefix.
# Login checks the tables in this order.
ROLE_TABLES = {
    "clerk":    {"table": "clerks",    "id": "c_id",   "name": "c_name",   "email": "c_email",   "password": "c_password"},
    "approver": {"table": "approvers", "id": "app_id", "name": "app_name", "email": "app_email", "password": "app_password"},
    "auditor":  {"table": "auditors",  "id": "aud_id", "name": "aud_name", "email": "aud_email", "password": "aud_password"},
    "admin":    {"table": "admins",    "id": "adm_id", "name": "adm_name", "email": "adm_email", "password": "adm_password"},
}
ROLES = tuple(ROLE_TABLES)


@router.post("/login")
def login(form_data: OAuth2PasswordRequestForm = Depends()):
    """Find the user in clerks, then approvers, auditors and admins."""
    audit_details(email=form_data.username)
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            user, role = None, None
            for role_name, t in ROLE_TABLES.items():
                cursor.execute(
                    f"""
                    SELECT {t['id']}, {t['name']}, {t['email']}, {t['password']}, is_active
                    FROM {t['table']}
                    WHERE {t['email']} = %s
                    """,
                    (form_data.username,)
                )
                user = cursor.fetchone()
                if user:
                    role = role_name
                    break

            if not user:
                raise HTTPException(
                    status_code=401,
                    detail="Invalid email or password"
                )

            user_id, name, email, stored_password, is_active = user

            if not (verify_password(form_data.password, stored_password)):
                raise HTTPException(
                    status_code=401,
                    detail="Incorrect email or password"
                )

            if not is_active:
                raise HTTPException(
                    status_code=403,
                    detail="Inactive user"
                )
            token = create_access_token(user_id, role)
            audit_details(actor=(role, user_id), entity_id=f"{role}:{user_id}")

            return {
                "access_token": token,
                "token_type": "bearer",
            }

    finally:
        conn.close()

# ------------------------------------------------
# Get current logged-in user
# ------------------------------------------------

def get_current_user(
        token: str = Depends(oauth2_scheme),
):
    credentials_exception = HTTPException(
        status_code=401,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(
            token,
            settings.JWT_SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
        )
        user_id = int(payload.get("sub"))
        role = payload.get("role")
        if role not in ROLE_TABLES:
            raise credentials_exception

    except (jwt.InvalidTokenError, TypeError, ValueError):
        raise credentials_exception

    t = ROLE_TABLES[role]
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT {t['id']}, {t['name']}, {t['email']}, is_active
                FROM {t['table']}
                WHERE {t['id']} = %s
                """,
                (user_id,)
            )
            user = cursor.fetchone()
            # A deactivated user is locked out at once, not when the token expires
            if not user or not user[3]:
                raise credentials_exception

            return {
                "id": user[0],
                "name": user[1],
                "email": user[2],
                "role": role,
            }
    finally:
        conn.close()

# ------------------------------------------------
# GET LOGGED-IN USER DETAILS
# ------------------------------------------------
@router.get("/me")
def get_my_profile(
        current_user: dict = Depends(get_current_user),
):
    return current_user

# ------------------------------------------------
# ROLE-BASED ACCESS CONTROL
# ------------------------------------------------
def require_role(required_role: str):
    return require_roles(required_role)


def require_roles(*allowed_roles: str):
    """Allow any of the given roles (e.g. require_roles("auditor", "admin"))."""
    def role_checker(
            current_user: dict = Depends(get_current_user)
    ):
        if current_user["role"] not in allowed_roles:
            raise HTTPException(
                status_code=403,
                detail="You don't have permission to access this resource",
            )
        return current_user
    return role_checker

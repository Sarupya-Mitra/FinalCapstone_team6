"""
Admin-editable settings (system_settings table) with safe defaults.

The deterministic controls read their thresholds through get_setting(), so
an admin can tune them in the portal without a code change. Values are
cached for a few seconds; updating a setting clears the cache. If the
database is unavailable the code default is used, so the controls never
fail because of a missing setting.

Every setting has a type and bounds here, so a bad value can never be
stored (and so never silently disable a control).
"""
import json
import logging
import threading
import time
from dataclasses import dataclass
from decimal import Decimal

from app.db.database import get_connection_db

logger = logging.getLogger(__name__)
CACHE_SECONDS = 10


@dataclass(frozen=True)
class SettingSpec:
    default: float | int
    minimum: float
    maximum: float
    kind: type
    description: str


SETTINGS: dict[str, SettingSpec] = {
    "risk_medium_at": SettingSpec(25, 1, 99, int, "Risk score from which an invoice gets a detailed review."),
    "risk_high_at": SettingSpec(60, 2, 100, int, "Risk score from which an invoice is escalated."),
    "po_price_tolerance_pct": SettingSpec(2, 0, 50, float, "How far (%) a unit price may exceed the PO price."),
    "po_qty_tolerance_pct": SettingSpec(0, 0, 50, float, "How far (%) billed quantity may exceed ordered/accepted quantity."),
    "budget_warning_pct": SettingSpec(90, 50, 100, float, "Warn when an invoice takes a cost center past this % of its budget."),
    "min_escalation_note": SettingSpec(30, 10, 500, int, "Minimum length of the approver's note on an escalated invoice."),
}

_cache: dict = {"at": 0.0, "values": {}}
_lock = threading.Lock()


def validate(key: str, value) -> float | int:
    spec = SETTINGS.get(key)
    if spec is None:
        raise KeyError(key)
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"{key} must be a number")
    try:
        number = spec.kind(Decimal(str(value))) if spec.kind is int else float(value)
    except Exception:
        raise ValueError(f"{key} must be a number") from None
    if spec.kind is int and Decimal(str(value)) != int(number):
        raise ValueError(f"{key} must be a whole number")
    if not spec.minimum <= number <= spec.maximum:
        raise ValueError(f"{key} must be between {spec.minimum:g} and {spec.maximum:g}")
    return number


def _load() -> dict:
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT key, value FROM system_settings")
            return {key: value for key, value in cursor.fetchall()}
    finally:
        conn.close()


def all_settings() -> dict:
    now = time.monotonic()
    with _lock:
        if now - _cache["at"] < CACHE_SECONDS:
            return _cache["values"]
    try:
        values = _load()
    except Exception as e:  # DB down or table missing: fall back to defaults
        logger.warning("Settings unavailable, using defaults: %s", e)
        values = {}
    with _lock:
        _cache.update(at=now, values=values)
    return values


def get_setting(key: str):
    spec = SETTINGS[key]
    stored = all_settings().get(key)
    if stored is None:
        return spec.default
    try:
        return validate(key, stored)
    except ValueError:
        logger.warning("Invalid stored setting %s=%r, using default", key, stored)
        return spec.default


def invalidate() -> None:
    with _lock:
        _cache["at"] = 0.0


def save_setting(cursor, key: str, value, updated_by: str) -> float | int:
    number = validate(key, value)
    if key in ("risk_medium_at", "risk_high_at"):
        medium = number if key == "risk_medium_at" else get_setting("risk_medium_at")
        high = number if key == "risk_high_at" else get_setting("risk_high_at")
        if medium >= high:
            raise ValueError("risk_medium_at must be lower than risk_high_at")
    cursor.execute(
        """
        INSERT INTO system_settings (key, value, description, updated_by)
        VALUES (%s, %s::jsonb, %s, %s)
        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now(),
                                        updated_by = EXCLUDED.updated_by
        """,
        (key, json.dumps(number), SETTINGS[key].description, updated_by),
    )
    invalidate()
    return number

"""
Thresholds and weights for the deterministic controls.

Kept in one module so they are easy to review and test. The admin portal
(Phase 6) will move them to a system_settings table; until then a change
here is a code change, and RULES_VERSION is stored with every risk
assessment so old scores stay explainable.
"""
from decimal import Decimal

RULES_VERSION = "2026.11-p2"

# ---------------- PO / three-way matching ----------------
# Unit price may exceed the PO price by at most this percentage
PO_PRICE_TOLERANCE_PCT = Decimal("2")
# Billed quantity may exceed ordered / accepted quantity by at most this percentage
PO_QTY_TOLERANCE_PCT = Decimal("0")
# Two item names are the same item when their similarity is at least this
ITEM_NAME_MATCH_RATIO = 0.80

# ---------------- Semantic duplicates ----------------
DUP_TOTAL_TOLERANCE_PCT = Decimal("1")    # totals within 1%
DUP_DATE_WINDOW_DAYS = 30                 # invoice dates within 30 days
DUP_NUMBER_SIMILARITY = 0.60              # invoice-number similarity (0..1)
DUP_ITEMS_SIMILARITY = 0.60               # line-item overlap (0..1)

# ---------------- Anomalies (vendor history) ----------------
ANOMALY_MIN_HISTORY = 3                   # invoices needed for statistics
ANOMALY_TOTAL_ZSCORE = Decimal("3")       # total this many std-devs above the mean
ANOMALY_TOTAL_MULTIPLE = Decimal("2")     # ... or this many times the largest past total
ANOMALY_PRICE_WARN_PCT = Decimal("10")    # unit price up >10% vs last paid
ANOMALY_PRICE_FAIL_PCT = Decimal("30")    # unit price up >30% vs last paid
ANOMALY_BURST_COUNT = 3                   # this many invoices from one vendor ...
ANOMALY_BURST_DAYS = 7                    # ... within this many days
ANOMALY_ROUND_AMOUNT = Decimal("10000")   # suspiciously round totals at/above this

# ---------------- Authenticity ----------------
# PDF producers/creators associated with editing an existing document
EDITING_TOOLS = (
    "photoshop", "gimp", "illustrator", "inkscape", "paint", "canva",
    "pdf editor", "pdfescape", "sejda", "ilovepdf", "smallpdf", "pdffiller",
    "foxit phantom", "nitro", "pdf-xchange editor", "acrobat pro",
)
# Modified this long after creation counts as edited
AUTH_MODIFIED_AFTER_HOURS = 24

# ---------------- Risk scoring ----------------
# Points per failed check; a warning scores WARNING_FACTOR of that.
FAIL_POINTS = {
    "duplicate": 45,
    "semantic_duplicate": 35,
    "vendor_verification": 35,
    "three_way_match": 30,
    "po_match": 25,
    "authenticity": 25,
    "invoice_total": 20,
    "policy": 20,
    "line_total": 15,
    "missing_field": 15,
    "anomaly": 15,
    "text_readable": 10,
    "budget": 15,
}
WARNING_FACTOR = Decimal("0.35")
RISK_MEDIUM_AT = 25
RISK_HIGH_AT = 60
# Evidence that always makes an invoice high risk, whatever the score
CRITICAL_FLAGS = {"bank_account_mismatch", "vendor_suspended", "exact_duplicate"}
REVIEW_TIER = {"low": "standard", "medium": "detailed", "high": "escalated"}

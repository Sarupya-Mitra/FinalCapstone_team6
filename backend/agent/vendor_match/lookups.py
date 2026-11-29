"""
Deterministic vendor lookups: plain SQL, no LLM.

Each lookup returns Candidate hits, one per vendor, with the reason it
matched. They are used two ways:
  * directly by the resolver (resolver.py), which auto-assigns a vendor when
    one strong identifier (tax id, bank account, PO number) points at exactly
    one vendor, and
  * as tools the vendor agent may choose (agent_graph.py) when it does not.

Bank account numbers never leave this module: they are compared as keyed
hashes, and results only ever show the last four digits.
"""
from dataclasses import dataclass, field

from app.db.database import fetch_all_dicts, fetch_one_dict
from app.services.procurement import hash_bank_account, normalize_po_number
from agent.tools.common import normalize_number, normalize_text, similarity

# Evidence weights (0-1). Combined as 1 - prod(1 - w): independent signals add up.
WEIGHTS = {
    "tax_id": 0.9,
    "bank_account": 0.9,
    "po_number": 0.8,
    "email_domain": 0.6,
    "name": 0.7,        # multiplied by the name similarity
    "address": 0.3,     # multiplied by the address similarity
    "phone": 0.5,
}
STRONG_SIGNALS = {"tax_id", "bank_account", "po_number"}
NAME_MIN_SIMILARITY = 0.6
# Free mail providers say nothing about which company sent the invoice
FREE_MAIL_DOMAINS = {
    "gmail.com", "yahoo.com", "yahoo.co.in", "outlook.com", "hotmail.com", "live.com",
    "icloud.com", "aol.com", "proton.me", "protonmail.com", "rediffmail.com", "zoho.com",
}
_LEGAL_SUFFIXES = {
    "ltd", "limited", "llc", "llp", "inc", "incorporated", "corp", "corporation", "co",
    "company", "pvt", "private", "plc", "gmbh", "pte", "the", "and",
}

VENDOR_FIELDS = """
    vendor_id, vendor_name, tax_id, active, verification_status, email_domain,
    phone, registered_address, bank_account_last4, payment_terms_days
"""


@dataclass
class Candidate:
    vendor_id: int
    vendor_name: str
    signals: dict = field(default_factory=dict)   # signal -> weight actually earned
    reasons: list = field(default_factory=list)
    active: bool = True
    verification_status: str = "unverified"

    @property
    def score(self) -> float:
        remaining = 1.0
        for weight in self.signals.values():
            remaining *= 1 - weight
        return round(1 - remaining, 3)

    @property
    def strong(self) -> set:
        return STRONG_SIGNALS & set(self.signals)

    def add(self, signal: str, weight: float, reason: str) -> None:
        if weight > self.signals.get(signal, 0):
            self.signals[signal] = round(weight, 3)
        if reason not in self.reasons:
            self.reasons.append(reason)

    def as_dict(self) -> dict:
        return {
            "vendor_id": self.vendor_id,
            "vendor_name": self.vendor_name,
            "score": self.score,
            "signals": sorted(self.signals),
            "reasons": self.reasons,
            "active": self.active,
            "verification_status": self.verification_status,
        }


def company_key(name: str | None) -> str:
    """'ACME Supplies Pvt. Ltd.' -> 'acme supplies' (for comparing company names)."""
    words = [w for w in normalize_text(name).split() if w not in _LEGAL_SUFFIXES]
    return " ".join(words)


def name_similarity(a: str | None, b: str | None) -> float:
    left, right = company_key(a), company_key(b)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    # One name contained in the other ("Nimbus" vs "Nimbus Cloud Services")
    if len(min(left, right, key=len)) >= 4 and (left in right or right in left):
        return 0.85
    tokens_l, tokens_r = set(left.split()), set(right.split())
    jaccard = len(tokens_l & tokens_r) / len(tokens_l | tokens_r)
    return max(similarity(left, right), jaccard)


def _digits(value: str | None) -> str:
    return "".join(ch for ch in value or "" if ch.isdigit())


def _candidate(pool: dict, row: dict) -> Candidate:
    hit = pool.get(row["vendor_id"])
    if hit is None:
        hit = Candidate(row["vendor_id"], row["vendor_name"], active=row["active"],
                        verification_status=row["verification_status"])
        pool[row["vendor_id"]] = hit
    return hit


# ------------------------------------------------------------------
# Individual lookups (each usable as a tool)
# ------------------------------------------------------------------
def by_tax_id(cursor, tax_ids: list[str], pool: dict | None = None) -> dict:
    pool = {} if pool is None else pool
    wanted = {normalize_number(t) for t in tax_ids if normalize_number(t)}
    if not wanted:
        return pool
    cursor.execute(
        f"""
        SELECT {VENDOR_FIELDS} FROM vendors
        WHERE upper(regexp_replace(coalesce(tax_id, ''), '[^A-Za-z0-9]', '', 'g')) = ANY(%s)
        """,
        (sorted(wanted),),
    )
    for row in fetch_all_dicts(cursor):
        _candidate(pool, row).add("tax_id", WEIGHTS["tax_id"], f"Tax ID {row['tax_id']} matches")
    return pool


def by_bank_accounts(cursor, accounts: list[str], pool: dict | None = None) -> dict:
    pool = {} if pool is None else pool
    hashes = []
    for number in accounts:
        try:
            hashes.append(hash_bank_account(number)[1])
        except ValueError:
            continue
    if not hashes:
        return pool
    cursor.execute(
        f"SELECT {VENDOR_FIELDS} FROM vendors WHERE bank_account_hash = ANY(%s)",
        (hashes,),
    )
    for row in fetch_all_dicts(cursor):
        _candidate(pool, row).add(
            "bank_account", WEIGHTS["bank_account"],
            f"Bank account ••••{row['bank_account_last4']} matches the registered account",
        )
    return pool


def by_po_numbers(cursor, po_numbers: list[str], pool: dict | None = None) -> dict:
    pool = {} if pool is None else pool
    wanted = sorted({normalize_po_number(p) for p in po_numbers if normalize_po_number(p)})
    if not wanted:
        return pool
    cursor.execute(
        f"""
        SELECT {", ".join("v." + c.strip() for c in VENDOR_FIELDS.split(","))}, po.po_number
        FROM purchase_orders po
        JOIN vendors v ON v.vendor_id = po.vendor_id
        WHERE upper(regexp_replace(po.po_number, '[^A-Za-z0-9]', '', 'g')) = ANY(%s)
        """,
        (wanted,),
    )
    for row in fetch_all_dicts(cursor):
        _candidate(pool, row).add("po_number", WEIGHTS["po_number"],
                                  f"Purchase order {row['po_number']} was issued to this vendor")
    return pool


def by_email_domains(cursor, domains: list[str], pool: dict | None = None) -> dict:
    pool = {} if pool is None else pool
    wanted = sorted({d.lower() for d in domains if d and d.lower() not in FREE_MAIL_DOMAINS})
    if not wanted:
        return pool
    cursor.execute(
        f"""
        SELECT {VENDOR_FIELDS} FROM vendors
        WHERE email_domain IS NOT NULL
          AND (lower(email_domain) = ANY(%s)
               OR EXISTS (SELECT 1 FROM unnest(%s::text[]) d WHERE d LIKE '%%.' || lower(email_domain)))
        """,
        (wanted, wanted),
    )
    for row in fetch_all_dicts(cursor):
        _candidate(pool, row).add("email_domain", WEIGHTS["email_domain"],
                                  f"Email domain {row['email_domain']} matches")
    return pool


def by_phone(cursor, phones: list[str], pool: dict | None = None) -> dict:
    pool = {} if pool is None else pool
    wanted = sorted({_digits(p)[-10:] for p in phones if len(_digits(p)) >= 8})
    if not wanted:
        return pool
    cursor.execute(
        f"""
        SELECT {VENDOR_FIELDS} FROM vendors
        WHERE right(regexp_replace(coalesce(phone, ''), '[^0-9]', '', 'g'), 10) = ANY(%s)
        """,
        (wanted,),
    )
    for row in fetch_all_dicts(cursor):
        _candidate(pool, row).add("phone", WEIGHTS["phone"], f"Phone number {row['phone']} matches")
    return pool


def by_name(cursor, names: list[str], address: str | None = None, pool: dict | None = None,
            min_similarity: float = NAME_MIN_SIMILARITY) -> dict:
    """Fuzzy company-name match against every vendor (the vendor master is small)."""
    pool = {} if pool is None else pool
    names = [n for n in names if company_key(n)]
    if not names:
        return pool
    cursor.execute(f"SELECT {VENDOR_FIELDS} FROM vendors")
    for row in fetch_all_dicts(cursor):
        best = max(name_similarity(n, row["vendor_name"]) for n in names)
        if best < min_similarity:
            continue
        hit = _candidate(pool, row)
        hit.add("name", WEIGHTS["name"] * best,
                f"Name is {'identical to' if best == 1 else f'{best:.0%} similar to'} '{row['vendor_name']}'")
        if address and row["registered_address"]:
            addr = similarity(normalize_text(address), normalize_text(row["registered_address"]))
            if addr >= 0.6:
                hit.add("address", WEIGHTS["address"] * addr, f"Address is {addr:.0%} similar")
    return pool


def vendor_profile(cursor, vendor_id: int) -> dict | None:
    """Master data and billing pattern of one vendor (no bank details)."""
    cursor.execute(f"SELECT {VENDOR_FIELDS} FROM vendors WHERE vendor_id = %s", (vendor_id,))
    vendor = fetch_one_dict(cursor)
    if vendor is None:
        return None
    cursor.execute(
        """
        SELECT count(*) AS invoice_count,
               round(avg(total_amount), 2) AS average_total,
               max(invoice_date) AS last_invoice_date,
               string_agg(DISTINCT currency, ',') AS currencies
        FROM invoices
        WHERE vendor_id = %s AND duplicate_of_invoice_id IS NULL
        """,
        (vendor_id,),
    )
    stats = fetch_one_dict(cursor) or {}
    cursor.execute(
        """
        SELECT ii.item_name, count(*) AS times
        FROM invoice_items ii JOIN invoices i ON i.invoice_id = ii.invoice_id
        WHERE i.vendor_id = %s
        GROUP BY ii.item_name ORDER BY count(*) DESC, ii.item_name LIMIT 8
        """,
        (vendor_id,),
    )
    items = [r["item_name"] for r in fetch_all_dicts(cursor)]
    vendor["bank_account"] = f"••••{vendor.pop('bank_account_last4')}" if vendor.get("bank_account_last4") else None
    return {**vendor, **stats, "common_items": items}


def item_overlap(cursor, vendor_id: int, item_names: list[str]) -> dict:
    """How many of this invoice's items the vendor has billed before."""
    from agent.tools.common import normalize_item

    wanted = {normalize_item(n) for n in item_names if normalize_item(n)}
    if not wanted:
        return {"items_on_invoice": 0, "seen_before": []}
    cursor.execute(
        """
        SELECT DISTINCT ii.item_name FROM invoice_items ii
        JOIN invoices i ON i.invoice_id = ii.invoice_id
        WHERE i.vendor_id = %s
        UNION
        SELECT DISTINCT poi.item_name FROM purchase_order_items poi
        JOIN purchase_orders po ON po.po_id = poi.po_id
        WHERE po.vendor_id = %s
        """,
        (vendor_id, vendor_id),
    )
    known = {normalize_item(r[0]) for r in cursor.fetchall() if r[0]}
    seen = sorted(w for w in wanted if any(similarity(w, k) >= 0.8 for k in known))
    return {"items_on_invoice": len(wanted), "seen_before": seen}

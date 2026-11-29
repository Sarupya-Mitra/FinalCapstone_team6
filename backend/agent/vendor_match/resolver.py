"""
Find which vendor issued an invoice.

    facts = gather_facts(document_text, extraction)      # regex + the AI-extracted seller block
    result = resolve_vendor(cursor, facts, extraction)

Order of work (cheapest and most reliable first):
  1. Deterministic lookups (lookups.py): tax id, bank account, PO number,
     email domain, phone, fuzzy name. If exactly ONE vendor holds a strong
     identifier (tax id / bank / PO) and nothing points elsewhere, it is
     assigned straight away: no LLM call.
  2. Otherwise (name-only hits, conflicting identifiers, nothing found but a
     name to search for) the vendor agent (agent_graph.py) picks lookup tools
     itself and returns a decision with its reasons.
  3. If the agent is off, unavailable or unsure, the deterministic ranking
     decides: a clear fuzzy winner is suggested, otherwise the invoice
     needs a vendor.

Always returned: the other EXISTING vendors the invoice might belong to
(ranked, with reasons) and, when nothing matched, a prefilled new-vendor
draft built from the document.
"""
import logging
from contextlib import nullcontext
from datetime import date

from agent.tools.documents import mask_account, parse_document_facts
from agent.vendor_match.lookups import (
    FREE_MAIL_DOMAINS, Candidate, by_bank_accounts, by_email_domains, by_name, by_phone,
    by_po_numbers, by_tax_id, company_key,
)
from agent.tools.common import normalize_number

logger = logging.getLogger(__name__)

AUTO_MATCH_MIN_SCORE = 0.85      # strong identifier, single vendor
FUZZY_MATCH_MIN_SCORE = 0.6      # name/domain only, used when the agent can't decide
FUZZY_MATCH_MIN_MARGIN = 0.2     # ... and only with a clear lead over the runner-up
AGENT_ACCEPT_MIN_CONFIDENCE = 0.6
OTHER_CANDIDATE_MIN_SCORE = 0.25
MAX_OTHER_CANDIDATES = 5
_HEADER_NOISE = ("invoice", "tax invoice", "bill", "receipt", "page", "date", "original", "copy")


# ------------------------------------------------------------------
# Facts
# ------------------------------------------------------------------
def gather_facts(text: str, extraction: dict | None) -> dict:
    """What the document says about its issuer. bank_accounts stay server-side."""
    regex = parse_document_facts(text or "")
    seller = (extraction or {}).get("vendor") or {}

    names = [seller.get("name")] if seller.get("name") else []
    header_names = [line for line in regex["header_lines"]
                    if company_key(line) and not line.lower().startswith(_HEADER_NOISE)]

    emails = list(dict.fromkeys(([seller["email"]] if seller.get("email") else []) + regex["emails"]))
    domains = list(dict.fromkeys([e.split("@", 1)[1] for e in emails if "@" in e] + regex["email_domains"]))
    tax_ids = list(dict.fromkeys(([seller["tax_id"].upper()] if seller.get("tax_id") else []) + regex["tax_ids"]))
    po_numbers = list(dict.fromkeys(
        ([extraction["po_number"]] if (extraction or {}).get("po_number") else []) + regex["po_references"]
    ))
    return {
        "names": names,
        "header_names": header_names[:3],
        "address": seller.get("address"),
        "phones": [seller["phone"]] if seller.get("phone") else [],
        "website": seller.get("website"),
        "emails": emails,
        "email_domains": domains,
        "tax_ids": tax_ids,
        "po_numbers": po_numbers,
        "bank_accounts": regex["bank_accounts"],   # never sent to the LLM or the browser
    }


def public_facts(facts: dict) -> dict:
    """facts safe to store/show: bank accounts masked."""
    shown = {k: v for k, v in facts.items() if k != "bank_accounts"}
    shown["bank_accounts"] = [mask_account(a) for a in facts.get("bank_accounts", [])]
    return shown


# ------------------------------------------------------------------
# Deterministic stage
# ------------------------------------------------------------------
def deterministic_candidates(cursor, facts: dict) -> dict[int, Candidate]:
    pool: dict[int, Candidate] = {}
    by_tax_id(cursor, facts["tax_ids"], pool)
    by_bank_accounts(cursor, facts["bank_accounts"], pool)
    by_po_numbers(cursor, facts["po_numbers"], pool)
    by_email_domains(cursor, facts["email_domains"], pool)
    by_phone(cursor, facts["phones"], pool)
    by_name(cursor, facts["names"], facts.get("address"), pool)
    if not facts["names"]:
        # No AI-extracted seller name: try the document's first lines, strictly
        by_name(cursor, facts["header_names"], facts.get("address"), pool, min_similarity=0.8)
    return pool


def ranked(pool: dict[int, Candidate]) -> list[Candidate]:
    return sorted(pool.values(), key=lambda c: (-c.score, -len(c.strong), c.vendor_name))


def deterministic_decision(pool: dict[int, Candidate]) -> dict | None:
    """A vendor when ONE vendor holds strong identifiers and none conflict; else None."""
    with_strong = [c for c in pool.values() if c.strong]
    if len(with_strong) != 1:
        return None
    winner = with_strong[0]
    if winner.score < AUTO_MATCH_MIN_SCORE:
        return None
    return {"vendor_id": winner.vendor_id, "method": "deterministic",
            "confidence": winner.score, "evidence": winner.reasons}


def conflicts(pool: dict[int, Candidate]) -> list[str]:
    """Strong identifiers on one document pointing at different vendors."""
    with_strong = [c for c in pool.values() if c.strong]
    if len(with_strong) < 2:
        return []
    return [
        "Identifiers on the document point at different vendors: "
        + "; ".join(f"{c.vendor_name} ({', '.join(sorted(c.strong))})" for c in with_strong)
    ]


# ------------------------------------------------------------------
# New vendor draft
# ------------------------------------------------------------------
def draft_vendor(facts: dict, extraction: dict | None) -> dict:
    """A prefilled vendor form (VendorCreate fields) from what the document shows."""
    extraction = extraction or {}
    name = (facts["names"] or facts["header_names"] or [None])[0]
    domain = next((d for d in facts["email_domains"] if d not in FREE_MAIL_DOMAINS), None)
    contact = (facts["emails"] or facts["phones"] or [None])[0]
    terms = 30
    try:
        if extraction.get("invoice_date") and extraction.get("due_date"):
            days = (date.fromisoformat(extraction["due_date"]) - date.fromisoformat(extraction["invoice_date"])).days
            if 0 <= days <= 365:
                terms = days
    except ValueError:
        pass

    draft = {
        "vendor_name": (name or "")[:100] or None,
        "contact_reference": (contact or "")[:150] or None,
        "tax_id": (facts["tax_ids"] or [None])[0],
        "registered_address": facts.get("address"),
        "email_domain": domain,
        "phone": (facts["phones"] or [None])[0],
        "payment_terms_days": terms,
        # Prefilled from the document so the clerk does not retype it. The
        # vendor stays 'unverified' until an approver confirms the details.
        "bank_account_number": (facts["bank_accounts"] or [None])[0],
    }
    required = ("vendor_name", "contact_reference", "tax_id")
    draft["missing_fields"] = [f for f in required if not draft[f]]
    return draft


def draft_group_key(facts: dict, draft: dict | None) -> str | None:
    """Files from the same unknown vendor share this key (one suggestion for all)."""
    if facts["tax_ids"]:
        return f"tax:{normalize_number(facts['tax_ids'][0])}"[:200]
    name = company_key((draft or {}).get("vendor_name"))
    if name:
        return f"name:{name}"[:200]
    domain = (draft or {}).get("email_domain")
    return f"domain:{domain}"[:200] if domain else None


# ------------------------------------------------------------------
# Entry point
# ------------------------------------------------------------------
def resolve_vendor(cursor, facts: dict, extraction: dict | None = None,
                   use_agent: bool = True, llm_slot=None) -> dict:
    """
    Returns {
        status: "ready" | "needs_vendor",
        vendor_id, method, confidence, evidence,
        candidates: [other existing vendors it might belong to],
        warnings, draft, group_key, agent: {...trace} | None
    }
    `llm_slot` is a context manager that limits concurrent LLM calls.
    """
    pool = deterministic_candidates(cursor, facts)
    decision = deterministic_decision(pool)
    warnings = conflicts(pool)
    agent_info = None

    worth_asking = bool(pool or facts["names"] or facts["header_names"] or facts["tax_ids"])
    if decision is None and use_agent and worth_asking:
        from agent.vendor_match.agent_graph import run_vendor_agent

        with (llm_slot or nullcontext()):
            agent_info = run_vendor_agent(cursor, facts, extraction, pool)
        choice = agent_info.get("decision") if agent_info else None
        if choice and choice.get("decision") == "match" and choice.get("vendor_id") in pool:
            if choice["confidence"] >= AGENT_ACCEPT_MIN_CONFIDENCE:
                decision = {
                    "vendor_id": choice["vendor_id"], "method": "agent",
                    "confidence": choice["confidence"],
                    "evidence": [f"AI agent: {choice['reason']}"] + pool[choice["vendor_id"]].reasons,
                }

    order = ranked(pool)
    if decision is None and order and not (agent_info and agent_info.get("decision")):
        # Agent off/failed: accept only a clear deterministic leader
        top = order[0]
        runner_up = order[1].score if len(order) > 1 else 0
        if top.score >= FUZZY_MATCH_MIN_SCORE and top.score - runner_up >= FUZZY_MATCH_MIN_MARGIN and not warnings:
            decision = {"vendor_id": top.vendor_id, "method": "fuzzy",
                        "confidence": top.score, "evidence": top.reasons}

    chosen = decision["vendor_id"] if decision else None
    others = [c.as_dict() for c in order
              if c.vendor_id != chosen and c.score >= OTHER_CANDIDATE_MIN_SCORE][:MAX_OTHER_CANDIDATES]

    if chosen is not None:
        vendor = pool[chosen]
        if not vendor.active:
            warnings.append(f"{vendor.vendor_name} is inactive in the vendor master.")
        if vendor.verification_status == "suspended":
            warnings.append(f"{vendor.vendor_name} is suspended.")
        return {
            "status": "ready", "vendor_id": chosen, "vendor_name": vendor.vendor_name,
            "method": decision["method"], "confidence": round(float(decision["confidence"]), 3),
            "evidence": decision["evidence"], "candidates": others, "warnings": warnings,
            "draft": None, "group_key": None, "agent": agent_info,
        }

    # Nothing matched well enough: suggest creating the vendor, unless a
    # strong identifier says it already exists (then the clerk picks it).
    exists = any(c.strong for c in order)
    draft = None if exists else draft_vendor(facts, extraction)
    if agent_info and (agent_info.get("decision") or {}).get("decision") == "new_vendor":
        warnings.append(f"AI agent: {agent_info['decision']['reason']}")
    return {
        "status": "needs_vendor", "vendor_id": None, "vendor_name": None, "method": None,
        "confidence": None, "evidence": [], "candidates": others, "warnings": warnings,
        "draft": draft, "group_key": draft_group_key(facts, draft) if draft else None,
        "agent": agent_info,
    }

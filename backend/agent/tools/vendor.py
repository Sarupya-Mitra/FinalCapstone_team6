"""verify_vendor(): the document against the registered vendor master record."""
from app.services.procurement import bank_account_matches
from agent.tools.common import Check, Findings, normalize_number, normalize_text, similarity
from agent.tools.documents import mask_account

NAME_MATCH_RATIO = 0.85


def _name_on_document(vendor_name: str, text: str, header_lines: list[str]) -> float:
    """Best similarity between the vendor name and the document's header lines."""
    target = normalize_text(vendor_name)
    if target and target in normalize_text(text):
        return 1.0
    return max((similarity(target, normalize_text(line)) for line in header_lines), default=0.0)


def verify_vendor(ctx: dict) -> Check:
    vendor = ctx["vendor"]
    facts = ctx["facts"]
    f = Findings("vendor_verification")

    if vendor is None:
        f.add("fail", "The invoice's vendor does not exist in the vendor master.")
        return f.to_check("")

    f.evidence = {
        "vendor_id": vendor["vendor_id"],
        "vendor_name": vendor["vendor_name"],
        "verification_status": vendor["verification_status"],
    }

    # --- master-record status
    if not vendor["active"]:
        f.add("fail", "Vendor is inactive in the vendor master.")
    if vendor["verification_status"] == "suspended":
        f.add("fail", "Vendor is suspended.", flag="vendor_suspended")
    elif vendor["verification_status"] == "unverified":
        f.add("warning", "Vendor has not been verified by an approver yet.")

    if not ctx["text"]:
        f.add("warning", "No document text available to compare with the vendor master.")
        return f.to_check("")

    # --- vendor name printed on the document
    name_score = _name_on_document(vendor["vendor_name"], ctx["text"], facts["header_lines"])
    f.evidence["name_similarity"] = round(name_score, 2)
    if name_score < NAME_MATCH_RATIO:
        f.add(
            "warning",
            f"The document does not clearly show the vendor name '{vendor['vendor_name']}'.",
        )

    # --- bank account
    printed = facts["bank_accounts"]
    f.evidence["bank_accounts_on_document"] = [mask_account(a) for a in printed]
    f.evidence["bank_account_registered"] = (
        f"••••{vendor['bank_account_last4']}" if vendor["bank_account_hash"] else None
    )
    if printed:
        if not vendor["bank_account_hash"]:
            f.add("warning", "The invoice shows bank details but none are registered for this vendor.")
        elif not any(bank_account_matches(a, vendor["bank_account_hash"]) for a in printed):
            f.add(
                "fail",
                f"Bank account on the invoice ({', '.join(mask_account(a) for a in printed)}) "
                f"does not match the registered account (••••{vendor['bank_account_last4']}).",
                flag="bank_account_mismatch",
            )

    # --- tax id
    printed_tax = facts["tax_ids"]
    f.evidence["tax_ids_on_document"] = printed_tax
    if printed_tax and vendor["tax_id"]:
        registered = normalize_number(vendor["tax_id"])
        if registered not in {normalize_number(t) for t in printed_tax}:
            f.add(
                "fail",
                f"Tax ID on the invoice ({', '.join(printed_tax)}) does not match the registered "
                f"tax ID ({vendor['tax_id']}).",
            )

    # --- email domains
    domains = facts["email_domains"]
    f.evidence["email_domains_on_document"] = domains
    registered_domain = (vendor["email_domain"] or "").lower()
    if domains and registered_domain:
        foreign = [d for d in domains if d != registered_domain and not d.endswith("." + registered_domain)]
        if foreign:
            f.add(
                "warning",
                f"Email domain(s) on the invoice ({', '.join(foreign)}) differ from the registered "
                f"domain ({registered_domain}).",
            )

    return f.to_check(
        f"Vendor '{vendor['vendor_name']}' is verified and the document's details match the vendor master."
    )

"""
Deterministic agent tools (Phase 2).

Financial calculations and mandatory controls live here as plain Python
and raw SQL. In Phase 4 the LangGraph orchestrator calls these same
functions as tools; it can choose which extra investigations to run, but
it can never change a result or skip a mandatory control.

    verify_vendor()          vendor master vs document            -> vendor_verification
    match_purchase_order()   invoice vs PO                        -> po_match
    three_way_match()        invoice vs PO vs goods received      -> three_way_match
    check_duplicates()       near-duplicate invoices              -> semantic_duplicate
    get_vendor_history() + detect_anomalies()                     -> anomaly
    check_authenticity()     PDF metadata / structure             -> authenticity
    calculate_risk_score()   all checks -> score, level, review tier
"""
from agent.tools.runner import assess_invoice, run_verification

__all__ = ["assess_invoice", "run_verification"]

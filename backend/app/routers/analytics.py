"""
Analytics for the admin portal: spend, cycle time, exceptions, risk, aging,
AI observability and extraction accuracy. Raw SQL aggregates; read-only;
admins and auditors.
"""
from fastapi import APIRouter, Depends, Query

from app.db.database import fetch_all_dicts, fetch_one_dict, get_connection_db
from app.routers.auth import require_roles

router = APIRouter(prefix="/admin/analytics", tags=["Analytics"])
oversight = require_roles("admin", "auditor")

# Invoices that count as real spend (not duplicates, not rejected)
LIVE = "duplicate_of_invoice_id IS NULL AND status IN ('pending_approval', 'discrepancy', 'approved')"


def _query(sql: str, params=(), one=False):
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
            return fetch_one_dict(cursor) if one else fetch_all_dicts(cursor)
    finally:
        conn.close()


@router.get("/overview")
def overview(current_user: dict = Depends(oversight)):
    counts = _query(
        """
        SELECT
          COUNT(*)                                                     AS invoices,
          COUNT(*) FILTER (WHERE status IN ('uploaded', 'extracted'))  AS in_progress,
          COUNT(*) FILTER (WHERE status = 'pending_approval')          AS pending_approval,
          COUNT(*) FILTER (WHERE status = 'approved')                  AS approved,
          COUNT(*) FILTER (WHERE status = 'rejected')                  AS rejected,
          COUNT(*) FILTER (WHERE review_tier = 'escalated' AND status = 'pending_approval') AS escalated_pending,
          COUNT(*) FILTER (WHERE created_at >= date_trunc('month', now())) AS this_month
        FROM invoices
        """,
        one=True,
    )
    decided = (counts["approved"] or 0) + (counts["rejected"] or 0)
    counts["approval_rate_pct"] = round(counts["approved"] / decided * 100, 1) if decided else None
    counts["spend_by_currency"] = _query(
        f"""
        SELECT currency,
               COALESCE(SUM(total_amount) FILTER (WHERE status = 'approved'), 0)  AS approved,
               COALESCE(SUM(total_amount) FILTER (WHERE status <> 'approved'), 0) AS pending
        FROM invoices WHERE {LIVE} AND total_amount IS NOT NULL
        GROUP BY currency ORDER BY approved DESC NULLS LAST
        """
    )
    counts["open_escalations"] = _query("SELECT COUNT(*) AS n FROM escalations WHERE status = 'open'", one=True)["n"]
    counts["payables"] = _query(
        """
        SELECT COUNT(*) AS invoices, COALESCE(SUM(total_amount), 0) AS amount
        FROM invoices i
        WHERE status = 'approved'
          AND NOT EXISTS (SELECT 1 FROM payments p WHERE p.invoice_id = i.invoice_id AND p.status <> 'cancelled')
        """,
        one=True,
    )
    counts["cycle_time"] = cycle_time(current_user)
    return counts


@router.get("/spend-by-vendor")
def spend_by_vendor(currency: str = Query(default="INR", min_length=3, max_length=3), limit: int = Query(default=10, le=50),
                    current_user: dict = Depends(oversight)):
    return _query(
        f"""
        SELECT v.vendor_id, v.vendor_name,
               COUNT(*)                                                  AS invoices,
               COALESCE(SUM(i.total_amount) FILTER (WHERE i.status = 'approved'), 0)  AS approved,
               COALESCE(SUM(i.total_amount) FILTER (WHERE i.status <> 'approved'), 0) AS pending
        FROM invoices i JOIN vendors v ON v.vendor_id = i.vendor_id
        WHERE {LIVE} AND i.currency = %s
        GROUP BY v.vendor_id, v.vendor_name
        ORDER BY COALESCE(SUM(i.total_amount), 0) DESC
        LIMIT %s
        """,
        (currency.upper(), limit),
    )


@router.get("/spend-by-month")
def spend_by_month(currency: str = Query(default="INR", min_length=3, max_length=3), months: int = Query(default=12, le=36),
                   current_user: dict = Depends(oversight)):
    """Invoice-date months, zero-filled so charts have no gaps."""
    return _query(
        f"""
        WITH m AS (
            SELECT generate_series(date_trunc('month', CURRENT_DATE) - (%s - 1) * interval '1 month',
                                   date_trunc('month', CURRENT_DATE), interval '1 month')::date AS month
        )
        SELECT to_char(m.month, 'YYYY-MM') AS month,
               COUNT(i.invoice_id) AS invoices,
               COALESCE(SUM(i.total_amount) FILTER (WHERE i.status = 'approved'), 0)  AS approved,
               COALESCE(SUM(i.total_amount) FILTER (WHERE i.status <> 'approved'), 0) AS pending
        FROM m
        LEFT JOIN invoices i ON date_trunc('month', i.invoice_date) = m.month
                            AND i.currency = %s
                            AND i.duplicate_of_invoice_id IS NULL
                            AND i.status IN ('pending_approval', 'discrepancy', 'approved')
        GROUP BY m.month ORDER BY m.month
        """,
        (months, currency.upper()),
    )


@router.get("/cycle-time")
def cycle_time(current_user: dict = Depends(oversight)):
    """Hours from upload to submission and from submission to decision."""
    return _query(
        """
        WITH s AS (
            SELECT i.invoice_id, i.created_at AS uploaded,
                   (SELECT MIN(checked_at) FROM invoice_checks c WHERE c.invoice_id = i.invoice_id) AS submitted,
                   (SELECT MIN(decided_at) FROM invoice_approvals a WHERE a.invoice_id = i.invoice_id) AS decided
            FROM invoices i
        )
        SELECT
          COUNT(*) FILTER (WHERE decided IS NOT NULL) AS decided_invoices,
          ROUND(AVG(EXTRACT(EPOCH FROM submitted - uploaded) / 3600)::numeric, 1) AS avg_upload_to_submit_h,
          ROUND(AVG(EXTRACT(EPOCH FROM decided - submitted) / 3600)::numeric, 1) AS avg_submit_to_decision_h,
          ROUND((PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY EXTRACT(EPOCH FROM decided - uploaded) / 3600))::numeric, 1)
              AS median_upload_to_decision_h
        FROM s
        """,
        one=True,
    )


@router.get("/exceptions")
def exceptions(current_user: dict = Depends(oversight)):
    """Which controls fail or warn most (deterministic checks only)."""
    return _query(
        """
        SELECT check_type,
               COUNT(*) FILTER (WHERE result = 'fail')    AS fail,
               COUNT(*) FILTER (WHERE result = 'warning') AS warning,
               COUNT(*) FILTER (WHERE result = 'pass')    AS pass,
               COUNT(DISTINCT invoice_id)                 AS invoices
        FROM invoice_checks
        WHERE source = 'rule'
        GROUP BY check_type
        ORDER BY COUNT(*) FILTER (WHERE result = 'fail') DESC, check_type
        """
    )


@router.get("/risk")
def risk_distribution(current_user: dict = Depends(oversight)):
    return _query(
        """
        SELECT COALESCE(risk_level, 'not scored') AS level, COUNT(*) AS invoices,
               ROUND(AVG(risk_score), 1) AS avg_score,
               COUNT(*) FILTER (WHERE status = 'approved') AS approved,
               COUNT(*) FILTER (WHERE status = 'rejected') AS rejected
        FROM invoices
        WHERE status IN ('pending_approval', 'discrepancy', 'approved', 'rejected')
        GROUP BY 1
        ORDER BY CASE COALESCE(risk_level, 'not scored') WHEN 'high' THEN 1 WHEN 'medium' THEN 2 WHEN 'low' THEN 3 ELSE 4 END
        """
    )


@router.get("/aging")
def payables_aging(current_user: dict = Depends(oversight)):
    """Approved, unpaid invoices by how far past their due date."""
    return _query(
        """
        WITH unpaid AS (
            SELECT i.currency, i.total_amount, CURRENT_DATE - i.due_date AS days
            FROM invoices i
            WHERE i.status = 'approved'
              AND NOT EXISTS (SELECT 1 FROM payments p WHERE p.invoice_id = i.invoice_id AND p.status = 'paid')
        )
        SELECT currency,
               CASE WHEN days IS NULL THEN 'no due date'
                    WHEN days <= 0 THEN 'not yet due'
                    WHEN days <= 30 THEN '1-30 days'
                    WHEN days <= 60 THEN '31-60 days'
                    WHEN days <= 90 THEN '61-90 days'
                    ELSE '90+ days' END AS bucket,
               COUNT(*) AS invoices, SUM(total_amount) AS amount
        FROM unpaid
        GROUP BY 1, 2
        ORDER BY 1, MIN(COALESCE(days, -9999))
        """
    )


@router.get("/ai")
def ai_observability(days: int = Query(default=30, ge=1, le=365), current_user: dict = Depends(oversight)):
    """Runs, failures, latency, tokens and cost of every AI task; tool usage."""
    runs = _query(
        """
        SELECT run_type, provider, model_name,
               COUNT(*) AS runs,
               COUNT(*) FILTER (WHERE status = 'failed') AS failed,
               ROUND(AVG(duration_ms))::int AS avg_ms,
               (PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY duration_ms))::int AS p50_ms,
               (PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY duration_ms))::int AS p95_ms,
               SUM(llm_calls) AS llm_calls, SUM(tool_calls) AS tool_calls,
               SUM(prompt_tokens) AS prompt_tokens, SUM(completion_tokens) AS completion_tokens,
               SUM(cost_usd) AS cost_usd
        FROM agent_runs
        WHERE started_at >= now() - %s * interval '1 day'
        GROUP BY run_type, provider, model_name
        ORDER BY runs DESC
        """,
        (days,),
    )
    steps = _query(
        """
        SELECT step_type, name,
               COUNT(*) AS calls,
               COUNT(*) FILTER (WHERE status <> 'success') AS failed,
               ROUND(AVG(latency_ms))::int AS avg_ms
        FROM agent_steps
        WHERE created_at >= now() - %s * interval '1 day'
        GROUP BY step_type, name
        ORDER BY calls DESC
        """,
        (days,),
    )
    daily = _query(
        """
        SELECT to_char(date_trunc('day', started_at), 'YYYY-MM-DD') AS day,
               COUNT(*) AS runs, COUNT(*) FILTER (WHERE status = 'failed') AS failed,
               SUM(prompt_tokens + completion_tokens) AS tokens, SUM(cost_usd) AS cost_usd
        FROM agent_runs
        WHERE started_at >= now() - %s * interval '1 day'
        GROUP BY 1 ORDER BY 1
        """,
        (days,),
    )
    briefings = _query(
        """
        SELECT COUNT(*) FILTER (WHERE briefing_source = 'ai') AS ai,
               COUNT(*) FILTER (WHERE briefing_source = 'rule') AS rule
        FROM risk_assessments WHERE created_at >= now() - %s * interval '1 day'
        """,
        (days,),
        one=True,
    )
    return {"days": days, "runs": runs, "steps": steps, "daily": daily, "briefings": briefings}


@router.get("/extraction-accuracy")
def extraction_accuracy(current_user: dict = Depends(oversight)):
    """Per field: how often the AI's value survived the clerk's review."""
    by_field = _query(
        """
        SELECT field_name, COUNT(*) AS invoices,
               COUNT(*) FILTER (WHERE matched) AS correct,
               ROUND(AVG(matched::int) * 100, 1) AS accuracy_pct
        FROM extraction_feedback
        GROUP BY field_name
        ORDER BY accuracy_pct, field_name
        """
    )
    by_source = _query(
        """
        SELECT COALESCE(text_source, 'unknown') AS text_source, COUNT(DISTINCT invoice_id) AS invoices,
               ROUND(AVG(matched::int) * 100, 1) AS accuracy_pct
        FROM extraction_feedback
        GROUP BY 1 ORDER BY 1
        """
    )
    corrected = _query(
        """
        SELECT field_name, ai_value, final_value, invoice_id, created_at
        FROM extraction_feedback WHERE NOT matched
        ORDER BY created_at DESC LIMIT 20
        """
    )
    return {"by_field": by_field, "by_text_source": by_source, "recent_corrections": corrected}

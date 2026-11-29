"""
calculate_risk_score(): turns check results into a 0-100 score, a
low / medium / high level and the review tier the approver should apply.

Only deterministic ('rule') checks count; AI advisory checks never move
the score. Every point is traceable to a check in `factors`.
"""
from decimal import ROUND_HALF_UP, Decimal

from app.services.settings_store import get_setting
from agent.tools.rules import (
    CRITICAL_FLAGS,
    FAIL_POINTS,
    REVIEW_TIER,
    RULES_VERSION,
    WARNING_FACTOR,
)


def calculate_risk_score(checks: list[dict]) -> dict:
    factors = []
    flags = set()
    for check in checks:
        if check.get("source", "rule") != "rule":
            continue
        flags.update(check.get("flags") or [])
        base = FAIL_POINTS.get(check["check_type"], 0)
        if check["result"] == "fail":
            points = base
        elif check["result"] == "warning":
            points = int((Decimal(base) * WARNING_FACTOR).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        else:
            continue
        if points:
            factors.append({
                "check_type": check["check_type"],
                "result": check["result"],
                "points": points,
                "reason": check["details"][:300],
            })

    factors.sort(key=lambda x: -x["points"])
    score = min(100, sum(f["points"] for f in factors))
    critical = sorted(flags & CRITICAL_FLAGS)

    medium_at, high_at = get_setting("risk_medium_at"), get_setting("risk_high_at")
    if critical or score >= high_at:
        level = "high"
    elif score >= medium_at:
        level = "medium"
    else:
        level = "low"

    if critical:
        score = max(score, high_at)
    return {
        "score": score,
        "level": level,
        "review_tier": REVIEW_TIER[level],
        "factors": factors,
        "critical_flags": critical,
        "rules_version": RULES_VERSION,
        "summary": _summary(level, score, factors, critical),
    }


def _summary(level: str, score: int, factors: list[dict], critical: list[str]) -> str:
    if not factors:
        return f"Low risk ({score}/100): all controls passed."
    top = "; ".join(f"{f['check_type'].replace('_', ' ')} {f['result']}" for f in factors[:3])
    text = f"{level.capitalize()} risk ({score}/100). Main factors: {top}."
    if critical:
        text += f" Critical: {', '.join(c.replace('_', ' ') for c in critical)}."
    return text

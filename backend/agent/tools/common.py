"""Shared helpers for the deterministic tools (no database, no LLM)."""
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher

from agent.tools.rules import ITEM_NAME_MATCH_RATIO

RESULT_ORDER = {"pass": 0, "warning": 1, "fail": 2}
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


@dataclass
class Check:
    """One control result, stored as a row of invoice_checks."""
    check_type: str
    result: str                    # pass | warning | fail
    details: str
    evidence: dict = field(default_factory=dict)
    flags: set = field(default_factory=set)   # e.g. {"bank_account_mismatch"}

    def as_dict(self) -> dict:
        return {
            "check_type": self.check_type,
            "result": self.result,
            "details": self.details[:2000],
            "evidence": self.evidence,
            "source": "rule",
            "flags": sorted(self.flags),
        }


class Findings:
    """Collects findings for one check and derives the overall result."""

    def __init__(self, check_type: str):
        self.check_type = check_type
        self.result = "pass"
        self.messages: list[str] = []
        self.evidence: dict = {}
        self.flags: set = set()

    def add(self, result: str, message: str, flag: str | None = None) -> None:
        if RESULT_ORDER[result] > RESULT_ORDER[self.result]:
            self.result = result
        if result != "pass":
            self.messages.append(message)
        if flag:
            self.flags.add(flag)

    def to_check(self, ok_message: str) -> Check:
        details = " ".join(self.messages) if self.messages else ok_message
        return Check(self.check_type, self.result, details, self.evidence, self.flags)


def dec(value) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def pct_change(new: Decimal, old: Decimal) -> Decimal | None:
    if old is None or new is None or old == 0:
        return None
    return ((new - old) / old * 100).quantize(Decimal("0.1"))


def fmt(value, places: int = 2) -> str:
    v = dec(value)
    if v is None:
        return "—"
    return f"{v:,.{places}f}" if places else f"{v.normalize():f}"


def fmt_qty(value) -> str:
    v = dec(value)
    return "—" if v is None else f"{v.normalize():f}"


def as_date(value) -> date | None:
    if value is None or isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


# ---------------- Text normalisation / similarity ----------------
def normalize_text(value: str | None) -> str:
    return _NON_ALNUM.sub(" ", (value or "").lower()).strip()


def normalize_item(name: str | None) -> str:
    """'Keyboards (USB)' -> 'keyboard usb': lowercase, alnum, crude singular."""
    words = []
    for word in normalize_text(name).split():
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        words.append(word)
    return " ".join(words)


def normalize_number(value: str | None) -> str:
    """Invoice/PO numbers: 'ABC/201-A' -> 'ABC201A'."""
    return re.sub(r"[^A-Za-z0-9]", "", value or "").upper()


def similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def match_items(left: list[dict], right: list[dict], name_key_left="item_name", name_key_right="item_name"):
    """
    Greedy best-match of two item lists by normalised name.

    Returns (pairs, unmatched_left, unmatched_right) where pairs is a list of
    (left_item, right_item, score). Each right item is used at most once.
    """
    candidates = []
    for i, l in enumerate(left):
        ln = normalize_item(l.get(name_key_left))
        for j, r in enumerate(right):
            score = similarity(ln, normalize_item(r.get(name_key_right)))
            if score >= ITEM_NAME_MATCH_RATIO:
                candidates.append((score, i, j))
    candidates.sort(reverse=True)
    used_l, used_r, pairs = set(), set(), []
    for score, i, j in candidates:
        if i in used_l or j in used_r:
            continue
        used_l.add(i)
        used_r.add(j)
        pairs.append((left[i], right[j], round(score, 2)))
    unmatched_l = [l for i, l in enumerate(left) if i not in used_l]
    unmatched_r = [r for j, r in enumerate(right) if j not in used_r]
    return pairs, unmatched_l, unmatched_r


def items_overlap(a: list[dict], b: list[dict]) -> float:
    """0..1 share of line items that match by name and quantity."""
    if not a or not b:
        return 0.0
    pairs, _, _ = match_items(a, b)
    same = sum(1 for x, y, _ in pairs if dec(x.get("quantity")) == dec(y.get("quantity")))
    return same / max(len(a), len(b))

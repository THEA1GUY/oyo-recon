"""Deterministic classification rules — the same input always gives the same label.

WHY THIS EXISTS
    Asking an LLM to classify every transaction is not reproducible: two runs over
    the identical statement classified NGN 996m of inflows differently, which moved
    the headline by tens of millions. An accountant cannot sign a figure that
    changes when you press the button twice. So classification is a lookup, not a
    judgement call, and the LLM moves up a level: it reviews the RULE TABLE (once),
    never the transactions (thousands of times). See `review_prompt()`.

DESIGN
    * Rules are DATA, not code. A new client is a new table, not a new release.
      Ship generic banking vocabulary; layer client-specific rules on top.
    * ORDERED, first match wins. Order is explicit because it carries meaning:
      "REV: NIPFEE-..." is a reversal, not a fee, so REV must be tested first.
    * MAGNITUDE GUARDS. A real trap we hit: "NIP" appears in both a NGN 16m salary
      transfer and a NGN 25 fee. Keyword alone mislabelled millions as bank
      charges. `max_abs` lets magnitude overrule the keyword.
    * UNKNOWNS STAY UNKNOWN. No rule match -> `other`, which lands in the findings
      tier for a human. We never guess a benign label to make the books look tidy.
"""
from __future__ import annotations

from . import policy

import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Optional

_ZERO = Decimal("0")

# A bank charge on a normal account is small. Anything far larger wearing a
# fee's words is a real payment, so magnitude overrules the keyword.
_FEE_CEILING = Decimal("100000")

# Generic banking vocabulary — deliberately NOT client-specific, so a new
# customer works out of the box. Order matters: most specific first.
DEFAULT_RULES: list[dict] = [
    # --- reversals first: their text often contains fee words too -----------
    {"id": "reversal", "any_prefix": ["REV", "RVSL"], "category": "reversal",
     "confidence": "high", "note": "failed/returned transfer credited back"},
    {"id": "reversal_word", "contains": ["REVERSAL", "RETURNED", "REFUND"],
     "category": "reversal", "confidence": "medium"},

    # --- explicit fee instruments ------------------------------------------
    {"id": "nip_fee", "any_prefix": ["NIPFEE", "NIPVAT", "NIPCHG"],
     "category": "bank_charge", "max_abs": _FEE_CEILING, "confidence": "high"},
    {"id": "commission", "any_prefix": ["COMM"], "category": "bank_charge",
     "max_abs": _FEE_CEILING, "confidence": "high"},
    {"id": "vat", "any_prefix": ["VAT"], "category": "bank_charge",
     "max_abs": _FEE_CEILING, "confidence": "high"},
    {"id": "levy", "contains": ["ELECTRONIC MONEY", "EMTL", "TRANSFER LEVY"],
     "category": "bank_charge", "max_abs": _FEE_CEILING, "confidence": "high"},
    {"id": "stamp_duty", "contains": ["STAMP DUTY"], "category": "bank_charge",
     "max_abs": _FEE_CEILING, "confidence": "high"},
    {"id": "sundry_charge", "contains": ["SMS ALERT", "CHARGES", "SERVICE CHARGE",
                                         "MAINTENANCE FEE", "ACCOUNT MAINT"],
     "category": "bank_charge", "max_abs": _FEE_CEILING, "confidence": "high"},

    # --- credits the books simply have to post ------------------------------
    {"id": "interest", "contains": ["INTEREST"], "category": "direct_credit",
     "confidence": "high", "note": "bank-paid interest; post it and move on"},
]

# Where a client's own rules live, layered ON TOP of the defaults.
RULES_FILENAME = "_rules.json"


# ---------------------------------------------------------------------------
# matching
# ---------------------------------------------------------------------------

def _norm(text: Optional[str]) -> str:
    return re.sub(r"\s+", " ", (text or "").upper()).strip()


def _rule_matches(rule: dict, text: str, amount: Decimal, side: str) -> bool:
    if rule.get("side") and rule["side"] != side:
        return False
    cap = rule.get("max_abs")
    if cap is not None and abs(amount) > Decimal(str(cap)):
        return False            # magnitude overrules the keyword
    floor = rule.get("min_abs")
    if floor is not None and abs(amount) < Decimal(str(floor)):
        return False
    if any(text.startswith(p.upper()) for p in rule.get("any_prefix", [])):
        return True
    if any(c.upper() in text for c in rule.get("contains", [])):
        return True
    pat = rule.get("regex")
    return bool(pat and re.search(pat, text))


def classify(narration: str, amount: Decimal, side: str = "BANK",
             rules: Optional[list[dict]] = None) -> dict:
    """Return {category, rule_id, confidence} for one line — deterministically.

    Falls through to `other` when nothing matches: an unrecognised line is a
    finding for a human, never a guess.
    """
    text = _norm(narration)
    for rule in (rules if rules is not None else DEFAULT_RULES):
        if _rule_matches(rule, text, amount, side):
            return {"category": rule["category"], "rule_id": rule["id"],
                    "confidence": rule.get("confidence", "high")}
    return {"category": "other", "rule_id": None, "confidence": "low"}


def load_rules(data_dir: Optional[Path] = None) -> list[dict]:
    """Defaults, plus any client rules found next to the data. Client rules are
    tried FIRST so a site can override generic behaviour without a code change."""
    if data_dir:
        p = Path(data_dir) / RULES_FILENAME
        if p.exists():
            try:
                custom = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(custom, list):
                    return custom + DEFAULT_RULES
            except Exception:       # a broken client file must not break a run
                pass
    return list(DEFAULT_RULES)


# ---------------------------------------------------------------------------
# health checks on the table itself
# ---------------------------------------------------------------------------

def detect_conflicts(samples: list[tuple[str, Decimal, str]],
                     rules: Optional[list[dict]] = None) -> list[dict]:
    """Find lines that more than one rule claims with DIFFERENT categories.

    First-match-wins hides these silently, which is how a table quietly rots.
    Surfacing them makes ordering bugs loud instead of invisible.
    """
    rules = rules if rules is not None else DEFAULT_RULES
    out = []
    for narration, amount, side in samples:
        text = _norm(narration)
        hits = [r for r in rules if _rule_matches(r, text, amount, side)]
        cats = {r["category"] for r in hits}
        if len(cats) > 1:
            out.append({"narration": narration[:70], "amount": str(amount),
                        "winner": hits[0]["id"], "winning_category": hits[0]["category"],
                        "also_matched": [{"id": r["id"], "category": r["category"]}
                                         for r in hits[1:]]})
    return out


def coverage(samples: list[tuple[str, Decimal, str]],
             rules: Optional[list[dict]] = None) -> dict:
    """How much of a real dataset the table actually explains, by count and value.
    Coverage is the honest measure of whether the table is good enough yet."""
    rules = rules if rules is not None else DEFAULT_RULES
    per_rule: dict[str, list] = {}
    unmatched_n, unmatched_v = 0, _ZERO
    for narration, amount, side in samples:
        res = classify(narration, amount, side, rules)
        if res["rule_id"] is None:
            unmatched_n += 1
            unmatched_v += abs(amount)
            continue
        slot = per_rule.setdefault(res["rule_id"], [0, _ZERO, res["category"], []])
        slot[0] += 1
        slot[1] += abs(amount)
        if len(slot[3]) < 5:                 # keep a few real examples per rule
            slot[3].append(narration[:70])
    total = len(samples)
    return {
        "total": total,
        "matched": total - unmatched_n,
        "unmatched": unmatched_n,
        "pct_matched": round(100.0 * (total - unmatched_n) / total, 1) if total else 0.0,
        "unmatched_value": str(unmatched_v),
        "by_rule": {k: {"count": v[0], "value": str(v[1]), "category": v[2],
                        "examples": v[3]} for k, v in per_rule.items()},
    }


# ---------------------------------------------------------------------------
# the AI reviews the TABLE — not the transactions
# ---------------------------------------------------------------------------

REVIEW_SYSTEM = (
    "You are a senior bank-reconciliation accountant auditing another accountant's "
    "CLASSIFICATION POLICY — not individual transactions.\n\n"
    "You are given each rule, the category it assigns, how many real lines it "
    "matched, their total value, and a few genuine example narrations.\n\n"
    "For each rule judge: is the category correct? Is the rule too BROAD (are any "
    "examples clearly something else)? Too NARROW? Is a magnitude guard missing — "
    "e.g. a fee rule catching amounts far too large to be a fee?\n"
    "Then look at the UNMATCHED examples: is there a pattern that deserves a NEW "
    "rule?\n\n"
    "You are proposing edits for a human to accept or reject. Be conservative: "
    "recommend a benign category ONLY on clear evidence. Anything genuinely "
    "ambiguous should stay unclassified so a human reviews it.\n\n"
    'Return JSON: {"verdicts": [{"rule_id": str, "ok": bool, "problem": str, '
    '"suggested_change": str}], "new_rules": [{"pattern": str, "category": str, '
    '"why": str}], "summary": str}'
)


def review_prompt(cov: dict, unmatched_examples: list[str]) -> str:
    """Build the ONE payload the AI reviews. Cheap: a table, not a ledger."""
    return json.dumps({
        "rules": [{"rule_id": rid, "assigns": v["category"], "matched_lines": v["count"],
                   "total_value": v["value"], "examples": v["examples"]}
                  for rid, v in cov["by_rule"].items()],
        "coverage_pct": cov["pct_matched"],
        "unmatched_count": cov["unmatched"],
        "unmatched_value": cov["unmatched_value"],
        "unmatched_examples": unmatched_examples[:25],
    }, indent=1)


def review_rules(samples: list[tuple[str, Decimal, str]],
                 rules: Optional[list[dict]] = None) -> dict:
    """Ask the AI to audit the POLICY and propose edits a human can accept.

    This is the only place the LLM touches classification, and it happens once
    per table change — not once per run, and never per transaction. Its output
    is a proposal: nothing here changes a label until a human applies it. That
    is what keeps the numbers reproducible while still letting the AI improve
    the rules over time.

    Degrades to an empty proposal if the AI is unavailable — a reconciliation
    must never depend on the network.
    """
    from . import ai
    from .schemas import RuleReview

    rules = rules if rules is not None else DEFAULT_RULES
    cov = coverage(samples, rules)
    unmatched = [n for (n, a, s) in samples
                 if classify(n, a, s, rules)["rule_id"] is None]

    if not ai.ai_available():
        return {"ok": False, "reason": "no API key", "coverage": cov,
                "conflicts": detect_conflicts(samples, rules)}
    try:
        review = ai.call_structured(
            policy.preamble(policy.RULES) + REVIEW_SYSTEM,
            review_prompt(cov, unmatched), RuleReview,
            model=settings_accountant_model())
    except Exception as e:  # noqa: BLE001 — a failed audit must not break a run
        return {"ok": False, "reason": f"{type(e).__name__}: {e}",
                "coverage": cov, "conflicts": detect_conflicts(samples, rules)}
    if review is None:
        return {"ok": False, "reason": "no response", "coverage": cov,
                "conflicts": detect_conflicts(samples, rules)}

    return {
        "ok": True,
        "coverage": cov,
        "conflicts": detect_conflicts(samples, rules),
        "verdicts": [v.model_dump() for v in review.verdicts],
        "new_rules": [r.model_dump() for r in review.new_rules],
        "summary": review.summary,
        # Deliberately NOT applied. A human accepts or rejects; only then does
        # the table change, and only then do labels move.
        "applied": False,
    }


def settings_accountant_model() -> str:
    from .config import settings
    return settings.ai.accountant_model

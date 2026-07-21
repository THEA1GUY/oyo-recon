"""Itemised variance — every transaction standing between the bank and the books.

This is the target report's Section H at per-transaction granularity, for one
month at a time.

How it works, in order:
  1. Whatever the matching engine could NOT pair is, by definition, a reconciling
     item. Nothing that matched can cause a variance.
  2. Deterministic rules give each leftover a first reason tag (`reversal`,
     `bank_charge`, `timing`, ...). Code decides this, not the AI.
  3. The AI then REVIEWS that tagged list and may correct a wrong tag, and writes
     the plain-English root cause + action. It never sees or touches an amount.
  4. Code proves the arithmetic: opening gap + sum(items) + residual == closing
     gap. Any remainder is surfaced as an explicit residual, never hidden.

Sign convention (same as `breakdown.py`, gap = BANK minus CASHBOOK):
  * a BANK line of amount A contributes  +A  to the gap
  * a CASHBOOK row of amount A contributes -A to the gap
"""
from __future__ import annotations

from . import policy

import json
from datetime import date
from decimal import Decimal
from typing import Optional

from .config import settings
from .money import quantize
from .schemas import (CONFIRM_THRESHOLD, EXPLAINED_CATEGORIES, ReasonReview,
                     ReconcilingItem)

_ZERO = Decimal("0")

# Narration fragments that reliably identify a category. Cheap, exact, auditable.
#
# NOTE on "NIP": it is Nigeria's instant-payment rail, so it appears in the
# narration of every bulk SALARY TRANSFER as well as of the small fee charged on
# one. Matching bare "nip" therefore tags ₦16m payroll batches as bank charges.
# Only the explicit fee wording counts, and see `_FEE_CEILING` below.
_CHARGE_WORDS = ("comm", "vat", "emtl", "sms alert", "levy", "stamp duty",
                 "transfer fee", "nip fee", "charge")
_REVERSAL_WORDS = ("rev-", "rvsl", "reversal", "reversed", "returned", "refund",
                   "failed")

# A bank charge on this account is ₦25–₦5,000 (per-transfer COMM/VAT/EMTL/SMS).
# Anything an order of magnitude larger is a real payment wearing a fee's words,
# so magnitude overrules the keyword. Cheap guard against exactly the NIP trap.
_FEE_CEILING = Decimal("100000")

# How many items we're willing to send the AI for one month. The largest by
# absolute impact matter most; a 400-line tail of ₦50 charges does not.
_AI_REVIEW_CAP = 60


# ---------------------------------------------------------------------------
# Step 2 — deterministic tagging (code decides first)
# ---------------------------------------------------------------------------

def _tag_bank_line(ln, rules=None) -> str:
    """Label one bank line, deterministically.

    The rule table (rules.py) decides first — it is data, reproducible, and
    reviewable. Only when NO rule matches do we fall back to the parser's own
    flags and then to the sign of the amount. An unmatched line is deliberately
    left as a plain unrecorded credit/debit so it surfaces as a finding rather
    than being quietly given a benign label.
    """
    from .rules import classify

    verdict = classify(ln.narration or "", ln.amount, "BANK", rules)
    if verdict["rule_id"] is not None:
        return verdict["category"]

    # No rule matched — trust the parser's structural flags next.
    if ln.is_reversal:
        return "reversal"
    if ln.is_fee and abs(ln.amount) <= _FEE_CEILING:
        return "bank_charge"
    if ln.amount > _ZERO:
        return "unrecorded_credit"   # money arrived in the bank, books missed it
    if ln.amount < _ZERO:
        return "unrecorded_debit"    # money left the bank, books missed it
    return "other"


def _tag_cashbook_row(r, as_of: Optional[date], stale_days: int) -> str:
    """A cashbook row the bank never showed is normally a timing difference —
    it simply hasn't cleared yet. Past the stale window that excuse expires and
    it becomes something a human must explain."""
    if as_of and r.date:
        if (as_of - r.date).days > stale_days:
            return "other"
    return "timing"


def build_reconciling_items(bank_lines, cb_rows, match_result,
                            as_of: Optional[date] = None,
                            rules: Optional[list] = None) -> list[ReconcilingItem]:
    """Every unmatched line on both sides, signed by its effect on the gap.

    `rules` is the client's classification table (see rules.py); when omitted the
    generic banking defaults apply."""
    stale_days = settings.match.stale_outstanding_days
    bank_by_idx = {ln.row_index: ln for ln in bank_lines}
    cb_by_idx = {r.row_index: r for r in cb_rows}
    items: list[ReconcilingItem] = []

    for idx in match_result.unmatched_bank:
        ln = bank_by_idx.get(idx)
        if ln is None:
            continue
        items.append(ReconcilingItem(
            ref=f"B{idx}", side="BANK",
            date=ln.date.isoformat() if ln.date else None,
            description=(ln.narration or "").strip()[:140],
            amount=quantize(ln.amount),            # +A: bank raises the gap
            category=_tag_bank_line(ln, rules),
        ))

    for idx in match_result.unmatched_cashbook:
        r = cb_by_idx.get(idx)
        if r is None:
            continue
        items.append(ReconcilingItem(
            ref=f"C{idx}", side="CASHBOOK",
            date=r.date.isoformat() if r.date else None,
            description=(r.description or "").strip()[:140],
            amount=quantize(-r.total),             # -A: books lower the gap
            category=_tag_cashbook_row(r, as_of, stale_days),
        ))

    return items


# ---------------------------------------------------------------------------
# Step 3 — the AI reviews the code's tags (and only the tags)
# ---------------------------------------------------------------------------

_REVIEW_SYSTEM = (
    "You are a senior bank-reconciliation accountant reviewing a junior's work.\n\n"
    "You are given transactions that could not be matched between the account "
    "holder's bank statement and their cashbook. Each already carries a "
    "`deterministic_tag` assigned by rule-based code.\n\n"
    "Your job, for EVERY item:\n"
    "  1. Decide whether the tag is correct. Correct it if it is wrong.\n"
    "  2. Write `root_cause` — one plain-English sentence on why this item is "
    "unreconciled.\n"
    "  3. Write `action` — the concrete step to clear it.\n"
    "  4. Set `changed` true only if you altered the tag.\n\n"
    "Categories fall into TWO tiers.\n"
    "ROUTINE (a legitimate reconciling item — the books just need to post or "
    "monitor it; NOT a problem): reversal (failed transfers credited back); "
    "bank_charge (fees, COMM, VAT, levy, SMS alerts); timing (a payment or "
    "receipt recorded on one side the other has not shown yet); direct_credit "
    "(interest, a direct deposit, or any clearly-identifiable credit the cashbook "
    "simply forgot to record); pass_through (large inflows that route through "
    "this account to OTHER sub-heads/departments, not this office's own receipt); "
    "opening_difference.\n"
    "FINDING (a genuine problem needing investigation): duplicate (the same "
    "payment recorded or paid twice); erroneous_payment (a wrong or excess "
    "payment); unrecorded_credit / unrecorded_debit (money in or out the cashbook "
    "missed that you CANNOT identify as one of the routine items above); or "
    "other. Only use these when you genuinely cannot place the item in a routine "
    "category — do NOT force a routine label to make the books look reconciled.\n\n"
    "For EACH item also return:\n"
    "  confidence: 'high' only when the narration clearly supports the category; "
    "'medium' if plausible; 'low' if you are guessing.\n"
    "  evidence: the exact words in the narration that justify your category "
    "(empty if none).\n"
    "Be honest with confidence — a low-confidence item is deliberately kept in "
    "the unreconciled variance rather than explained away. Do NOT reach for a "
    "benign category to make the books look reconciled. When unsure, say so.\n\n"
    "Some items may come with `research` — what the system established about an "
    "organisation named in the narration. Use it as EVIDENCE, not proof: it "
    "raises confidence and should be quoted in `evidence` when it settles an "
    "item. Where research and the transaction disagree, the TRANSACTION WINS — "
    "an entity the sources call a supplier, but whose money consistently flows "
    "IN, is acting as a payer here. Never let a research note override the "
    "direction or amount you can see.\n\n"
    "CRITICAL: never invent, restate, or alter an amount. Echo each `ref` back "
    "EXACTLY as given. Return one entry per input item.\n\n"
    'Return JSON: {"items": [{"ref": str, "category": str, "confidence": '
    '"high|medium|low", "evidence": str, "root_cause": str, "action": str, '
    '"changed": bool}]}'
)


def _research_for(items: list[ReconcilingItem]) -> dict:
    """Look up the unplaceable names behind these items. Best-effort: research
    is an aid to classification, never a precondition for it, so any failure
    leaves the AI working from the narrations alone."""
    from . import research
    if not research.research_available():
        return {}
    try:
        return research.research_unknowns(
            [{"description": i.description, "amount": float(i.amount)}
             for i in items],
            context=settings.client_context, country=settings.client_country)
    except Exception:  # noqa: BLE001
        return {}


def _match_finding(description: str, findings: dict) -> Optional[dict]:
    """The finding whose term appears in this narration, trimmed to what the
    classifier actually needs to decide."""
    up = (description or "").upper()
    for term, f in findings.items():
        if term in up:
            return {"entity": term, "entity_type": f.get("entity_type", ""),
                    "industry": f.get("industry", ""),
                    "means": f.get("implication", "")}
    return None


def ai_review_tags(items: list[ReconcilingItem], period: str) -> list[ReconcilingItem]:
    """Let the AI correct wrong tags and explain each item. Degrades silently to
    the deterministic tags if the AI is unavailable or its reply is unusable —
    a reconciliation must never fail because the network did."""
    from . import ai

    if not items or not ai.ai_available():
        return items

    # Send the biggest movers; the tail keeps its deterministic tag.
    ranked = sorted(items, key=lambda i: abs(i.amount), reverse=True)
    subset = ranked[:_AI_REVIEW_CAP]

    # Before judging, let the system look up names it cannot place. Which terms
    # are worth researching is decided from the data (recurrence and share of
    # value) under the policy in research.TOOL_POLICY — nothing is named here,
    # so this works the same for any client's documents.
    findings = _research_for(subset)

    payload = {
        "period": period,
        "items": [{"ref": i.ref, "side": i.side, "date": i.date,
                   "description": i.description, "amount": str(i.amount),
                   "deterministic_tag": i.category,
                   **({"research": _match_finding(i.description, findings)}
                      if _match_finding(i.description, findings) else {})}
                  for i in subset],
    }
    try:
        review = ai.call_structured(
            policy.preamble(policy.CLASSIFY) + _REVIEW_SYSTEM,
            json.dumps(payload, indent=1), ReasonReview,
            model=settings.ai.accountant_model,
        )
    except Exception:  # noqa: BLE001 — validation or API failure: keep code's tags
        return items
    if review is None:
        return items

    by_ref = {c.ref: c for c in review.items}
    for it in items:
        c = by_ref.get(it.ref)
        if c is None:
            continue
        it.category = c.category          # the AI may overrule the rule
        it.confidence = c.confidence
        it.evidence = c.evidence
        it.root_cause = c.root_cause
        it.action = c.action
        it.ai_reviewed = True
        # NOTE: `it.amount` is deliberately untouched. The AI never moves money.
    return items


# ---------------------------------------------------------------------------
# Step 4 — code decides what still needs a human, then proves the arithmetic
# ---------------------------------------------------------------------------

def finalize_items(items: list[ReconcilingItem]) -> list[ReconcilingItem]:
    """Flag explained items too large to accept on the AI's word alone.

    An item that benignly explains the gap but moves more than the confirmation
    threshold (e.g. a multi-million ICMA 'pass-through') is marked
    `needs_confirmation`. Until a human confirms it, `is_explained` treats it as
    unexplained — so a big AI call can never silently shrink the variance."""
    for it in items:
        if (it.category in EXPLAINED_CATEGORIES
                and abs(it.amount) >= CONFIRM_THRESHOLD
                and it.confirmed is None):
            it.needs_confirmation = True
    return items


def summarise_variance(items: list[ReconcilingItem],
                       residual: Decimal = _ZERO) -> dict:
    """Split the gap into what we can honestly explain and what we cannot.

        explained  + unreconciled_variance  == sum(items) + residual == the gap

    `unreconciled_variance` is the real finding: the money that fits no benign
    category, plus anything awaiting confirmation, plus the residual. It is the
    number the product reports — distinct from the raw bank-minus-cashbook gap.
    """
    explained = quantize(sum((i.amount for i in items if i.is_explained), _ZERO))
    unexplained = quantize(sum((i.amount for i in items if not i.is_explained), _ZERO))
    variance = quantize(unexplained + residual)

    groups: dict[str, dict] = {}
    for i in items:
        g = groups.setdefault(i.category, {"count": 0, "amount": _ZERO,
                                           "explained": i.category in EXPLAINED_CATEGORIES})
        g["count"] += 1
        g["amount"] = quantize(g["amount"] + i.amount)

    pending = [i for i in items if i.needs_confirmation and i.confirmed is None]
    return {
        "explained_total": explained,
        "unreconciled_variance": variance,
        "groups": {k: {"count": v["count"], "amount": str(v["amount"]),
                       "explained": v["explained"]} for k, v in groups.items()},
        "needs_confirmation_count": len(pending),
        "needs_confirmation_total": str(quantize(sum((i.amount for i in pending), _ZERO))),
    }


# ---------------------------------------------------------------------------
# Step 4 — code proves the arithmetic
# ---------------------------------------------------------------------------

def prove_variance(items: list[ReconcilingItem], opening_gap: Decimal,
                   closing_gap: Decimal) -> Decimal:
    """Return the residual: the part of the gap the itemised list does NOT explain.

        opening_gap + sum(items) + residual == closing_gap

    A non-zero residual is normally the difference inside near/grouped matches
    (pairs matched on date+narration but not exactly on amount). It is returned,
    surfaced, and never quietly absorbed.
    """
    total = quantize(sum((i.amount for i in items), _ZERO))
    return quantize(closing_gap - opening_gap - total)

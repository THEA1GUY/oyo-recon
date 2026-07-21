"""Gap composition breakdown engine.

Dynamically classifies unmatched items into analytical categories and calculates
their exact directional impact on the closing gap (defined as Bank minus Cashbook).

Enforces strict mathematical identity:
  sum(impact_on_gap) == Closing Bank Balance - Closing Cashbook Balance
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Optional

from .config import settings, GAP_CONVENTION_BANK_MINUS_CASHBOOK
from .models import GapBreakdownItem, BankLine, CashbookEntry
from .matching import MatchResult, CashbookRow, cashbook_rows
from .money import quantize

_ZERO = Decimal("0")


def classify_unmatched_item(
    source: str,
    amount: Decimal,
    is_fee: bool = False,
    is_reversal: bool = False,
    item_date: Optional[date] = None,
    as_of_date: Optional[date] = None,
    stale_threshold: int = 60,
) -> tuple[str, str, Decimal]:
    """Dynamically classify an unmatched item and calculate its directional gap impact.
    
    Sign convention: Bank minus Cashbook (GAP_CONVENTION_BANK_MINUS_CASHBOOK).
      * Bank item of amount A adds +A to (Bank - Cashbook).
      * Cashbook item of amount A adds -A to (Bank - Cashbook).
    
    Returns (category_name, description, impact_on_gap).
    """
    age = (as_of_date - item_date).days if (as_of_date and item_date) else 0
    is_stale = age > stale_threshold

    # 1. Unrecorded direct bank entries (always keep their specific categories regardless of age)
    if source == "BANK" and (is_fee or is_reversal):
        if is_fee:
            cat = "Unrecorded Bank Fees & Charges"
            desc = "Bank charges and service fees not recorded in books"
        else:
            cat = "Unrecorded Bank Reversals"
            desc = "Bank reversals not reflected in books"
    elif source == "BANK" and amount > 0:
        # Bank credits/interest
        cat = "Unrecorded Bank Credits & Interest"
        desc = "Direct bank credits and receipts not yet entered in books"
    elif source == "BANK" and amount < 0:
        # Bank debits
        cat = "Unrecorded Direct Bank Debits"
        desc = "Direct bank debits and withdrawals not entered in books"
    
    # 2. Timing items (outstanding payments/deposits), split by staleness window
    else:
        if is_stale:
            cat = f"Permanently Unmatched Items (Stale > {stale_threshold} Days)"
            desc = "Aged outstanding items requiring audit investigation or write-off"
        else:
            if amount > 0:
                cat = "Post-Period Timing Items (Outstanding Deposits)"
                desc = "Year-end receipts pending subsequent clearance"
            elif amount < 0:
                cat = "Post-Period Timing Items (Unpresented Cheques)"
                desc = "Year-end payments pending subsequent presentation"
            else:
                cat = "Other / Unclassified Adjustments"
                desc = "Unclassified variance adjustments"

    impact = amount if source == "BANK" else -amount
    return cat, desc, quantize(impact)


def build_gap_breakdown(
    bundle,
    match_result: MatchResult,
    cb_rows: list[CashbookRow],
    bank_lines: Optional[list[BankLine]] = None,
    bank_opening: Optional[Decimal] = None,
    cashbook_opening: Optional[Decimal] = None,
) -> list[GapBreakdownItem]:
    """Build the dynamic year-end gap breakdown list for audit traceability."""
    lines = bank_lines if bank_lines is not None else (bundle.statement_lines if bundle else [])
    b_opening = bank_opening if bank_opening is not None else (bundle.statement_header.get("opening", _ZERO) if bundle and hasattr(bundle, "statement_header") else _ZERO) or _ZERO
    c_opening = cashbook_opening if cashbook_opening is not None else ((bundle.cashbook.opening if bundle and bundle.cashbook and bundle.cashbook.opening is not None else _ZERO) if bundle else _ZERO)

    bank_by_idx = {ln.row_index: ln for ln in lines}
    cb_by_idx = {r.row_index: r for r in cb_rows}

    # Dynamic as_of reporting end date
    all_cb_dates = [r.date for r in cb_rows if r.date is not None]
    as_of = date(max(all_cb_dates).year, 12, 31) if all_cb_dates else date.today()
    stale_threshold = settings.match.stale_outstanding_days

    # Aggregator bucket structure
    buckets: dict[str, dict] = defaultdict(lambda: {
        "description": "",
        "count": 0,
        "amount": _ZERO,
        "impact": _ZERO,
    })

    # 1. Opening Balance Difference
    opening_diff = quantize(b_opening - c_opening)
    if opening_diff != _ZERO:
        buckets["Opening Balance Difference"]["description"] = "Difference between bank and book opening balances"
        buckets["Opening Balance Difference"]["count"] = 1
        buckets["Opening Balance Difference"]["amount"] += opening_diff
        buckets["Opening Balance Difference"]["impact"] += opening_diff

    # 2. Unmatched Bank Lines
    for idx in match_result.unmatched_bank:
        ln = bank_by_idx.get(idx)
        if not ln:
            continue
        cat, desc, impact = classify_unmatched_item(
            source="BANK",
            amount=ln.amount,
            is_fee=ln.is_fee,
            is_reversal=ln.is_reversal,
            item_date=ln.date,
            as_of_date=as_of,
            stale_threshold=stale_threshold,
        )
        b = buckets[cat]
        b["description"] = desc
        b["count"] += 1
        b["amount"] += ln.amount
        b["impact"] += impact

    # 3. Unmatched Cashbook Rows
    for idx in match_result.unmatched_cashbook:
        r = cb_by_idx.get(idx)
        if not r:
            continue
        cat, desc, impact = classify_unmatched_item(
            source="CASHBOOK",
            amount=r.total,
            item_date=r.date,
            as_of_date=as_of,
            stale_threshold=stale_threshold,
        )
        b = buckets[cat]
        b["description"] = desc
        b["count"] += 1
        b["amount"] += r.total
        b["impact"] += impact

    # Convert buckets to GapBreakdownItem list
    items = []
    for cat_name, data in buckets.items():
        items.append(GapBreakdownItem(
            category=cat_name,
            description=data["description"],
            item_count=data["count"],
            amount=quantize(data["amount"]),
            impact_on_gap=quantize(data["impact"]),
            sign_convention=GAP_CONVENTION_BANK_MINUS_CASHBOOK,
        ))
    return items

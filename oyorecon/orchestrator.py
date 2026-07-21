"""Orchestrator — coordinates the constellation architecture.

This is the "boss script" that replaces the old flat reconcile() call.
It runs the reconciliation in the correct order:

  1. Parse all data (reuse existing pipeline).
  2. Run the Context Agent (Big Picture scan — no flags, just learning).
  3. Loop through each month chronologically:
     a. Filter bank lines and cashbook entries for THAT month.
     b. Run the matching engine on that month's data.
     c. Compute the standard reconciliation statement (Parts 1–4).
     d. Track outstanding items to check against future months.
  4. Build the Year-End Summary.

KEY DESIGN RULE: Each month's report strictly shows the money that came in
and went out DURING that month. Carry-forwards are used to TRACK where a
missing item resolves, but they do NOT change a past month's reported numbers.
"""
from __future__ import annotations

import calendar
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Optional

from .config import settings
from .context import scan_context, BusinessContext
from .dates import period_key
from .matching import (
    CashbookRow, Match, MatchResult, cashbook_rows,
    match_anchored, match_batch, match_exact, match_grouped,
)
from .models import (
    BankLine, CashbookEntry, ExceptionRecord,
    MonthlyReconResult, MonthlyVarianceItem, YearEndSummary,
)
from .money import quantize

_ZERO = Decimal("0")


@dataclass
class OutstandingItem:
    """An unmatched item from a previous month, carried forward for tracking."""
    source: str          # "BANK" | "CASHBOOK"
    period_origin: str   # YYYY-MM it first appeared
    row_index: int
    amount: Decimal
    description: str
    date: Optional[date] = None


def _split_by_period(
    bank_lines: list[BankLine],
    cashbook_entries: list[CashbookEntry],
) -> dict[str, dict]:
    """Partition transactions into per-period buckets by their date.

    Returns {period: {"bank": [...], "cashbook": [...]}}
    """
    buckets: dict[str, dict] = defaultdict(lambda: {"bank": [], "cashbook": []})
    for ln in bank_lines:
        p = period_key(ln.date)
        if p:
            buckets[p]["bank"].append(ln)
    for entry in cashbook_entries:
        p = period_key(entry.date)
        if p:
            buckets[p]["cashbook"].append(entry)
    return dict(buckets)


def _reconcile_single_month(
    period: str,
    bank_lines: list[BankLine],
    cb_rows: list[CashbookRow],
    bank_opening: Decimal,
    cashbook_opening: Decimal,
    outstanding_pool: list[OutstandingItem],
    context: BusinessContext,
    ai_review: bool = False,
    anchors: Optional[list] = None,
) -> tuple[MonthlyReconResult, list[OutstandingItem]]:
    """Reconcile exactly one month and return (result, new_outstanding_pool).

    The matching engine runs on THIS month's data only.
    Outstanding items from prior months are checked against this month's bank
    to see if they've cleared — but they do NOT change this month's in/out totals.
    """
    result = MonthlyReconResult(period=period)

    # --- Part 1: Compute this month's raw numbers ---
    bank_credits = _ZERO
    bank_debits = _ZERO
    bank_fees = _ZERO
    for ln in bank_lines:
        if ln.amount > 0:
            bank_credits = quantize(bank_credits + ln.amount)
        elif ln.amount < 0:
            bank_debits = quantize(bank_debits + ln.amount)
        if ln.is_fee:
            bank_fees = quantize(bank_fees + abs(ln.amount))

    cashbook_credits = _ZERO
    cashbook_debits = _ZERO
    for r in cb_rows:
        if r.total > 0:
            cashbook_credits = quantize(cashbook_credits + r.total)
        elif r.total < 0:
            cashbook_debits = quantize(cashbook_debits + r.total)

    result.bank_opening = bank_opening
    result.bank_credits = bank_credits
    result.bank_debits = bank_debits
    result.bank_net = quantize(bank_credits + bank_debits)
    result.bank_closing = quantize(bank_opening + result.bank_net)

    result.cashbook_opening = cashbook_opening
    result.cashbook_credits = cashbook_credits
    result.cashbook_debits = cashbook_debits
    result.cashbook_net = quantize(cashbook_credits + cashbook_debits)
    result.cashbook_closing = quantize(cashbook_opening + result.cashbook_net)

    # --- Run the matching engine on this month's data ---
    if bank_lines and cb_rows:
        r1 = match_exact(bank_lines, cb_rows,
                         window=settings.match.exact_date_window_days)
        r2 = match_exact(bank_lines, cb_rows,
                         window=settings.match.outstanding_window_days, prior=r1)
        # Anchored: use supporting-file totals (this month's payroll/vendor
        # schedules) to tie a bank outflow to a cashbook outflow that differ only
        # by tax/fees/reserves. Strong external evidence, so it runs early.
        r_anc = match_anchored(
            bank_lines, cb_rows, anchors or [], prior=r2,
            rel_tol=Decimal(settings.match.anchor_rel_tolerance),
            tol_floor=Decimal(settings.match.anchor_tolerance_floor))
        r3 = match_grouped(bank_lines, cb_rows, prior=r_anc,
                           window=settings.match.outstanding_window_days)
        # Tier: the cashbook summarises what the bank itemises. Pair one summary
        # row against the N bank lines that compose it (payroll batches).
        r4 = match_batch(bank_lines, cb_rows, prior=r3,
                         window=settings.match.batch_date_window_days,
                         max_size=settings.match.batch_max_group_size,
                         max_candidates=settings.match.batch_max_candidates)
        # Last tier: aggregate. What no line-level method could pair may still
        # be the same event recorded at different granularity on each side.
        # Runs last so every stronger form of evidence gets first refusal.
        from .aggregate import match_aggregate
        match_result = match_aggregate(bank_lines, cb_rows, prior=r4)
    elif bank_lines:
        match_result = MatchResult(
            unmatched_bank=[ln.row_index for ln in bank_lines])
    elif cb_rows:
        match_result = MatchResult(
            unmatched_cashbook=[r.row_index for r in cb_rows])
    else:
        match_result = MatchResult()

    result.matched_count = len(match_result.matches)
    result.unmatched_bank_count = len(match_result.unmatched_bank)
    result.unmatched_cashbook_count = len(match_result.unmatched_cashbook)
    result.bank_line_count = len(bank_lines)
    result.cashbook_line_count = len(cb_rows)
    # Match rate: of every line on both sides, what share found its pair.
    total_lines = result.bank_line_count + result.cashbook_line_count
    matched_lines = ((result.bank_line_count - result.unmatched_bank_count)
                     + (result.cashbook_line_count - result.unmatched_cashbook_count))
    result.match_rate = round(100.0 * matched_lines / total_lines, 1) if total_lines else 0.0

    # --- Identify adjustments from unmatched items ---
    bank_by_idx = {ln.row_index: ln for ln in bank_lines}
    cb_by_idx = {r.row_index: r for r in cb_rows}

    # Unrecorded bank credits: money in the bank but NOT matched to cashbook
    unrecorded_credits = _ZERO
    unrecorded_debits = _ZERO
    for idx in match_result.unmatched_bank:
        ln = bank_by_idx.get(idx)
        if ln is None:
            continue
        if ln.is_fee:
            # Bank charges not in cashbook
            unrecorded_debits = quantize(unrecorded_debits + abs(ln.amount))
        elif ln.amount > 0:
            unrecorded_credits = quantize(unrecorded_credits + ln.amount)

    # Outstanding cashbook items: in cashbook but NOT matched in bank
    outstanding_deposits_amt = _ZERO
    outstanding_payments_amt = _ZERO
    for idx in match_result.unmatched_cashbook:
        r = cb_by_idx.get(idx)
        if r is None:
            continue
        if r.total > 0:
            outstanding_deposits_amt = quantize(outstanding_deposits_amt + r.total)
        elif r.total < 0:
            outstanding_payments_amt = quantize(
                outstanding_payments_amt + abs(r.total))

    result.unrecorded_bank_credits = unrecorded_credits
    result.unrecorded_bank_debits = unrecorded_debits
    result.outstanding_deposits = outstanding_deposits_amt
    result.outstanding_payments = outstanding_payments_amt

    # Adjusted balances
    result.adjusted_bank_balance = quantize(
        result.bank_closing
        + outstanding_deposits_amt
        - outstanding_payments_amt
    )
    result.adjusted_cashbook_balance = quantize(
        result.cashbook_closing
        + unrecorded_credits
        - unrecorded_debits
    )

    # --- Part 2: Variance ---
    result.variance = quantize(
        result.adjusted_bank_balance - result.adjusted_cashbook_balance
    )

    # Status
    tolerance = Decimal("1.00")
    if not bank_lines:
        result.status = "NO_BANK"
    elif not cb_rows:
        result.status = "NO_CASHBOOK"
    elif abs(result.variance) <= tolerance:
        result.status = "TIES"
    else:
        result.status = "REVIEW"

    # --- Part 3: Build variance items (the "Why") ---
    if unrecorded_credits > 0:
        result.variance_items.append(MonthlyVarianceItem(
            group="A",
            description=f"Unrecorded credits in bank (not in cashbook)",
            amount=unrecorded_credits,
            root_cause="Bank received money that was not recorded in the cashbook",
            action_required="Post these credits to the cashbook",
        ))
    if unrecorded_debits > 0:
        result.variance_items.append(MonthlyVarianceItem(
            group="B",
            description=f"Bank charges not in cashbook",
            amount=-unrecorded_debits,
            root_cause="Bank deducted fees/charges not recorded in cashbook",
            action_required="Record bank charges in cashbook Bank Charges column",
        ))
    if outstanding_payments_amt > 0:
        result.variance_items.append(MonthlyVarianceItem(
            group="C",
            description=f"Outstanding cashbook payments (not yet cleared in bank)",
            amount=-outstanding_payments_amt,
            root_cause="Cashbook recorded payments that have not yet appeared in bank",
            action_required="Monitor bank in following month for clearance",
        ))
    if outstanding_deposits_amt > 0:
        result.variance_items.append(MonthlyVarianceItem(
            group="C",
            description=f"Outstanding cashbook deposits (not yet in bank)",
            amount=outstanding_deposits_amt,
            root_cause="Cashbook recorded receipts not yet seen in bank",
            action_required="Monitor bank in following month for clearance",
        ))

    # --- Part 4: Itemised variance + the reconciliation waterfall -------------
    # Every unmatched line is tagged by rule, reviewed by the AI, then split into
    # what benignly explains the gap vs the genuine UNRECONCILED VARIANCE. The
    # raw bank-minus-cashbook difference and the unreconciled variance are two
    # different numbers, and this is where they part ways. See itemise.py.
    from .itemise import (ai_review_tags, build_reconciling_items,
                          finalize_items, prove_variance, summarise_variance)

    _y, _m = (int(x) for x in period.split("-"))
    _month_end = date(_y, _m, calendar.monthrange(_y, _m)[1])

    items = build_reconciling_items(bank_lines, cb_rows, match_result,
                                    as_of=_month_end)
    if ai_review and items:
        items = ai_review_tags(items, period)
    items = finalize_items(items)   # flag big explained items for confirmation

    opening_gap = quantize(bank_opening - cashbook_opening)
    closing_gap = quantize(result.bank_closing - result.cashbook_closing)
    result.difference = closing_gap                       # raw gap (bank − cashbook)
    result.variance_residual = prove_variance(items, opening_gap, closing_gap)

    # The opening gap is carried from prior months (shown as its own line), so
    # only this month's own residual joins the unexplained total here.
    summary = summarise_variance(items, result.variance_residual)
    result.explained_total = summary["explained_total"]
    result.unreconciled_variance = summary["unreconciled_variance"]
    result.reconciling_groups = summary["groups"]
    result.needs_confirmation_count = summary["needs_confirmation_count"]
    result.reconciling_items = [i.model_dump(mode="json") for i in items]

    # --- Update the outstanding pool for next month ---
    new_outstanding: list[OutstandingItem] = []

    # Check if any items from previous outstanding pool cleared this month
    # (we don't alter the originating month's numbers, just note the clearance)
    still_outstanding: list[OutstandingItem] = []
    for item in outstanding_pool:
        # Simple check: is there an unmatched bank line this month with the
        # same amount that could be the clearance?
        cleared = False
        for idx in match_result.unmatched_bank:
            ln = bank_by_idx.get(idx)
            if ln and ln.amount == item.amount:
                cleared = True
                break
        if not cleared:
            still_outstanding.append(item)

    # Add this month's new unmatched items to the outstanding pool
    for idx in match_result.unmatched_bank:
        ln = bank_by_idx.get(idx)
        if ln and not ln.is_fee and abs(ln.amount) > Decimal("10000"):
            new_outstanding.append(OutstandingItem(
                source="BANK", period_origin=period,
                row_index=idx, amount=ln.amount,
                description=ln.narration[:50], date=ln.date,
            ))
    for idx in match_result.unmatched_cashbook:
        r = cb_by_idx.get(idx)
        if r and abs(r.total) > Decimal("10000"):
            new_outstanding.append(OutstandingItem(
                source="CASHBOOK", period_origin=period,
                row_index=idx, amount=r.total,
                description=r.description[:50], date=r.date,
            ))

    combined_outstanding = still_outstanding + new_outstanding

    return result, combined_outstanding


_MONTH_WORDS = {
    "january": "01", "february": "02", "march": "03", "april": "04",
    "may": "05", "june": "06", "july": "07", "august": "08",
    "september": "09", "sept": "09", "october": "10", "november": "11",
    "december": "12",
}


def _period_from_name(name: str) -> Optional[str]:
    """Best-effort YYYY-MM from a free-text name (e.g. a filename). Generic:
    looks for a 4-digit year and an English month word. Returns None if unsure."""
    import re
    low = name.lower()
    ym = re.search(r"(20\d{2})", low)
    mo = next((v for k, v in sorted(_MONTH_WORDS.items(), key=lambda kv: -len(kv[0]))
               if k in low), None)
    return f"{ym.group(1)}-{mo}" if (ym and mo) else None


def _anchors_by_period(adhoc_tables) -> dict:
    """Group supporting-file totals by the month they belong to, so each month's
    matcher gets the right batch anchors.

    The period is whatever ingest already established (periods.resolve_period:
    the schedule's own dates, else the filename, else the transfer reference,
    else the AI reading the name). Resolved in ONE place so this cannot drift
    from what the completeness audit reports.
    """
    from .periods import resolve_period

    anchors: dict[str, list] = defaultdict(list)
    for t in adhoc_tables or []:
        if not (t.total and t.total > _ZERO):
            continue
        per = getattr(t, "period", None)
        if not per:
            # Ingest stamps this, but a table built by another path may not have
            # been through it. Resolving here keeps the money in the run.
            per, src = resolve_period(t)
            try:
                t.period, t.period_source = per, src
            except Exception:  # noqa: BLE001
                pass
        if per:
            anchors[per].append(t.total)
    return anchors


def unusable_schedules(adhoc_tables) -> list[dict]:
    """Schedules that cannot reach the reconciliation, and why.

    Surfaced so an unplaceable file becomes a stated finding rather than a
    silent omission. This is the completeness rule's teeth: the system is
    allowed to fail to use a document, but never allowed to hide that it did.
    """
    out = []
    for t in adhoc_tables or []:
        if not getattr(t, "period", None):
            out.append({
                "file": Path(getattr(t, "file", "") or "").name,
                "sheet": getattr(t, "sheet", ""),
                "entries": len(getattr(t, "entries", []) or []),
                "total": getattr(t, "total", _ZERO),
                "reason": "no month could be established — this schedule is "
                          "excluded from matching and its value is NOT "
                          "represented in the reconciliation",
            })
    return out


def run_orchestrated_reconciliation(
    bank_lines: list[BankLine],
    cashbook_entries: list[CashbookEntry],
    bank_opening_balance: Decimal = _ZERO,
    cashbook_opening_balance: Decimal = _ZERO,
    ai_review: bool = False,
    adhoc_tables: Optional[list] = None,
) -> YearEndSummary:
    """The main orchestrator entry point.

    Replaces the old flat reconcile() call. Processes data month-by-month
    in chronological order, building a complete YearEndSummary.

    `ai_review` lets the AI audit the deterministic reason-tags on each month's
    unmatched items (see itemise.py). Off by default so the pure-maths path
    never depends on the network. `adhoc_tables` are the supporting schedules;
    their totals anchor the batch matching.
    """
    # Step 1: Run the Context Agent (Big Picture scan)
    context = scan_context(bank_lines, cashbook_entries)
    anchors_by_period = _anchors_by_period(adhoc_tables)

    # Step 2: Partition data by period
    cb_rows_all = cashbook_rows(cashbook_entries) if cashbook_entries else []
    buckets = _split_by_period(bank_lines, cashbook_entries)

    # Build cashbook rows per period
    cb_entries_by_period: dict[str, list[CashbookEntry]] = defaultdict(list)
    for entry in cashbook_entries:
        p = period_key(entry.date)
        if p:
            cb_entries_by_period[p].append(entry)

    # Step 3: Process each period chronologically
    monthly_results: list[MonthlyReconResult] = []
    outstanding_pool: list[OutstandingItem] = []
    current_bank_opening = bank_opening_balance
    current_cashbook_opening = cashbook_opening_balance

    for period in sorted(context.all_periods):
        bucket = buckets.get(period, {"bank": [], "cashbook": []})

        # Build cashbook rows for this period only
        period_cb_entries = cb_entries_by_period.get(period, [])
        period_cb_rows = cashbook_rows(period_cb_entries) if period_cb_entries else []

        month_result, outstanding_pool = _reconcile_single_month(
            period=period,
            bank_lines=bucket["bank"],
            cb_rows=period_cb_rows,
            bank_opening=current_bank_opening,
            cashbook_opening=current_cashbook_opening,
            outstanding_pool=outstanding_pool,
            context=context,
            ai_review=ai_review,
            anchors=anchors_by_period.get(period, []),
        )

        monthly_results.append(month_result)

        # Carry forward the closing balances to the next month's opening
        current_bank_opening = month_result.bank_closing
        current_cashbook_opening = month_result.cashbook_closing

    # Step 4: Build Year-End Summary
    summary = YearEndSummary()
    if monthly_results:
        summary.period_from = monthly_results[0].period
        summary.period_to = monthly_results[-1].period

    summary.total_months = len(monthly_results)
    summary.months_that_tie = sum(
        1 for m in monthly_results if m.status == "TIES")
    summary.months_needing_review = sum(
        1 for m in monthly_results if m.status == "REVIEW")

    summary.total_bank_credits = quantize(
        sum((m.bank_credits for m in monthly_results), _ZERO))
    summary.total_bank_debits = quantize(
        sum((m.bank_debits for m in monthly_results), _ZERO))
    summary.total_cashbook_credits = quantize(
        sum((m.cashbook_credits for m in monthly_results), _ZERO))
    summary.total_cashbook_debits = quantize(
        sum((m.cashbook_debits for m in monthly_results), _ZERO))
    summary.total_variance = quantize(
        sum((m.variance for m in monthly_results), _ZERO))

    # Year headline: the raw difference is the closing gap; the unreconciled
    # variance is what none of the benign reconciling items could explain. The
    # opening gap (prior-year carry) is itself an explained reconciling item, so
    # it sits in `total_explained`, not in the variance.
    if monthly_results:
        summary.total_difference = quantize(monthly_results[-1].difference)
        summary.total_unreconciled_variance = quantize(
            sum((m.unreconciled_variance for m in monthly_results), _ZERO))
        summary.total_explained = quantize(
            summary.total_difference - summary.total_unreconciled_variance)
        summary.total_needs_confirmation = sum(
            m.needs_confirmation_count for m in monthly_results)

    # Year-wide match rate: matched lines over all lines, both sides.
    summary.total_lines = sum(
        m.bank_line_count + m.cashbook_line_count for m in monthly_results)
    summary.total_matched_lines = sum(
        (m.bank_line_count - m.unmatched_bank_count)
        + (m.cashbook_line_count - m.unmatched_cashbook_count)
        for m in monthly_results)
    summary.overall_match_rate = (
        round(100.0 * summary.total_matched_lines / summary.total_lines, 1)
        if summary.total_lines else 0.0)

    # Arithmetic consistency: opening gap + sum of movements = closing gap
    if monthly_results:
        opening_diff = quantize(
            monthly_results[0].bank_opening - monthly_results[0].cashbook_opening)
        closing_diff = quantize(
            monthly_results[-1].bank_closing - monthly_results[-1].cashbook_closing)
        movement_diff = quantize(
            sum((m.bank_net - m.cashbook_net for m in monthly_results), _ZERO))
        summary.arithmetic_consistent = (
            quantize(opening_diff + movement_diff) == closing_diff)

    from .matching import reconcile
    from .breakdown import build_gap_breakdown
    full_match_result = reconcile(bank_lines, cb_rows_all)
    summary.gap_breakdown = build_gap_breakdown(
        bundle=None,
        match_result=full_match_result,
        cb_rows=cb_rows_all,
        bank_lines=bank_lines,
        bank_opening=bank_opening_balance,
        cashbook_opening=cashbook_opening_balance,
    )

    summary.monthly_results = monthly_results
    return summary

"""Context Agent — the Big Picture Scanner (Branch A).

Scans the WHOLE year's data to learn the shape of the business BEFORE any
month-by-month processing begins.  This agent does NOT flag errors or raise
exceptions — it strictly observes and returns structured knowledge:

  * Recurring payment patterns (salary batches, funding receipts, vendors)
  * Volume / amount baselines per period
  * Bank-fee pattern (average monthly charges)

The monthly engine uses this knowledge to make smarter decisions (e.g. knowing
a salary batch is expected every month helps detect a missing one).
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional

from .dates import period_key
from .models import BankLine, CashbookEntry
from .money import quantize


_ZERO = Decimal("0")


@dataclass
class RecurringPattern:
    """A payment/receipt that appears across multiple months."""
    description: str       # normalized payee/narration
    typical_amount: Decimal
    periods_seen: list = field(default_factory=list)   # ["2025-01", "2025-02", ...]
    total_occurrences: int = 0
    side: str = "DEBIT"    # DEBIT | CREDIT


@dataclass
class PeriodBaseline:
    """Volume / amount summary for one period — learned from the whole dataset."""
    period: str
    bank_credit_total: Decimal = _ZERO
    bank_debit_total: Decimal = _ZERO
    bank_line_count: int = 0
    cashbook_credit_total: Decimal = _ZERO
    cashbook_debit_total: Decimal = _ZERO
    cashbook_entry_count: int = 0
    bank_fees_total: Decimal = _ZERO       # NIP fees, VAT, COMM, etc.


@dataclass
class BusinessContext:
    """Everything the Context Agent learned — passed to the monthly engine."""
    recurring_patterns: list = field(default_factory=list)   # [RecurringPattern]
    period_baselines: dict = field(default_factory=dict)      # period -> PeriodBaseline
    all_periods: list = field(default_factory=list)           # sorted list of YYYY-MM
    avg_monthly_fees: Decimal = _ZERO


def _normalize_narration(narration: str) -> str:
    """Crude normalization for grouping: uppercase, strip numbers and dates."""
    import re
    s = narration.upper().strip()
    # Remove dates, reference numbers, amounts
    s = re.sub(r"\d{2,4}[-/]\w{3,9}[-/]\d{2,4}", "", s)
    s = re.sub(r"\d{6,}", "", s)  # long number sequences
    s = re.sub(r"\s+", " ", s).strip()
    # Keep first 40 chars for grouping
    return s[:40]


def scan_context(
    bank_lines: list[BankLine],
    cashbook_entries: list[CashbookEntry],
) -> BusinessContext:
    """Run the Big Picture scan over the entire dataset.

    This is a pure observation pass — no mutations, no flags.
    """
    ctx = BusinessContext()

    # --- Build period baselines ---
    baselines: dict[str, PeriodBaseline] = {}
    for ln in bank_lines:
        p = period_key(ln.date)
        if p is None:
            continue
        if p not in baselines:
            baselines[p] = PeriodBaseline(period=p)
        bl = baselines[p]
        bl.bank_line_count += 1
        if ln.amount > 0:
            bl.bank_credit_total = quantize(bl.bank_credit_total + ln.amount)
        elif ln.amount < 0:
            bl.bank_debit_total = quantize(bl.bank_debit_total + ln.amount)
        if ln.is_fee:
            bl.bank_fees_total = quantize(bl.bank_fees_total + abs(ln.amount))

    for entry in cashbook_entries:
        p = period_key(entry.date)
        if p is None:
            continue
        if p not in baselines:
            baselines[p] = PeriodBaseline(period=p)
        bl = baselines[p]
        bl.cashbook_entry_count += 1
        if entry.amount > 0:
            bl.cashbook_credit_total = quantize(bl.cashbook_credit_total + entry.amount)
        elif entry.amount < 0:
            bl.cashbook_debit_total = quantize(bl.cashbook_debit_total + entry.amount)

    ctx.period_baselines = baselines
    ctx.all_periods = sorted(baselines.keys())

    # --- Detect recurring payment patterns ---
    # Group bank lines by normalized narration to find repeating items.
    groups: dict[str, list[tuple[str, Decimal]]] = defaultdict(list)
    for ln in bank_lines:
        if ln.is_fee or ln.amount == 0:
            continue
        p = period_key(ln.date)
        if p is None:
            continue
        key = _normalize_narration(ln.narration)
        if len(key) < 5:
            continue
        groups[key].append((p, ln.amount))

    for desc, occurrences in groups.items():
        # A pattern is "recurring" if it appears in 3+ distinct months
        periods_seen = sorted(set(occ[0] for occ in occurrences))
        if len(periods_seen) < 3:
            continue
        amounts = [occ[1] for occ in occurrences]
        avg_amount = quantize(sum(amounts, _ZERO) / len(amounts))
        side = "CREDIT" if avg_amount > 0 else "DEBIT"
        ctx.recurring_patterns.append(RecurringPattern(
            description=desc,
            typical_amount=avg_amount,
            periods_seen=periods_seen,
            total_occurrences=len(occurrences),
            side=side,
        ))

    # --- Average monthly bank fees ---
    total_fees = sum((bl.bank_fees_total for bl in baselines.values()), _ZERO)
    n_periods = len(baselines) or 1
    ctx.avg_monthly_fees = quantize(total_fees / n_periods)

    return ctx

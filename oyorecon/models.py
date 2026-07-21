"""Internal data records produced by the parsers.

Lightweight dataclasses (not DB rows, not API schemas) — just the clean,
normalized shape the rest of the system consumes. Money is always signed
Decimal in the canonical convention: positive = into the account, negative
= out of the account.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Optional


@dataclass
class BankLine:
    """One line from the bank statement (already normalized)."""
    row_index: int                 # order within the statement (for running-balance)
    page: int
    date: date
    tran_id: str                   # groups the 3-line FT / COMM / VAT together
    narration: str
    amount: Decimal                # signed: + in, - out
    running_balance: Optional[Decimal]
    is_fee: bool = False           # COMM / VAT / levy / SMS charge
    is_reversal: bool = False      # "REV ..." — money bouncing back

    @property
    def kind(self) -> str:
        if self.amount > 0:
            return "CREDIT"         # money into the account
        if self.amount < 0:
            return "DEBIT"          # money out
        return "ZERO"


@dataclass
class CashbookEntry:
    """One unpivoted cashbook movement: a single (row, category) cell."""
    row_index: int
    date: Optional[date]
    description: str
    category: str
    amount: Decimal                # signed: + in, - out
    sheet_ref: Optional[str] = None   # the "Excel sheet Number" link, if present
    row_total: Optional[Decimal] = None  # the row's TOTAL column (for checksum)


@dataclass
class AdhocEntry:
    """One staff row from an adhoc support file (WAGES or TO BANK)."""
    row_index: int
    name: str
    amount: Decimal                # NET for WAGES, AMOUNT for TO BANK
    gross: Optional[Decimal] = None
    paye: Optional[Decimal] = None
    bank: Optional[str] = None
    account_number: Optional[str] = None
    transfer_ref: Optional[str] = None
    station: Optional[str] = None


@dataclass
class ExceptionRecord:
    """One thing a human should look at. risk_score 0-100; attribution says
    whose fault it likely is (our system, the source records, or unknown)."""
    kind: str            # DUPLICATE|ANOMALY|REVERSAL|UNMATCHED|STALE_OUTSTANDING|...
    risk_score: int
    reason_code: str     # short plain-English why
    detail: str          # the specifics (amounts, dates, names)
    attribution: str = "UNKNOWN"   # SYSTEM | RECORD | UNKNOWN
    period: Optional[str] = None


@dataclass
class TieOutResult:
    """Outcome of a running-balance reconstruction check."""
    ok: bool
    checked: int
    mismatches: list = field(default_factory=list)  # (index, computed, stated, drift)
    computed_close: Optional[Decimal] = None
    stated_close: Optional[Decimal] = None


# ---------------------------------------------------------------------------
# Monthly reconciliation models (the constellation architecture)
# ---------------------------------------------------------------------------

@dataclass
class MonthlyVarianceItem:
    """One specific item explaining part of a month's variance."""
    group: str               # A | B | C | D  (see standard accounting framework)
    description: str
    amount: Decimal
    root_cause: str          # plain-English why this item exists
    action_required: str     # what the human needs to do


@dataclass
class MonthlyReconResult:
    """Complete reconciliation output for a single month.

    This is the core deliverable: one of these per period, each standing alone.
    The monthly breakdown strictly shows money in/out for THAT month only.
    """
    period: str                                     # YYYY-MM

    # Part 1 — Standard Reconciliation Statement
    bank_opening: Decimal = Decimal("0")
    bank_closing: Decimal = Decimal("0")
    bank_credits: Decimal = Decimal("0")            # total money IN per bank
    bank_debits: Decimal = Decimal("0")              # total money OUT per bank
    bank_net: Decimal = Decimal("0")

    cashbook_opening: Decimal = Decimal("0")
    cashbook_closing: Decimal = Decimal("0")
    cashbook_credits: Decimal = Decimal("0")         # total money IN per cashbook
    cashbook_debits: Decimal = Decimal("0")           # total money OUT per cashbook
    cashbook_net: Decimal = Decimal("0")

    # Adjustments
    outstanding_deposits: Decimal = Decimal("0")     # cashbook receipts not yet in bank
    outstanding_payments: Decimal = Decimal("0")     # cashbook payments not yet cleared
    unrecorded_bank_credits: Decimal = Decimal("0")  # bank credits missed by cashbook
    unrecorded_bank_debits: Decimal = Decimal("0")   # bank fees/charges missed by cashbook
    adjusted_bank_balance: Decimal = Decimal("0")
    adjusted_cashbook_balance: Decimal = Decimal("0")

    # Part 2 — Variance
    variance: Decimal = Decimal("0")

    # Part 3 — Itemised Breakdown (the "Why")
    variance_items: list = field(default_factory=list)    # [MonthlyVarianceItem]

    # Part 4 — Corrective Action Plan (AI-generated)
    narrative: str = ""          # AI-written explanation of what happened this month
    action_plan: list = field(default_factory=list)  # [{action, amount, root_cause}]

    # Matching stats for this month
    matched_count: int = 0
    unmatched_bank_count: int = 0
    unmatched_cashbook_count: int = 0
    bank_line_count: int = 0            # total bank lines this month
    cashbook_line_count: int = 0       # total cashbook rows this month
    match_rate: float = 0.0            # % of all lines (both sides) that matched

    # Part 5 — Itemised variance (every transaction causing the gap). Each entry
    # is a schemas.ReconcilingItem as a dict.
    reconciling_items: list = field(default_factory=list)
    variance_residual: Decimal = Decimal("0")  # remainder after itemising

    # Part 6 — The two numbers that must never be confused:
    difference: Decimal = Decimal("0")            # raw: bank closing − cashbook closing
    explained_total: Decimal = Decimal("0")       # benign reconciling items
    unreconciled_variance: Decimal = Decimal("0") # the real finding (unexplained + residual)
    reconciling_groups: dict = field(default_factory=dict)  # {category: {count, amount, explained}}
    needs_confirmation_count: int = 0             # big AI calls awaiting human sign-off

    # Exceptions detected in this month
    exceptions: list = field(default_factory=list)   # [ExceptionRecord]

    # Status
    status: str = "REVIEW"     # TIES | REVIEW | NO_BANK | NO_CASHBOOK

    def to_dict(self) -> dict:
        from dataclasses import asdict
        return asdict(self)


@dataclass
class GapBreakdownItem:
    """One dynamically classified category in the year-end closing gap composition breakdown."""
    category: str
    description: str
    item_count: int
    amount: Decimal             # Net signed amount of the items in this category
    impact_on_gap: Decimal      # Directional impact on (Bank - Cashbook) gap so items sum to closing gap
    sign_convention: str = "BANK_MINUS_CASHBOOK"


@dataclass
class YearEndSummary:
    """Aggregated health report across all months.

    Produced AFTER all monthly results are complete. Contains the master
    narrative, total variance, and the top corrective actions for the year.
    """
    period_from: str = ""
    period_to: str = ""
    total_bank_credits: Decimal = Decimal("0")
    total_bank_debits: Decimal = Decimal("0")
    total_cashbook_credits: Decimal = Decimal("0")
    total_cashbook_debits: Decimal = Decimal("0")
    total_variance: Decimal = Decimal("0")
    months_that_tie: int = 0
    months_needing_review: int = 0
    total_months: int = 0
    arithmetic_consistent: bool = False   # opening + movements = closing

    # Year-wide matching health
    total_matched_lines: int = 0
    total_lines: int = 0
    overall_match_rate: float = 0.0       # % of all lines matched across the year

    # Year-wide headline figures — the raw difference vs the real variance
    total_difference: Decimal = Decimal("0")            # bank − cashbook at close
    total_explained: Decimal = Decimal("0")             # benign reconciling items
    total_unreconciled_variance: Decimal = Decimal("0") # the money still to resolve
    total_needs_confirmation: int = 0                   # items awaiting human sign-off

    # Per-month results (the full detail)
    monthly_results: list = field(default_factory=list)  # [MonthlyReconResult]

    # Year-end gap breakdown (dynamic categorization summing to closing gap)
    gap_breakdown: list = field(default_factory=list)   # [GapBreakdownItem]

    # AI-generated year-end health narrative
    health_narrative: str = ""
    top_actions: list = field(default_factory=list)  # [{action, amount, priority}]

    def to_dict(self) -> dict:
        from dataclasses import asdict
        return asdict(self)


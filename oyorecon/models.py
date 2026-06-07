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

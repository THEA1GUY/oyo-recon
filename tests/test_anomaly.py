"""Anomaly layer tests — duplicates, reversals, risk scoring, real-data sanity."""
import glob
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

import pytest

from oyorecon.config import DATA_DIR
from oyorecon.models import BankLine, CashbookEntry
from oyorecon.anomaly import (
    detect_duplicate_cashbook_rows, detect_duplicate_payments,
    detect_implausible_dates, detect_reversals, _risk_from_amount,
)


def _b(idx, d, amt, narr="", fee=False, rev=False):
    return BankLine(idx, 0, d, f"T{idx}", narr, Decimal(amt), None,
                    is_fee=fee, is_reversal=rev)


@dataclass
class _Cash:
    entries: list = field(default_factory=list)


@dataclass
class _Bundle:
    statement_lines: list = field(default_factory=list)
    cashbook: object = None


def _e(idx, d, amt, desc="Office Running"):
    return CashbookEntry(idx, d, desc, "OFFICE", Decimal(amt))


def test_year_typo_with_bank_twin_flagged_as_record_problem():
    bundle = _Bundle(
        statement_lines=[_b(0, date(2025, 1, 5), "100.00"),
                         _b(1, date(2025, 8, 12), "-6144900.00", "FT OFFICE"),
                         _b(2, date(2025, 12, 20), "50.00")],
        cashbook=_Cash(entries=[_e(0, date(2024, 8, 12), "-6144900.00")]),
    )
    ex = detect_implausible_dates(bundle)
    assert len(ex) == 1
    assert ex[0].attribution == "RECORD"
    assert "year typo" in ex[0].reason_code
    assert "2025-08-12" in ex[0].detail            # points at the bank twin
    assert ex[0].period == "2025-08"


def test_out_of_period_date_without_twin_still_flagged():
    bundle = _Bundle(
        statement_lines=[_b(0, date(2025, 3, 1), "5.00")],
        cashbook=_Cash(entries=[_e(0, date(2024, 8, 1), "-7.00")]),
    )
    ex = detect_implausible_dates(bundle)
    assert len(ex) == 1
    assert "outside the statement period" in ex[0].detail
    assert ex[0].attribution == "RECORD"


def test_in_period_dates_not_flagged():
    bundle = _Bundle(
        statement_lines=[_b(0, date(2025, 1, 5), "100.00"),
                         _b(1, date(2025, 12, 20), "50.00")],
        # within the period, and one inside the ±31-day slack
        cashbook=_Cash(entries=[_e(0, date(2025, 6, 1), "-7.00"),
                                _e(1, date(2026, 1, 10), "-9.00")]),
    )
    assert detect_implausible_dates(bundle) == []


def test_risk_bands():
    assert _risk_from_amount(Decimal("6000000")) == 80
    assert _risk_from_amount(Decimal("50000")) == 25
    assert _risk_from_amount(Decimal("500")) == 10


def test_duplicate_payments_flagged():
    lines = [
        _b(0, date(2025, 4, 29), "-150000.00", "CIPAN RETREAT"),
        _b(1, date(2025, 4, 29), "-150000.00", "CIPAN RETREAT"),
        _b(2, date(2025, 4, 29), "-999.00", "tiny, below min"),
    ]
    ex = detect_duplicate_payments(lines)
    assert len(ex) == 1
    assert ex[0].kind == "DUPLICATE"
    assert "x2" in ex[0].detail


def test_reversal_multiplicity_flagged_but_tiny_ignored():
    big = [_b(i, date(2025, 1, 21), "6698000.00", "REV LEO-IMPERIAL", rev=True)
           for i in range(2)]
    tiny = [_b(10 + i, date(2025, 1, 5), "25.00", "REV NIPFEE", rev=True)
            for i in range(7)]
    ex = detect_reversals(big + tiny)
    kinds = [e for e in ex if "reversed 2x" in e.reason_code]
    assert kinds, "big repeated reversal should be flagged"
    # the ₦25-reversed-7x noise must NOT appear
    assert not any("25" in e.detail and "7 times" in e.detail for e in ex)


def test_big_reversal_no_original_flagged():
    lines = [_b(0, date(2025, 7, 1), "9464980.38", "REV NIPAMT bulk", rev=True)]
    ex = detect_reversals(lines)
    assert any("no matching original" in e.reason_code for e in ex)


def test_cashbook_duplicate_rows_flagged():
    from oyorecon.matching import cashbook_rows
    # Same amount + same payee within a few days (the planted (DUP) pattern:
    # posted on the 20th, re-posted on the 21st) -> DUPLICATE
    ents = [
        CashbookEntry(0, date(2025, 1, 20), "Maintenance - Sunrise Repairs", "MAINTENANCE", Decimal("-77000.00")),
        CashbookEntry(1, date(2025, 1, 21), "Maintenance - Sunrise Repairs (DUP)", "MAINTENANCE", Decimal("-77000.00")),
    ]
    rows = cashbook_rows(ents)
    ex = detect_duplicate_cashbook_rows(rows, min_amount=Decimal("10000"))
    assert len(ex) == 1
    assert ex[0].kind == "DUPLICATE" and ex[0].attribution == "RECORD"
    assert "identical cashbook postings" in ex[0].reason_code
    assert ex[0].period == "2025-01"


def test_cashbook_duplicate_not_flagged_when_legitimately_far_apart():
    from oyorecon.matching import cashbook_rows
    # Same amount + payee two months apart = the same recurring vendor, not a
    # double posting.
    ents = [
        CashbookEntry(0, date(2025, 1, 20), "Maintenance - Sunrise Repairs", "MAINTENANCE", Decimal("-77000.00")),
        CashbookEntry(1, date(2025, 3, 21), "Maintenance - Sunrise Repairs", "MAINTENANCE", Decimal("-77000.00")),
    ]
    rows = cashbook_rows(ents)
    ex = detect_duplicate_cashbook_rows(rows, min_amount=Decimal("10000"))
    assert ex == []


_has = bool(glob.glob(str(DATA_DIR / "*.pdf")))
# The LEO-IMPERIAL headline is an OYO-specific finding; the synthetic set
# plants SUNRISE-equipment duplicates instead. Skip when synthetic is loaded.
from pathlib import Path
_is_synthetic = (DATA_DIR / "Bank Statement - Synthetic 2025.pdf").exists()


@pytest.mark.skipif(not _has or _is_synthetic, reason="no real sample data (synthetic set loaded)")
def test_real_data_finds_leo_imperial():
    from oyorecon.pipeline import ingest
    from oyorecon.matching import cashbook_rows, reconcile
    from oyorecon.anomaly import run_all
    b = ingest(DATA_DIR)
    rows = cashbook_rows(b.cashbook.entries)
    res = reconcile(b.statement_lines, rows)
    ex = run_all(b, res, rows, as_of=date(2025, 12, 31))
    assert ex and ex[0].risk_score >= 80          # something serious at the top
    blob = " ".join(e.detail for e in ex)
    assert "LEO" in blob.upper()                    # the headline finding surfaces
    assert len(ex) < 400                            # noise stays controlled

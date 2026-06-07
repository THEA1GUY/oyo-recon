"""Anomaly layer tests — duplicates, reversals, risk scoring, real-data sanity."""
import glob
from datetime import date
from decimal import Decimal

import pytest

from oyorecon.config import DATA_DIR
from oyorecon.models import BankLine
from oyorecon.anomaly import (
    detect_duplicate_payments, detect_reversals, _risk_from_amount,
)


def _b(idx, d, amt, narr="", fee=False, rev=False):
    return BankLine(idx, 0, d, f"T{idx}", narr, Decimal(amt), None,
                    is_fee=fee, is_reversal=rev)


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


_has = bool(glob.glob(str(DATA_DIR / "*.pdf")))


@pytest.mark.skipif(not _has, reason="no sample data")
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

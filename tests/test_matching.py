"""Matching engine tests — Tier 1 exact + the partition invariant."""
import glob
from datetime import date
from decimal import Decimal

import pytest

from oyorecon.config import DATA_DIR
from oyorecon.dates import period_key
from oyorecon.models import BankLine, CashbookEntry
from oyorecon.matching import (
    cashbook_rows, check_partition, match_exact, match_grouped, reconcile,
)


def _bank(idx, d, amt, narr=""):
    return BankLine(idx, 0, d, f"T{idx}", narr, Decimal(amt), None)


# --- synthetic (precise) -----------------------------------------------------
def test_exact_match_and_partition():
    bank = [
        _bank(0, date(2025, 1, 10), "-557280.00"),   # matches row 0
        _bank(1, date(2025, 1, 15), "-3700000.00"),  # matches row 1
        _bank(2, date(2025, 1, 20), "-12345.00"),    # no match
    ]
    rows = [
        cashbook_rows([CashbookEntry(0, date(2025, 1, 10), "Pub", "Fund",
                                     Decimal("-557280.00"), row_total=Decimal("-557280.00"))])[0],
        cashbook_rows([CashbookEntry(1, date(2025, 1, 14), "Data", "DATA",
                                     Decimal("-3700000.00"), row_total=Decimal("-3700000.00"))])[0],
    ]
    res = match_exact(bank, rows)
    assert len(res.matches) == 2
    assert res.unmatched_bank == [2]
    assert res.unmatched_cashbook == []
    assert check_partition(res, bank, rows)


def test_amount_blocking_prevents_wrong_amount_match():
    bank = [_bank(0, date(2025, 1, 10), "-100.00")]
    rows = cashbook_rows([CashbookEntry(0, date(2025, 1, 10), "x", "c",
                                        Decimal("-200.00"), row_total=Decimal("-200.00"))])
    res = match_exact(bank, rows)
    assert res.matches == []
    assert res.unmatched_bank == [0] and res.unmatched_cashbook == [0]


def test_date_window_respected():
    bank = [_bank(0, date(2025, 2, 1), "-500.00")]   # 30 days after cashbook
    rows = cashbook_rows([CashbookEntry(0, date(2025, 1, 1), "x", "c",
                                        Decimal("-500.00"), row_total=Decimal("-500.00"))])
    assert match_exact(bank, rows, window=3).matches == []     # outside window
    assert len(match_exact(bank, rows, window=40).matches) == 1  # inside window


def test_grouped_n_cashbook_to_one_bank():
    bank = [_bank(0, date(2025, 1, 12), "15000.00", "TRF VALUE PAYMENT ALPHA")]
    ents = [
        CashbookEntry(0, date(2025, 1, 10), "Alpha receipt 1", "c", Decimal("5000.00"), row_total=Decimal("5000.00")),
        CashbookEntry(1, date(2025, 1, 11), "Alpha receipt 2", "c", Decimal("4000.00"), row_total=Decimal("4000.00")),
        CashbookEntry(2, date(2025, 1, 11), "Alpha receipt 3", "c", Decimal("6000.00"), row_total=Decimal("6000.00")),
    ]
    rows = cashbook_rows(ents)
    t1 = match_exact(bank, rows, window=5)
    t2 = match_grouped(bank, rows, t1, window=10, cap=8)
    assert t2.summary() == {"matches": 1, "unmatched_bank": 0, "unmatched_cashbook": 0}
    assert t2.matches[0].cardinality == "N:1"
    assert t2.matches[0].method == "GROUPED"
    assert t2.matches[0].score < Decimal("1.0")
    assert check_partition(t2, bank, rows)


def test_grouped_rejects_cross_month_amount_coincidence():
    # A March payment whose amount equals two unrelated rows from January and
    # April. Each leg is individually within 60 days of March (Jan 20 is 57
    # days back, Apr 5 is 18 days ahead), and they share a payee token — but
    # Jan→Apr is 75 days apart, so the GROUP span gate must refuse it.
    bank = [_bank(0, date(2025, 3, 18), "-193000.00", "FT IFO GAMMA VENDOR")]
    ents = [
        CashbookEntry(0, date(2025, 1, 20), "Gamma jan row", "c", Decimal("-77000.00"), row_total=Decimal("-77000.00")),
        CashbookEntry(1, date(2025, 4, 5), "Gamma apr row", "c", Decimal("-58000.00"), row_total=Decimal("-58000.00")),
        CashbookEntry(2, date(2025, 3, 1), "Gamma mar row", "c", Decimal("-58000.00"), row_total=Decimal("-58000.00")),
    ]
    rows = cashbook_rows(ents)
    t1 = match_exact(bank, rows, window=5)
    t2 = match_grouped(bank, rows, t1, window=60, cap=8)
    assert t2.summary() == {"matches": 0, "unmatched_bank": 1, "unmatched_cashbook": 3}


def test_grouped_without_payee_overlap_is_refused():
    # Same-month, but the cashbook rows name a different entity entirely. The
    # payee gate must refuse it too.
    bank = [_bank(0, date(2025, 1, 12), "15000.00", "TRF VALUE PAYMENT BETA")]
    ents = [
        CashbookEntry(0, date(2025, 1, 10), "Gamma receipt 1", "c", Decimal("5000.00"), row_total=Decimal("5000.00")),
        CashbookEntry(1, date(2025, 1, 11), "Gamma receipt 2", "c", Decimal("4000.00"), row_total=Decimal("4000.00")),
        CashbookEntry(2, date(2025, 1, 11), "Gamma receipt 3", "c", Decimal("6000.00"), row_total=Decimal("6000.00")),
    ]
    rows = cashbook_rows(ents)
    t1 = match_exact(bank, rows, window=5)
    t2 = match_grouped(bank, rows, t1, window=10, cap=8)
    assert t2.summary() == {"matches": 0, "unmatched_bank": 1, "unmatched_cashbook": 3}


def test_carry_forward_across_month_boundary():
    # cheque written 28 Jan, clears 3 Feb (6 days) — tight window misses, wide catches
    bank = [_bank(0, date(2025, 2, 3), "-90000.00", "cheque cleared")]
    rows = cashbook_rows([CashbookEntry(0, date(2025, 1, 28), "cheque", "Fund",
                                        Decimal("-90000.00"), row_total=Decimal("-90000.00"))])
    assert match_exact(bank, rows, window=3).matches == []   # same-period pass misses
    res = reconcile(bank, rows)                               # full reconcile catches it
    assert len(res.matches) == 1
    assert check_partition(res, bank, rows)


# --- real data ---------------------------------------------------------------
from pathlib import Path
_has = bool(glob.glob(str(DATA_DIR / "*.pdf")))
_is_synthetic = (DATA_DIR / "Bank Statement - Synthetic 2025.pdf").exists()


@pytest.mark.skipif(not _has or _is_synthetic, reason="no real sample data (synthetic set loaded)")
def test_real_january_partition_and_known_match():
    from oyorecon.pipeline import ingest
    b = ingest(DATA_DIR)
    bank = [l for l in b.statement_lines if period_key(l.date) == "2025-01"]
    rows = [r for r in cashbook_rows(b.cashbook.entries)
            if r.date and period_key(r.date) == "2025-01"]
    res = match_exact(bank, rows)
    assert check_partition(res, bank, rows)
    assert len(res.matches) >= 5
    # the unambiguous Publication-in-Tribune payment must match
    amounts = {m.amount for m in res.matches}
    assert Decimal("-557280.00") in amounts


@pytest.mark.skipif(not _has or _is_synthetic, reason="no real sample data (synthetic set loaded)")
def test_real_full_reconcile_partition_holds():
    from oyorecon.pipeline import ingest
    b = ingest(DATA_DIR)
    rows = cashbook_rows(b.cashbook.entries)
    res = reconcile(b.statement_lines, rows)
    # the invariant must hold across the whole year, every line accounted for
    assert check_partition(res, b.statement_lines, rows)
    assert len(res.matches) >= 40

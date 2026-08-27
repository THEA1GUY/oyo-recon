"""Adhoc batch reconciliation tests — synthetic (precise) + real Jan smoke test."""
import glob
from datetime import date
from decimal import Decimal

import pytest

from oyorecon.config import DATA_DIR
from oyorecon.models import AdhocEntry, BankLine
from oyorecon.batch import _verdict, reconcile_batch, salary_cashbook_row, try_options


def test_salary_cashbook_row_finds_the_lump():
    from oyorecon.matching import CashbookRow
    from datetime import date
    rows = [
        CashbookRow(1, date(2025, 1, 5), "Office Running", "-5000"),
        CashbookRow(2, date(2025, 1, 6), "Adhoc staff January 2025 Allowance", "-58973.34"),
        CashbookRow(3, date(2025, 1, 7), "Bank Charges", "-500"),
    ]
    assert salary_cashbook_row(rows, "2025-01").row_index == 2


def test_salary_cashbook_row_ignores_other_months_and_credits():
    from oyorecon.matching import CashbookRow
    from datetime import date
    rows = [
        CashbookRow(1, date(2025, 2, 5), "Adhoc staff Feb Allowance", "-30000"),
        CashbookRow(2, date(2025, 1, 6), "Salary refund received", "5000"),
    ]
    assert salary_cashbook_row(rows, "2025-01") is None


class TestVerdict:
    """The verdict must say whether the money was found in the bank — the old
    "ties out" flag was true by construction and hid missing payrolls."""

    def test_exact_bulk_match(self):
        code, text = _verdict(Decimal("0"), 4, 534)
        assert code == "EXACT" and "exactly" in text

    def test_near_bulk_match(self):
        code, text = _verdict(Decimal("50338.65"), 4, 534)
        assert code == "NEAR" and "50,338.65" in text

    def test_paid_individually(self):
        code, text = _verdict(None, 510, 534)
        assert code == "INDIVIDUAL" and "96%" in text  # 510/534 = 95.5 -> 96%

    def test_not_found_is_loud(self):
        # Nov/Dec case: no bulk transfer, almost no individual matches
        code, text = _verdict(None, 4, 534)
        assert code == "NOT_FOUND" and "another account" in text


def _bank(idx, d, amt, narr):
    return BankLine(idx, 0, d, f"T{idx}", narr, Decimal(amt), None)


def _staff(name, amt):
    return AdhocEntry(0, name, Decimal(amt))


def test_matched_and_failures_tie_out():
    support = [
        _staff("ADEBONA FASILAT ABIMBOLA", "29486.67"),
        _staff("OKOLOCHA CHIAMAKA", "29486.67"),
        _staff("MISSING PERSON", "29486.67"),       # not in bank -> failure
    ]
    bank = [
        _bank(0, date(2025, 1, 10), "-29486.67", "FT IFO ADEBONA FASILAT ABIMBOLA"),
        _bank(1, date(2025, 1, 10), "-29486.67", "FT IFO OKOLOCHA CHIAMAKA"),
        _bank(2, date(2025, 1, 10), "-50.00", "COMM - charge"),  # fee, ignored
    ]
    res = reconcile_batch("TO_BANK/Sheet1", support, bank)
    assert len(res.matched) == 2
    assert len(res.failures) == 1
    assert res.failures[0].name == "MISSING PERSON"
    # the core guarantee: paid + failed == support total, to the kobo
    assert res.ties_out
    assert res.matched_total == Decimal("58973.34")
    assert res.failures_total == Decimal("29486.67")


def test_exact_amount_required_not_just_name():
    support = [_staff("JOHN DOE", "100.00")]
    bank = [_bank(0, date(2025, 1, 1), "-200.00", "FT IFO JOHN DOE")]  # wrong amount
    res = reconcile_batch("x", support, bank)
    assert len(res.failures) == 1 and not res.matched   # name matches, amount doesn't


def test_one_bank_line_not_reused():
    support = [_staff("JOHN DOE", "100.00"), _staff("JOHN DOE", "100.00")]
    bank = [_bank(0, date(2025, 1, 1), "-100.00", "FT IFO JOHN DOE")]  # only one
    res = reconcile_batch("x", support, bank)
    assert len(res.matched) == 1 and len(res.failures) == 1   # not double-counted


_has = bool(glob.glob(str(DATA_DIR / "*.pdf")))
# The January kobo-exact TO BANK tie is an OYO-specific result; the synthetic
# set is a different business. Skip when synthetic is loaded.
from pathlib import Path
_is_synthetic = (DATA_DIR / "Bank Statement - Synthetic 2025.pdf").exists()


@pytest.mark.skipif(not _has or _is_synthetic, reason="no real sample data (synthetic set loaded)")
def test_real_january_try_options():
    from oyorecon.pipeline import ingest
    from oyorecon.dates import adhoc_period
    b = ingest(DATA_DIR)
    jan_tables = [t for t in b.adhoc_tables if adhoc_period(t.file) == "2025-01"]
    if not jan_tables:
        pytest.skip("no January adhoc data in data/ (real source files vary; "
                    "Jan's TO-BANK is the kobo-exact tie when present)")
    ev = try_options("2025-01", jan_tables, b.statement_lines)
    assert ev["options"]
    for opt in ev["options"]:
        assert opt["verdict"] and opt["verdict_code"]   # an honest verdict, always
    # the key real-data result: a TO BANK option ties to a bulk transfer near-exactly,
    # which is the evidence that answers "which figure is authoritative"
    tobank = [o for o in ev["options"] if "TO_BANK" in o["source"]]
    assert tobank
    best = min((Decimal(h["off_by"])
                for o in tobank for h in o["bulk_payment_candidates"]),
               default=Decimal("9e9"))
    assert best < Decimal("1.00")                    # matches a real bank line to the kobo
    assert "authoritative" in ev["question"]

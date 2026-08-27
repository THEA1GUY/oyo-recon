"""Cashbook parser tests against the REAL file (skipped if data absent).

Locks in the spike findings: the matrix unpivots, the right rows are dropped,
and the running balance ties out for at least 10 of the 12 monthly checkpoints
(the remaining 2-3 are genuine cashbook breaks, not parser bugs).
"""
import glob

import pytest

from oyorecon.config import DATA_DIR
from oyorecon.parsers.cashbook import parse_cashbook, verify_running_balance

# These lock in the REAL OYO file's shape. The synthetic Golden Harvest set
# (identified by its statement filename) has different categories, 40 staff,
# and a planted break instead of OYO's — the assertions here do not apply to
# it, and the suite should SKIP rather than fail red when the active dataset
# is swapped.
from pathlib import Path
_is_synthetic = (DATA_DIR / "Bank Statement - Synthetic 2025.pdf").exists()
_files = glob.glob(str(DATA_DIR / "*Cashbook*.xlsx"))
pytestmark = pytest.mark.skipif(
    _is_synthetic or not _files,
    reason="no real-data cashbook in data/ (synthetic set loaded, or absent)")


@pytest.fixture(scope="module")
def result():
    return parse_cashbook(_files[0])


def test_opening_found(result):
    assert result.opening is not None


def test_categories_detected(result):
    # expect the known OYO categories incl. the adhoc salary line
    assert any("Ad-hoc" in c or "Adhoc" in c for c in result.categories)
    assert len(result.categories) >= 5


def test_unpivot_produced_entries(result):
    assert len(result.entries) > 50


def test_summary_and_balance_rows_dropped(result):
    assert result.summary_rows >= 10   # the monthly date-in-desc rows
    assert result.balance_rows >= 10   # running subtotal rows


def test_running_balance_mostly_ties(result):
    tie = verify_running_balance(result)
    assert tie.checked >= 12
    ok_count = tie.checked - len(tie.mismatches)
    assert ok_count >= 10, f"only {ok_count}/{tie.checked} tied; mism {tie.mismatches}"


def test_checksum_catches_real_breaks_only(result):
    # after quantizing, float dust is gone; only genuine breaks remain (a handful)
    assert len(result.checksum_fails) <= 5


def test_subtotal_blocks_not_stored_as_transactions(result):
    """The audit found cumulative sub-total blocks (money cells, no date, no
    description) persisted as transactions and corrupting the running-balance
    flow. They must be classified and skipped."""
    assert result.subtotal_rows >= 2
    assert not any(e.date is None and not e.description for e in result.entries)


def test_residual_drift_is_the_books_own_break_only(result):
    # with sub-totals out of the flow, every remaining checkpoint mismatch is
    # the book's own constant ₦117,215.55 break (zero-TOTAL Bank Charges rows)
    # — a RECORD problem, not a parser artifact
    tie = verify_running_balance(result)
    drifts = {m[3] for m in tie.mismatches}
    assert drifts <= {"117215.55"}, f"unexpected drifts: {drifts}"

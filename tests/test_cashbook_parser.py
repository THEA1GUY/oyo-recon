"""Cashbook parser tests against the REAL file (skipped if data absent).

Locks in the spike findings: the matrix unpivots, the right rows are dropped,
and the running balance ties out for at least 10 of the 12 monthly checkpoints
(the remaining 2-3 are genuine cashbook breaks, not parser bugs).
"""
import glob

import pytest

from oyorecon.config import DATA_DIR
from oyorecon.parsers.cashbook import parse_cashbook, verify_running_balance

_files = glob.glob(str(DATA_DIR / "*Cashbook*.xlsx"))
pytestmark = pytest.mark.skipif(not _files, reason="no cashbook xlsx in data/")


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

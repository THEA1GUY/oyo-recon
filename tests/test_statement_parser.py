"""Statement parser tests against the REAL file (skipped if data not present).

These reproduce the spike findings as permanent guarantees: the parser must
capture every line and tie out to the bank's own balances to the kobo.
"""
import glob
from pathlib import Path

import pytest

from oyorecon.config import DATA_DIR
from oyorecon.parsers.statement import (
    _is_reversal, parse_statement, parse_statement_header,
    verify_running_balance, total,
)


class TestIsReversal:
    """REV must be a standalone token — the audit found "REVENUE SALARY ..."
    being flagged as a reversal, which hid September's exact salary match."""

    @pytest.mark.parametrize("narration", [
        "REV COMM ON NIP TRANSFER",
        "REV VAT ON COMM",
        "REV: FAILED TRANSFER",
        "REV- FT 12345",
        "rev charge back",
        "  REV TRF TO XYZ",
        "REVERSAL OF FT 99887",
    ])
    def test_real_reversals_flagged(self, narration):
        assert _is_reversal(narration)

    @pytest.mark.parametrize("narration", [
        "REVENUE SALARY BIR FA 114278",
        "REVENUE COLLECTION JAN",
        "REVIEWED PAYMENT",
        "REVD MOBILE LTD",
        "FT IFO BIRFA114284",
    ])
    def test_non_reversals_not_flagged(self, narration):
        assert not _is_reversal(narration)

_pdfs = glob.glob(str(DATA_DIR / "*.pdf"))
pytestmark = pytest.mark.skipif(not _pdfs, reason="no statement PDF in data/")


@pytest.fixture(scope="module")
def lines():
    return parse_statement(_pdfs[0])


@pytest.fixture(scope="module")
def header():
    return parse_statement_header(_pdfs[0])


@pytest.mark.skipif((DATA_DIR / "Bank Statement - Synthetic 2025.pdf").exists(),
                    reason="synthetic set loaded")
def test_parsed_some_lines(lines):
    assert len(lines) > 2000  # real statement has ~2,608


def test_running_balance_ties_out(lines, header):
    assert header["opening"] is not None
    result = verify_running_balance(lines, header["opening"])
    assert result.ok, f"{len(result.mismatches)} mismatches; first: {result.mismatches[:3]}"


def test_completeness_opening_plus_all_equals_closing(lines, header):
    computed = header["opening"] + total(lines)
    assert computed == header["closing"], f"computed {computed} vs stated {header['closing']}"

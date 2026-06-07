"""Statement parser tests against the REAL file (skipped if data not present).

These reproduce the spike findings as permanent guarantees: the parser must
capture every line and tie out to the bank's own balances to the kobo.
"""
import glob

import pytest

from oyorecon.config import DATA_DIR
from oyorecon.parsers.statement import (
    parse_statement, parse_statement_header, verify_running_balance, total,
)

_pdfs = glob.glob(str(DATA_DIR / "*.pdf"))
pytestmark = pytest.mark.skipif(not _pdfs, reason="no statement PDF in data/")


@pytest.fixture(scope="module")
def lines():
    return parse_statement(_pdfs[0])


@pytest.fixture(scope="module")
def header():
    return parse_statement_header(_pdfs[0])


def test_parsed_some_lines(lines):
    assert len(lines) > 2000  # real statement has ~2,608


def test_running_balance_ties_out(lines, header):
    assert header["opening"] is not None
    result = verify_running_balance(lines, header["opening"])
    assert result.ok, f"{len(result.mismatches)} mismatches; first: {result.mismatches[:3]}"


def test_completeness_opening_plus_all_equals_closing(lines, header):
    computed = header["opening"] + total(lines)
    assert computed == header["closing"], f"computed {computed} vs stated {header['closing']}"

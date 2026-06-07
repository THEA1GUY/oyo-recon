"""Adhoc support parser tests against the REAL files (skipped if absent)."""
import glob
from decimal import Decimal

import pytest

from oyorecon.config import DATA_DIR
from oyorecon.parsers.adhoc import parse_adhoc

_wages = glob.glob(str(DATA_DIR / "ADHOC JANUARY*WAGES.xlsx"))
_tobank = glob.glob(str(DATA_DIR / "ADHOC JANUARY*TO BANK.xlsx"))


@pytest.mark.skipif(not _wages, reason="no January WAGES file")
def test_wages_shape_and_integrity():
    tables = parse_adhoc(_wages[0])
    wages = [t for t in tables if t.shape == "WAGES"]
    assert wages, "expected a WAGES table"
    t = wages[0]
    assert t.integrity_ok is True, f"GROSS-PAYE!=NET: {t.notes}"
    assert len(t.entries) == 561            # individually-named staff only
    # Verified-correct NET total. Excludes THREE junk rows that fooled earlier
    # attempts: a nameless subtotal (₦13.76M), a "TOTAL" footer (₦2.59M), and a
    # "GRAND TOTAL" (₦16.35M). Spike said ₦49.1M; first parser said ₦32.8M; the
    # real individually-listed payroll is ₦16.41M.
    assert t.total == Decimal("16410275.07")
    # Guard: no single staff row should be subtotal-sized (catches future leaks).
    assert max(e.amount for e in t.entries) < Decimal("1000000")


@pytest.mark.skipif(not _tobank, reason="no January TO BANK file")
def test_tobank_table_found():
    tables = parse_adhoc(_tobank[0])
    assert tables, "expected at least one staff table"
    # every entry has a name and an amount
    t = tables[0]
    assert all(e.name and e.amount is not None for e in t.entries)
    assert len(t.entries) >= 400

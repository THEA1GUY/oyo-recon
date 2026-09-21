"""Adhoc support parser tests against the REAL files (skipped if absent)."""
import glob
from decimal import Decimal

import pytest

from oyorecon import ai as ai_mod
from oyorecon.config import DATA_DIR
from oyorecon.parsers.adhoc import (_has_content, _parse_sheet, _verify_colmap,
                                    _ColMap, parse_adhoc)

_wages = glob.glob(str(DATA_DIR / "ADHOC JANUARY*WAGES.xlsx"))
_tobank = glob.glob(str(DATA_DIR / "ADHOC JANUARY*TO BANK.xlsx"))

# The OYO-specific assertions (561 staff, ₦16.41M totals) apply only to the
# real set. The synthetic Golden Harvest set has 40 staff and different totals;
# these tests skip when it is loaded rather than failing red.
from pathlib import Path
_is_synthetic = (DATA_DIR / "Bank Statement - Synthetic 2025.pdf").exists()


@pytest.mark.skipif(_is_synthetic or not _wages, reason="synthetic set loaded, or no January WAGES file")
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


@pytest.mark.skipif(_is_synthetic or not _tobank, reason="synthetic set loaded, or no January TO BANK file")
def test_tobank_table_found():
    tables = parse_adhoc(_tobank[0])
    assert tables, "expected at least one staff table"
    # every entry has a name and an amount
    t = tables[0]
    assert all(e.name and e.amount is not None for e in t.entries)
    assert len(t.entries) >= 400


# ---- two side-by-side blocks, each with its own NAMES column (synthetic) ----

def test_two_names_blocks_pair_names_with_their_own_amounts():
    """The audit's Sept WAGE finding: a transfer-list block and the payroll
    block sit side by side, both headed NAMES. Names must come from the SAME
    block as the amounts being summed — not the first NAMES column found."""
    grid = [
        ["S/N", "NAMES", "AMOUNT", None,
         "NAMES", "GROSS SALARY", "PAYE", "NET ALL."],
        [1, "TRANSFER ONLY A", "100.00", None,
         "PAYROLL STAFF A", "150.00", "50.00", "100.00"],
        [2, "TRANSFER ONLY B", "200.00", None,
         "PAYROLL STAFF B", "250.00", "50.00", "200.00"],
        # in the payroll block but NOT the transfer list — the old pairing
        # silently dropped rows like this one
        [3, None, None, None,
         "PAYROLL STAFF C", "60.00", "10.00", "50.00"],
    ]
    t = _parse_sheet("sept_wages.xlsx", "Sheet1", grid)
    assert t is not None and t.shape == "WAGES"
    assert [e.name for e in t.entries] == [
        "PAYROLL STAFF A", "PAYROLL STAFF B", "PAYROLL STAFF C"]
    assert t.total == Decimal("350.00")          # all 3 payroll rows counted
    assert t.integrity_ok is True                # GROSS - PAYE == NET


# ---- AI-mapped column detection (synthetic; no API/data needed) ----

# A sheet whose headers OYO renamed so the exact-label matcher can't find them.
_RENAMED_GRID = [
    ["OYO STATE — ADHOC TRANSFERS"],                 # banner row, not the header
    ["Staff Full Name", "Naira Paid", "Posting"],    # renamed header row
    ["ADEBONA FASILAT ABIMBOLA", "29486.67", "Ibadan"],
    ["OKOLOCHA CHIAMAKA", "31200.00", "Oyo"],
    ["BELLO MUSA", "27500.50", "Ogbomoso"],
    ["LAWAL TAIWO", "40000.00", "Saki"],
    ["TOTAL", "128187.17", ""],                       # footer, must be skipped
]


def _fake_ai_map(grid_preview):
    # pretend the AI read the renamed headers correctly
    return {"header_row": 1,
            "columns": {"name": 0, "amount": 1, "net": None, "gross": None,
                        "paye": None, "bank": None, "account_number": None,
                        "transfer_ref": None, "station": 2}}


def test_ai_fallback_maps_renamed_columns(monkeypatch):
    # exact-label matching fails on these headers; AI fallback should kick in
    monkeypatch.setattr(ai_mod, "map_columns_ai", _fake_ai_map)
    t = _parse_sheet("renamed.xlsx", "Sheet1", _RENAMED_GRID)
    assert t is not None
    assert len(t.entries) == 4                        # TOTAL footer skipped
    assert t.total == Decimal("128187.17")
    assert "AI" in t.notes                            # flagged as AI-mapped
    assert t.entries[0].name == "ADEBONA FASILAT ABIMBOLA"


def test_ai_wrong_guess_is_rejected_by_verification(monkeypatch):
    # AI points 'name' at the amount column and 'amount' at the name column.
    def bad_map(grid_preview):
        return {"header_row": 1,
                "columns": {"name": 1, "amount": 0, "net": None, "gross": None,
                            "paye": None, "bank": None, "account_number": None,
                            "transfer_ref": None, "station": None}}
    monkeypatch.setattr(ai_mod, "map_columns_ai", bad_map)
    # verification should reject it (name col isn't text, amount col isn't money)
    t = _parse_sheet("renamed.xlsx", "Sheet1", _RENAMED_GRID)
    assert t is None


def test_verify_colmap_accepts_good_rejects_bad():
    good = _ColMap(header_row=1, name=0, amount=1, source="ai")
    bad = _ColMap(header_row=1, name=1, amount=0, source="ai")   # swapped
    assert _verify_colmap(_RENAMED_GRID, good) is True
    assert _verify_colmap(_RENAMED_GRID, bad) is False


def test_ai_not_called_when_headers_match(monkeypatch):
    # a normal sheet with the known 'NAMES' / 'AMOUNT' labels must NOT hit the AI
    def boom(grid_preview):
        raise AssertionError("AI should not be called when headers match")
    monkeypatch.setattr(ai_mod, "map_columns_ai", boom)
    grid = [
        ["NAMES", "AMOUNT"],
        ["ADEBONA FASILAT", "29486.67"],
        ["OKOLOCHA CHIAMAKA", "31200.00"],
        ["BELLO MUSA", "27500.50"],
    ]
    t = _parse_sheet("normal.xlsx", "Sheet1", grid)
    assert t is not None and len(t.entries) == 3


def test_ai_not_called_on_empty_sheet(monkeypatch):
    """16 of 17 AI fallback calls measured during a real ingest were spent on
    genuinely blank leftover Sheet2/Sheet3 tabs Excel creates by default -
    _has_content must catch these before _resolve_by_ai ever fires."""
    def boom(grid_preview):
        raise AssertionError("AI should not be called on an empty sheet")
    monkeypatch.setattr(ai_mod, "map_columns_ai", boom)
    empty_grid = [[None, None, None] for _ in range(12)]
    assert _has_content(empty_grid) is False
    t = _parse_sheet("blank.xlsx", "Sheet2", empty_grid)
    assert t is None


def test_has_content_true_for_real_data():
    assert _has_content([["NAMES", "AMOUNT"], ["A", "1"]]) is True

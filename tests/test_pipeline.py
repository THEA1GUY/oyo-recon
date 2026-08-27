"""Ingest robustness tests — the messy-folder realities from real OYO data.

Real OYO folders contain Excel '~$' lock files, support files that don't start
with 'ADHOC' (e.g. 'FEBRUARY, 2025 TO BANK.xlsx'), abbreviated month names
('SEPT'), and the occasional zero-byte / corrupt workbook. None of these may
crash ingest or be silently misread.
"""
from pathlib import Path

from oyorecon.dates import adhoc_period as _adhoc_period
from oyorecon.pipeline import _is_junk, classify, ingest


def test_classify_support_files_without_adhoc_prefix():
    # the file that was being dropped as 'unknown' before the fix
    assert classify("FEBRUARY, 2025 TO BANK.xlsx") == "adhoc"
    assert classify("ADHOC JULY 2025 WAGE.xlsx") == "adhoc"
    assert classify("Cashbook for Reconciliation.xlsx") == "cashbook"
    assert classify("stateteList.pdf") == "statement"
    assert classify("random notes.docx") == "unknown"


def test_excel_lock_files_are_junk():
    assert _is_junk("~$ADHOC JANUARY, 2025 WAGES.xlsx")
    assert _is_junk(".~lock.something")
    assert not _is_junk("ADHOC JANUARY, 2025 WAGES.xlsx")


def test_month_abbreviations_resolve():
    assert _adhoc_period("ADHOC SEPT 2025 TO BANK FAIL TRANSACTION.xlsx") == "2025-09"
    # full name must still win over the abbreviation substring
    assert _adhoc_period("ADHOC SEPTEMBER 2025 WAGE.xlsx") == "2025-09"
    assert _adhoc_period("FEBRUARY, 2025 TO BANK.xlsx") == "2025-02"
    assert _adhoc_period("no month here.xlsx") is None


def test_corrupt_file_does_not_crash_ingest(tmp_path):
    # a zero-byte 'workbook' named like a real support file (the real corruption)
    bad = tmp_path / "ADHOC APRIL, 2025 WAGES.xlsx"
    bad.write_bytes(b"\x00" * 64)
    # a junk lock file alongside it
    (tmp_path / "~$ADHOC APRIL, 2025 WAGES.xlsx").write_bytes(b"x")
    bundle = ingest(tmp_path)
    # didn't crash; the corrupt file is recorded, not silently dropped
    assert any(Path(e["file"]).name == "ADHOC APRIL, 2025 WAGES.xlsx"
               for e in bundle.read_errors)
    assert not bundle.adhoc_tables
    # the '~$' lock file was skipped entirely (not even an error)
    assert not any("~$" in Path(e["file"]).name for e in bundle.read_errors)


def test_ingest_stores_preflight(tmp_path):
    """ingest() runs the name-level pre-flight audit and stores it on the
    bundle, so the run gate and the UI can see duplicate/missing files."""
    # an empty folder: preflight should flag missing core files
    b = ingest(tmp_path)
    assert b.preflight is not None
    assert b.preflight["ok"] is False
    assert any(fl["kind"] == "MISSING_CORE" for fl in b.preflight["flags"])
    # a folder with a duplicate TO BANK month: preflight flags it as error
    d = tmp_path / "dup"
    d.mkdir()
    (d / "Bank Statement.pdf").touch()
    (d / "Cashbook.xlsx").touch()
    (d / "ADHOC NOV 2025 TO BANK.xlsx").touch()
    (d / "ADHOC NOVEMBER 2025 TO BANK.xlsx").touch()
    b2 = ingest(d)
    assert b2.preflight["ok"] is False
    kinds = {fl["kind"] for fl in b2.preflight["flags"]}
    assert "DUPLICATE_FILES" in kinds

"""Pre-flight file sanity audit — the name-level checks that run before any AI.

These are unit tests on SYNTHETIC folders (no real data, no parsers, no PDFs)
so they're fast and deterministic. The one thing they exercise against real
structure is the content probe, via small synthetic workbooks.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, ".")
from oyorecon.preflight import preflight_audit, _kind  # noqa: E402


def _mk(tmp_path: Path, names: list[str]) -> Path:
    """Create empty files (content doesn't matter for name-level checks)."""
    for n in names:
        (tmp_path / n).touch()
    return tmp_path


def test_kind_markers():
    assert _kind("ADHOC JAN 2025 TO BANK.xlsx") == "to_bank"
    assert _kind("ADHOC JAN 2025 WAGES.xlsx") == "wage"
    assert _kind("ADHOC SEPT 2025 TO BANK FAIL TRANSACTION.xlsx") == "to_bank"  # FAIL is a to_bank copy
    assert _kind("ADHOC APRIL 2025 MISSED.xlsx") == "fail"
    assert _kind("Cashbook.xlsx") is None


def test_clean_folder_passes(tmp_path):
    d = _mk(tmp_path, [
        "Bank Statement.pdf", "Cashbook.xlsx",
        "ADHOC JAN 2025 TO BANK.xlsx", "ADHOC JAN 2025 WAGES.xlsx"])
    r = preflight_audit(d)
    assert r.ok is True
    assert r.flags == []


def test_missing_core_files_are_errors(tmp_path):
    d = _mk(tmp_path, [])
    r = preflight_audit(d)
    assert r.ok is False
    kinds = {fl.kind for fl in r.flags}
    assert "MISSING_CORE" in kinds
    assert all(fl.severity == "error" for fl in r.flags if fl.kind == "MISSING_CORE")


def test_missing_wages_is_not_flagged(tmp_path):
    """The TO BANK file is the only payroll schedule reconciliation needs, so a
    month with no WAGES file is normal — preflight must stay silent about it."""
    d = _mk(tmp_path, [
        "Bank Statement.pdf", "Cashbook.xlsx",
        "ADHOC MAY 2025 TO BANK.xlsx"])
    r = preflight_audit(d)
    assert r.ok is True
    assert not [fl for fl in r.flags if fl.kind == "MISSING_WAGES"]


def test_duplicate_to_bank_is_error(tmp_path):
    d = _mk(tmp_path, [
        "Bank Statement.pdf", "Cashbook.xlsx",
        "ADHOC NOV 2025 TO BANK.xlsx",
        "1764677023420_ADHOC NOVEMBER 2025 TO BANK.xlsx"])
    r = preflight_audit(d)
    assert r.ok is False
    dups = [fl for fl in r.flags if fl.kind == "DUPLICATE_FILES"]
    assert len(dups) == 1
    assert dups[0].severity == "error"
    assert dups[0].month == "2025-11"
    assert len(dups[0].files) == 2


def test_two_wages_files_is_warning(tmp_path):
    d = _mk(tmp_path, [
        "Bank Statement.pdf", "Cashbook.xlsx",
        "ADHOC SEPTEMBER 2025 WAGE.xlsx", "ADHOC SEPTEMBER 2025 WAGE 1.xlsx"])
    r = preflight_audit(d)
    dups = [fl for fl in r.flags if fl.kind == "DUPLICATE_FILES" and fl.month == "2025-09"]
    assert len(dups) == 1
    assert dups[0].severity == "warning"


def test_fail_file_is_warning_not_error(tmp_path):
    d = _mk(tmp_path, [
        "Bank Statement.pdf", "Cashbook.xlsx",
        "ADHOC APRIL 2025 TO BANK.xlsx", "ADHOC APRIL 2025 MISSED.xlsx"])
    r = preflight_audit(d)
    fails = [fl for fl in r.flags if fl.kind == "FAIL_FILES_PRESENT"]
    assert len(fails) == 1
    assert fails[0].severity == "warning"
    assert fails[0].month == "2025-04"


def test_mislabelled_content_probe(tmp_path):
    """A file named SEPT but whose transfer refs say AUGUST is an ERROR."""
    import openpyxl
    d = tmp_path / "mislabelled"
    d.mkdir()
    (d / "Bank Statement.pdf").touch()
    (d / "Cashbook.xlsx").touch()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["TRANSFER REF.", "NAMES", "AMOUNT"])
    ws.append(["ADHOC AUGUST,2025", "ADISA SIKIRAT OLABISI", "29486.67"])
    ws.append(["ADHOC AUGUST,2025", "AJUWON AYOKUNLE DICKSO", "29486.67"])
    wb.save(d / "ADHOC SEPT 2025 TO BANK FAIL TRANSACTION.xlsx")
    r = preflight_audit(d)
    mis = [fl for fl in r.flags if fl.kind == "MISLABELLED"]
    assert len(mis) == 1
    assert mis[0].severity == "error"
    assert "2025-08" in mis[0].message


def test_fail_file_with_original_month_refs_not_misflagged(tmp_path):
    """A MISSED file legitimately carries the ORIGINAL payment month (COCJAN&FEB)
    in its refs — that must NOT be flagged as mislabelled."""
    import openpyxl
    d = tmp_path / "missed"
    d.mkdir()
    (d / "Bank Statement.pdf").touch()
    (d / "Cashbook.xlsx").touch()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["TRANSFER REF.", "NAMES", "AMOUNT"])
    ws.append(["COCJAN&FEB2025", "OGUNDELE KEHINDE", "48750"])
    ws.append(["ADHOCAPRIL,2025 MISSED", "OLABIYI AISHAT OLAJUMO", "29486.67"])
    wb.save(d / "ADHOC APRIL, 2025 MISSED.xlsx")
    r = preflight_audit(d)
    mis = [fl for fl in r.flags if fl.kind == "MISLABELLED"]
    assert mis == []


def test_month_coverage_maps_kinds(tmp_path):
    d = _mk(tmp_path, [
        "Bank Statement.pdf", "Cashbook.xlsx",
        "ADHOC JAN 2025 TO BANK.xlsx", "ADHOC JAN 2025 WAGES.xlsx"])
    r = preflight_audit(d)
    assert r.month_coverage["2025-01"]["to_bank"] == ["ADHOC JAN 2025 TO BANK.xlsx"]
    assert r.month_coverage["2025-01"]["wage"] == ["ADHOC JAN 2025 WAGES.xlsx"]

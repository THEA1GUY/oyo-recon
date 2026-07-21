"""Report writer tests — file is produced, has the expected sheets, and uses
LIVE formulas (not hard-coded totals)."""
from datetime import date
from decimal import Decimal
from zipfile import ZipFile

from oyorecon.models import BankLine, ExceptionRecord
from oyorecon.matching import Match, MatchResult, CashbookRow
from oyorecon.report import write_report


class _Bundle:
    statement_lines = [
        BankLine(0, 0, date(2025, 1, 10), "T0", "Publication", Decimal("-557280.00"), None),
    ]
    statement_header = {"opening": Decimal("26471775.06"), "closing": Decimal("118748385.68")}
    cashbook = None


def test_report_written_with_sheets_and_formulas(tmp_path):
    cb_rows = [CashbookRow(0, date(2025, 1, 10), "Publication", Decimal("-557280.00"))]
    result = MatchResult(
        matches=[Match("EXACT", "1:1", Decimal("1.0000"), Decimal("-557280.00"),
                       [0], [0])],
        unmatched_bank=[], unmatched_cashbook=[])
    exceptions = [
        ExceptionRecord("ANOMALY", 95, "same value reversed 2x",
                        "₦6,698,000.00 reversed 2 times", "UNKNOWN", "2025-01"),
    ]
    out = tmp_path / "r.xlsx"
    path = write_report(_Bundle(), result, exceptions, cb_rows, out)
    assert out.exists()

    # an .xlsx is a zip; check the expected worksheets exist and a formula is present
    with ZipFile(path) as z:
        names = z.namelist()
        assert any("sheet" in n for n in names)
        # formulas live in the sheet XML — confirm COUNTIF/SUM made it in
        blob = b"".join(z.read(n) for n in names if n.endswith(".xml"))
    assert b"COUNTIF" in blob
    assert b"SUM(Matches" in blob


def test_reconciliation_sheet_uses_live_formulas(tmp_path):
    """The PRD's promise: an auditor can click any number and see where it came
    from. Difference, running gap, the proof and the review count must be real
    formulas — not pasted values."""
    from oyorecon.tieout import build_tieout
    bundle = _Bundle()
    result = MatchResult(matches=[], unmatched_bank=[], unmatched_cashbook=[])
    tie = build_tieout(bundle, result, [])
    out = tmp_path / "rt.xlsx"
    write_report(bundle, result, [], [], out, tieout=tie)
    with ZipFile(out) as z:
        blob = b"".join(z.read(n) for n in z.namelist() if n.endswith(".xml"))
    assert b"B6-C6" in blob                      # opening difference
    assert b"B7-C7" in blob                      # closing difference
    assert b"B10-C10" in blob                    # first month's difference
    assert b"IF(ROUND(D6" in blob                # the arithmetic proof
    assert b'"REVIEW"' in blob                   # live review counter
    # and it prints as a formal document
    assert b"BANK RECONCILIATION STATEMENT" in blob
    assert b"Prepared by" in blob                # signature block


def test_salary_sheet_stamped_with_tieout_and_unpaid(tmp_path):
    cb_rows = [CashbookRow(0, date(2025, 1, 10), "Publication", Decimal("-557280.00"))]
    result = MatchResult(matches=[], unmatched_bank=[], unmatched_cashbook=[])
    salary = [{
        "period": "2025-01",
        "question": "Which figure is authoritative for January?",
        "options": [{
            "source": "TO_BANK/Sheet2",
            "support_total": Decimal("13743926.48"),
            "bulk_amount": Decimal("-13743926.49"),
            "bulk_off_by": Decimal("0.01"),
            "matched_n": 410,
            "failed_n": 2,
            "staff_total": 412,
            "pct_matched": 99.5,
            "verdict_code": "NEAR",
            "verdict": "POSSIBLE — closest bank transfer is off by ₦0.01; "
                       "needs a human eye",
            "failures": [("OKOLOCHA CHIAMAKA", Decimal("29486.67")),
                         ("BELLO MUSA", Decimal("27500.50"))],
        }],
    }]
    out = tmp_path / "rs.xlsx"
    path = write_report(_Bundle(), result, [], cb_rows, out, salary=salary)
    assert out.exists()
    with ZipFile(path) as z:
        # the Salary worksheet must exist (workbook.xml lists sheet names)
        wbxml = z.read("xl/workbook.xml")
        blob = b"".join(z.read(n) for n in z.namelist()
                        if n.endswith(".xml"))
    assert b"Salary" in wbxml
    # the tie-out proof number and an unpaid staff name must be present
    assert b"13743926" in blob
    assert b"OKOLOCHA CHIAMAKA" in blob
    # the honest verdict must be stamped in, and the old meaningless
    # "Ties out" column must be gone
    assert b"POSSIBLE" in blob
    assert b"Ties out" not in blob

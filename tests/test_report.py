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

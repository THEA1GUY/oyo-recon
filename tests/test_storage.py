"""Storage tests — schema builds, and money round-trips exactly (no float rot)."""
from datetime import date
from decimal import Decimal

from oyorecon import storage
from oyorecon.models import BankLine, CashbookEntry


def _db(tmp_path):
    return storage.connect(tmp_path / "test.db")


def test_schema_and_run(tmp_path):
    conn = _db(tmp_path)
    run_id = storage.create_run(conn, "unit-test")
    assert run_id == 1
    tables = {r["name"] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"runs", "bank_line", "cashbook_entry", "adhoc_entry",
            "plan", "match", "exception"} <= tables


def test_bank_line_money_roundtrip(tmp_path):
    conn = _db(tmp_path)
    run_id = storage.create_run(conn)
    lines = [
        BankLine(0, 0, date(2025, 1, 3), "M329306", "SMS Alert",
                 Decimal("-144.00"), Decimal("26471631.06"), is_fee=True),
        BankLine(1, 0, date(2025, 1, 8), "M58071", "ICMA",
                 Decimal("81000000.00"), Decimal("107471631.06")),
    ]
    n = storage.save_bank_lines(conn, run_id, lines)
    assert n == 2
    got = conn.execute(
        "SELECT amount, period FROM bank_line WHERE run_id=? ORDER BY row_index",
        (run_id,)).fetchall()
    assert got[0]["amount"] == "-144.00"        # exact string, no 0.000001 dust
    assert got[1]["amount"] == "81000000.00"
    assert got[0]["period"] == "2025-01"
    assert Decimal(got[1]["amount"]) == Decimal("81000000.00")  # exact reconstruct


def test_cashbook_entry_roundtrip(tmp_path):
    conn = _db(tmp_path)
    run_id = storage.create_run(conn)
    entries = [
        CashbookEntry(7, date(2025, 1, 10), "Publication in Tribune",
                      "Fund reserved", Decimal("-557280.00"),
                      sheet_ref="81", row_total=Decimal("-557280.00")),
    ]
    assert storage.save_cashbook_entries(conn, run_id, entries) == 1
    row = conn.execute(
        "SELECT amount, sheet_ref, category FROM cashbook_entry WHERE run_id=?",
        (run_id,)).fetchone()
    assert row["amount"] == "-557280.00"
    assert row["sheet_ref"] == "81"

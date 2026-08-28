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


# --- Phase 3a: users.email column -------------------------------------------

def test_users_table_has_email_column_on_fresh_db(tmp_path):
    conn = _db(tmp_path)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)")}
    assert "email" in cols


def test_email_column_is_added_to_a_legacy_db(tmp_path):
    """A pre-Phase-3 database (no email column) gains the column on connect.

    The migration must be idempotent: re-running it on a database that
    already has the column is a no-op, so two consecutive connect() calls do
    not raise or duplicate the column.
    """
    import sqlite3
    db = tmp_path / "legacy.db"
    # Build a 'legacy' database with the pre-Phase-3 users table shape.
    legacy = sqlite3.connect(db)
    legacy.executescript("""
        CREATE TABLE users (
            id           INTEGER PRIMARY KEY,
            username     TEXT NOT NULL UNIQUE,
            pass_hash    TEXT NOT NULL,
            salt         TEXT NOT NULL,
            display_name TEXT,
            role         TEXT NOT NULL DEFAULT 'member',
            active       INTEGER NOT NULL DEFAULT 1,
            created_at   TEXT NOT NULL DEFAULT (datetime('now'))
        );
        INSERT INTO users(username, pass_hash, salt, role)
        VALUES ('legacy_admin', 'h', 's', 'admin');
    """)
    legacy.commit()
    legacy.close()

    # Connect through the production code path; the migration should add email.
    conn = storage.connect(db)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)")}
    assert "email" in cols
    # the legacy row survives with email NULL — nothing was rewritten
    row = conn.execute(
        "SELECT username, role, email FROM users WHERE username='legacy_admin'"
    ).fetchone()
    assert row["role"] == "admin"
    assert row["email"] is None

    # Idempotent: closing and reopening does not error or duplicate the column.
    conn.close()
    conn2 = storage.connect(db)
    cols2 = {r["name"] for r in conn2.execute("PRAGMA table_info(users)")}
    assert "email" in cols2
    assert len([c for c in cols2 if c == "email"]) == 1


def test_create_user_stores_email(tmp_path):
    conn = _db(tmp_path)
    from oyorecon import auth
    h_, s_ = auth.hash_password("hunter22")
    uid = storage.create_user(conn, "ada", h_, s_, role="member",
                              display_name="Ada", email="ada@example.com")
    assert uid >= 1
    row = conn.execute(
        "SELECT email, display_name FROM users WHERE id=?", (uid,)
    ).fetchone()
    assert row["email"] == "ada@example.com"
    assert row["display_name"] == "Ada"

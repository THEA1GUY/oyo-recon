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


def _write_legacy_ruling_decision(db) -> None:
    """A pre-item_id ruling_decision table: no user_id column, no item_id
    unique index -- exactly the shape _migrate_ruling_decision_item_id must
    rebuild, with one row that has to survive the rebuild."""
    import sqlite3
    legacy = sqlite3.connect(db)
    legacy.executescript("""
        CREATE TABLE ruling_decision (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            amount_key TEXT,
            period     TEXT NOT NULL DEFAULT '',
            decision   TEXT NOT NULL,
            note       TEXT NOT NULL DEFAULT '',
            decided_by TEXT NOT NULL DEFAULT 'reviewer',
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        INSERT INTO ruling_decision (amount_key, period, decision, note, decided_by)
        VALUES ('12345.00', '2025-03', 'accept', 'legacy note', 'legacy_user');
    """)
    legacy.commit()
    legacy.close()


def test_ruling_decision_migration_is_idempotent(tmp_path):
    """Rebuilds a legacy (pre-item_id) table once, preserves its row, and a
    second connect() (already migrated) is a no-op, not another rebuild."""
    db = tmp_path / "legacy_ruling.db"
    _write_legacy_ruling_decision(db)

    conn = storage.connect(db)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(ruling_decision)")}
    assert {"item_id", "user_id"} <= cols
    row = conn.execute(
        "SELECT amount_key, decision, note FROM ruling_decision "
        "WHERE amount_key='12345.00'").fetchone()
    assert row["decision"] == "accept" and row["note"] == "legacy note"

    conn.close()
    conn2 = storage.connect(db)   # already migrated -- must not re-rebuild or raise
    count = conn2.execute("SELECT COUNT(*) AS n FROM ruling_decision").fetchone()["n"]
    assert count == 1


def test_ruling_decision_migration_survives_concurrent_connects(tmp_path):
    """Regression test: connect() runs this migration on EVERY new
    connection, and production has the background reconcile thread and a
    foreground dashboard poll opening connections around the same moment.
    Without a lock around the whole check-drop-create sequence, two
    connections both seeing "needs migration" raced on the same DROP+CREATE
    and raised 'table ruling_decision already exists' in production. Ten
    threads connecting to the same legacy DB at once must not raise, and the
    original row must survive exactly once (not duplicated, not lost)."""
    import threading
    db = tmp_path / "legacy_ruling_concurrent.db"
    _write_legacy_ruling_decision(db)

    errors = []
    barrier = threading.Barrier(10)

    def worker():
        try:
            barrier.wait(timeout=5)   # maximize actual overlap
            storage.connect(db).close()
        except Exception as e:  # noqa: BLE001 — captured for the assertion below
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert errors == [], f"connect() raised under concurrency: {errors}"
    conn = storage.connect(db)
    rows = conn.execute(
        "SELECT amount_key, decision FROM ruling_decision "
        "WHERE amount_key='12345.00'").fetchall()
    assert len(rows) == 1
    assert rows[0]["decision"] == "accept"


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

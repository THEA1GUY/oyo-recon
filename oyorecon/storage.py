"""SQLite storage — the system's memory.

One file (oyorecon.db) holds everything a run produces: the raw parsed lines,
the periods, the reconciliation plan (and whether a human approved it), the
matches, and the exceptions. SQLite because it's a single file, zero-setup,
exact (we store money as TEXT to preserve Decimal exactly — never as float).

Design notes:
  * Money columns are TEXT holding the Decimal string (e.g. "29486.67").
  * `runs` lets us re-run without clobbering history.
  * The schema mirrors PRD §7 entities: bank_line, cashbook_entry, period,
    plan, match, exception.
"""
from __future__ import annotations

import json
import sqlite3
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Optional

from .config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id           INTEGER PRIMARY KEY,
    username     TEXT NOT NULL UNIQUE,
    pass_hash    TEXT NOT NULL,
    salt         TEXT NOT NULL,
    display_name TEXT,
    role         TEXT NOT NULL DEFAULT 'member',   -- member | admin
    active       INTEGER NOT NULL DEFAULT 1,
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    label       TEXT,
    status      TEXT NOT NULL DEFAULT 'open',  -- open | planned | reconciled
    user_id     INTEGER REFERENCES users(id)   -- NULL = legacy shared history
);

CREATE TABLE IF NOT EXISTS bank_line (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    row_index   INTEGER NOT NULL,
    page        INTEGER,
    date        TEXT NOT NULL,            -- ISO YYYY-MM-DD
    period      TEXT NOT NULL,            -- YYYY-MM
    tran_id     TEXT,
    narration   TEXT,
    amount      TEXT NOT NULL,            -- Decimal string, signed (+in/-out)
    running_balance TEXT,
    is_fee      INTEGER NOT NULL DEFAULT 0,
    is_reversal INTEGER NOT NULL DEFAULT 0,
    status      TEXT NOT NULL DEFAULT 'unmatched'  -- matched | unmatched
);

CREATE TABLE IF NOT EXISTS cashbook_entry (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    row_index   INTEGER NOT NULL,
    date        TEXT,
    period      TEXT,
    description TEXT,
    category    TEXT NOT NULL,
    amount      TEXT NOT NULL,            -- Decimal string, signed
    sheet_ref   TEXT,
    row_total   TEXT,
    status      TEXT NOT NULL DEFAULT 'unmatched'
);

CREATE TABLE IF NOT EXISTS adhoc_entry (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    source_file TEXT NOT NULL,
    sheet       TEXT,
    shape       TEXT,                     -- WAGES | TO_BANK
    period      TEXT,
    name        TEXT NOT NULL,
    amount      TEXT NOT NULL,
    gross       TEXT,
    paye        TEXT,
    bank        TEXT,
    account_number TEXT,
    transfer_ref   TEXT,
    station     TEXT
);

CREATE TABLE IF NOT EXISTS plan (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    body_json   TEXT NOT NULL,            -- the AI-drafted plan (structured)
    approved    INTEGER NOT NULL DEFAULT 0,
    approved_at TEXT,
    approved_by TEXT
);

CREATE TABLE IF NOT EXISTS match (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    period      TEXT,
    origin_period TEXT,
    clearing_period TEXT,
    method      TEXT NOT NULL,            -- EXACT | FUZZY | SEMANTIC
    cardinality TEXT NOT NULL,            -- 1:1 | 1:N | N:1 | N:M
    score       TEXT,
    bank_line_ids     TEXT,               -- JSON list of ids
    cashbook_entry_ids TEXT,              -- JSON list of ids
    matched_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS exception (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    period      TEXT,
    kind        TEXT NOT NULL,            -- UNMATCHED|DUPLICATE|ANOMALY|MISSING|VELOCITY|STALE_OUTSTANDING|BENFORD|UNSUPPORTED
    risk_score  INTEGER NOT NULL DEFAULT 0,
    reason_code TEXT,
    detail      TEXT,
    attribution TEXT NOT NULL DEFAULT 'UNKNOWN'  -- SYSTEM | RECORD | UNKNOWN
);

CREATE TABLE IF NOT EXISTS run_result (
    run_id      INTEGER PRIMARY KEY REFERENCES runs(id),
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    result_json TEXT NOT NULL              -- the full reconcile summary, as shown
);

-- A human's ruling on records that fall OUTSIDE the chosen reporting period.
-- Excluding money from a signed statement is an adjustment, so it may never be
-- an untraceable click: the ruling, who made it and when are kept here and
-- reported with every run that relies on it.
CREATE TABLE IF NOT EXISTS window_decision (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER REFERENCES users(id), -- NULL = legacy shared ruling
    side       TEXT NOT NULL,             -- bank | cashbook
    period     TEXT NOT NULL,             -- YYYY-MM the record is dated in
    decision   TEXT NOT NULL,             -- count | drop
    reason     TEXT NOT NULL DEFAULT '',  -- why the human ruled that way
    decided_by TEXT NOT NULL DEFAULT 'user',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(user_id, side, period)
);

CREATE TABLE IF NOT EXISTS ruling_decision (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER REFERENCES users(id), -- NULL = legacy shared verdict
    -- item_id is the item's stable uid ("2025-03#0042"). amount_key is kept,
    -- nullable, ONLY so a decision recorded before this migration still reads
    -- back — several unrelated items can share an amount, so a NEW decision is
    -- never written keyed by amount; item_id is required for every insert from
    -- here on.
    item_id    TEXT,
    amount_key TEXT,
    period     TEXT NOT NULL DEFAULT '',
    decision   TEXT NOT NULL,             -- accept | reject
    note       TEXT NOT NULL DEFAULT '',  -- reviewer's reason, if any
    decided_by TEXT NOT NULL DEFAULT 'reviewer',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(user_id, item_id, period),
    UNIQUE(user_id, amount_key, period)
);

CREATE INDEX IF NOT EXISTS idx_bankline_run    ON bank_line(run_id, period);
CREATE INDEX IF NOT EXISTS idx_cashbook_run    ON cashbook_entry(run_id, period);
CREATE INDEX IF NOT EXISTS idx_exception_run   ON exception(run_id);
"""


def _money(d: Optional[Decimal]) -> Optional[str]:
    return None if d is None else str(d)


def _migrate_ruling_decision_item_id(conn) -> None:
    """ruling_decision predates item_id: bring an existing database's table up
    to the current schema.

    `ALTER TABLE ADD COLUMN` cannot add a UNIQUE constraint — so a plain
    add-the-column migration leaves item_id with no unique index, and
    `save_ruling_decision`'s `ON CONFLICT(item_id, period)` then has nothing to
    target and raises on the very first accept/reject against a database that
    predates this change (production's own oyorecon.db, in particular). SQLite
    cannot add a table-level UNIQUE after the fact either, so the column that
    is missing it is rebuilt: copy out, drop, let CREATE TABLE (already run
    above) recreate it with both constraints, copy back in.

    connect() runs this on EVERY new connection — in production that means
    the background reconcile thread and a foreground dashboard poll can both
    open a connection and see "needs migration" at the same moment. Without a
    lock around the whole check-drop-create sequence, both proceed and the
    second one's CREATE TABLE (no IF NOT EXISTS, deliberately — this rebuilds
    a table, it does not tolerate a stale one) raises "table already exists".
    BEGIN IMMEDIATE serializes the two: whichever connection gets there
    second re-checks the already-migrated condition AFTER acquiring the lock
    and finds there is nothing left to do.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(ruling_decision)")}
        has_unique_index = any(
            "item_id" in (r["sql"] or "") for r in conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' "
                "AND tbl_name='ruling_decision'"))
        # A column with no unique index is not a migrated table — it is exactly
        # what a bare ALTER TABLE ADD COLUMN leaves behind, which is itself a
        # fault this migration can produce if it is ever run a second way.
        # Checking the column alone would treat that half-done state as
        # finished and never rebuild it. user_id is part of the same desired
        # shape: an old table has the item_id constraint but no user_id
        # column, so the rebuild must still run.
        if "item_id" in cols and "user_id" in cols and has_unique_index:
            conn.execute("COMMIT")
            return
        select_cols = ", ".join(
            c if c in cols else f"NULL AS {c}"
            for c in ("user_id", "item_id", "amount_key", "period", "decision",
                      "note", "decided_by", "created_at"))
        rows = conn.execute(
            f"SELECT {select_cols} FROM ruling_decision").fetchall()
        conn.execute("DROP TABLE ruling_decision")
        conn.execute("""
            CREATE TABLE ruling_decision (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id    INTEGER REFERENCES users(id),
                item_id    TEXT,
                amount_key TEXT,
                period     TEXT NOT NULL DEFAULT '',
                decision   TEXT NOT NULL,
                note       TEXT NOT NULL DEFAULT '',
                decided_by TEXT NOT NULL DEFAULT 'reviewer',
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(user_id, item_id, period),
                UNIQUE(user_id, amount_key, period)
            )""")
        conn.executemany(
            "INSERT INTO ruling_decision "
            "(user_id, item_id, amount_key, period, decision, note, decided_by, created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            [(r["user_id"], r["item_id"], r["amount_key"], r["period"],
              r["decision"], r["note"], r["decided_by"], r["created_at"])
             for r in rows])
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _table_has_column(conn, table: str, column: str) -> bool:
    return column in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _migrate_users_and_scoping(conn) -> None:
    """Add user scoping to an existing single-operator database.

    Fresh databases get the user_id columns straight from SCHEMA. Existing ones
    need:
      * runs.user_id — a plain ALTER (no constraint to add),
      * window_decision rebuilt — its UNIQUE(side, period) must become
        UNIQUE(user_id, side, period) and SQLite cannot add table-level
        constraints after the fact.
      * users.email — added in Phase 3 for the public /api/signup endpoint.
        Plain ALTER; no uniqueness enforced at the SQL level (username is
        already unique, and the sign-up endpoint enforces email uniqueness in
        application code, which keeps the migration a no-op for existing rows
        that predate the column).
    ruling_decision is handled by _migrate_ruling_decision_item_id above, whose
    rebuild already creates the user_id column. Legacy rows keep user_id NULL,
    which this codebase treats as shared company history visible to everyone.
    Idempotent: each step checks the current shape before acting.
    """
    if not _table_has_column(conn, "runs", "user_id"):
        conn.execute("ALTER TABLE runs ADD COLUMN user_id INTEGER REFERENCES users(id)")
        conn.commit()

    if not _table_has_column(conn, "users", "email"):
        # Phase 3: the public sign-up endpoint asks for an email and the
        # application layer enforces uniqueness. NULL is fine for rows that
        # predate the column (the bootstrap admin, anyone created via the
        # CLI without --email).
        conn.execute("ALTER TABLE users ADD COLUMN email TEXT")
        conn.commit()

    if not _table_has_column(conn, "window_decision", "user_id"):
        rows = conn.execute(
            "SELECT side, period, decision, reason, decided_by, created_at "
            "FROM window_decision").fetchall()
        conn.execute("DROP TABLE window_decision")
        conn.execute("""
            CREATE TABLE window_decision (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id    INTEGER REFERENCES users(id),
                side       TEXT NOT NULL,
                period     TEXT NOT NULL,
                decision   TEXT NOT NULL,
                reason     TEXT NOT NULL DEFAULT '',
                decided_by TEXT NOT NULL DEFAULT 'user',
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(user_id, side, period)
            )""")
        conn.executemany(
            "INSERT INTO window_decision "
            "(user_id, side, period, decision, reason, decided_by, created_at) "
            "VALUES (NULL,?,?,?,?,?,?)",
            [(r["side"], r["period"], r["decision"], r["reason"],
              r["decided_by"], r["created_at"]) for r in rows])
        conn.commit()

    conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_user ON runs(user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_window_user ON window_decision(user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ruling_user ON ruling_decision(user_id)")
    conn.commit()


def connect(db_path: Optional[Path] = None) -> sqlite3.Connection:
    """Open (and initialize) the database.

    The first-ever connect() to a given file (switching it into WAL mode)
    and the ruling_decision rebuild migration both take a brief exclusive
    lock. busy_timeout is set before either runs, but empirically that alone
    does not stop `PRAGMA journal_mode = WAL` itself from raising "database
    is locked" under truly concurrent first access (confirmed live: 10
    threads connecting to a fresh legacy DB at once, on this platform,
    still raise it even with busy_timeout set first) -- production's own
    "table ruling_decision already exists" crash was the same class of race
    one step further down, in the migration's DROP+CREATE. Retried here at
    the Python level rather than trusted to SQLite's own busy handler, which
    is the part that did not hold up under test.
    """
    import time
    path = db_path or settings.db_path
    last_err: Optional[sqlite3.OperationalError] = None
    for attempt in range(5):
        if attempt:
            time.sleep(0.1 * attempt)
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            # busy_timeout before WAL: makes genuine lock contention on
            # ordinary reads/writes wait-and-retry inside SQLite itself,
            # even though it did not cover the WAL switch above.
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)
            _migrate_ruling_decision_item_id(conn)
            _migrate_users_and_scoping(conn)
            return conn
        except sqlite3.OperationalError as e:
            conn.close()
            if "locked" not in str(e).lower():
                raise
            last_err = e
    raise last_err


def create_run(conn: sqlite3.Connection, label: str = "",
               user_id: Optional[int] = None) -> int:
    cur = conn.execute("INSERT INTO runs(label, user_id) VALUES (?,?)",
                       (label, user_id))
    conn.commit()
    return cur.lastrowid


def clear_run_data(conn, run_id: int) -> None:
    """Wipe a run's parsed rows and results so it can be reconciled again in
    place (the run now spans plan→reconcile, and a re-reconcile must not stack
    a second set of bank lines on top of the first)."""
    for tbl in ("match", "exception", "bank_line", "cashbook_entry",
                "adhoc_entry", "run_result"):
        conn.execute(f"DELETE FROM {tbl} WHERE run_id=?", (run_id,))
    conn.commit()


def save_bank_lines(conn, run_id: int, lines) -> int:
    from .dates import period_key
    rows = [
        (run_id, ln.row_index, ln.page, ln.date.isoformat(), period_key(ln.date),
         ln.tran_id, ln.narration, _money(ln.amount), _money(ln.running_balance),
         int(ln.is_fee), int(ln.is_reversal))
        for ln in lines
    ]
    conn.executemany(
        """INSERT INTO bank_line
           (run_id,row_index,page,date,period,tran_id,narration,amount,
            running_balance,is_fee,is_reversal)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""", rows)
    conn.commit()
    return len(rows)


def save_cashbook_entries(conn, run_id: int, entries) -> int:
    from .dates import period_key
    rows = [
        (run_id, e.row_index, e.date.isoformat() if e.date else None,
         period_key(e.date), e.description, e.category, _money(e.amount),
         e.sheet_ref, _money(e.row_total))
        for e in entries
    ]
    conn.executemany(
        """INSERT INTO cashbook_entry
           (run_id,row_index,date,period,description,category,amount,sheet_ref,row_total)
           VALUES (?,?,?,?,?,?,?,?,?)""", rows)
    conn.commit()
    return len(rows)


def lines_at_amount(conn, run_id: int, amount: str,
                    period: Optional[str] = None,
                    limit: int = 12) -> dict:
    """The raw bank lines and cashbook rows in this run at a given amount.

    This is the provenance an auditor asks for: not "the engine says 681,500 is
    unreconciled" but "which line in the statement, on which page, worded how".
    The item page cannot get this from the stored run result — the result holds
    the engine's conclusions, not the source rows — so it comes from the tables
    the ingest wrote.

    Matched on ABSOLUTE value. A residual's contribution and the line that
    produced it routinely carry opposite signs (money out of the bank is
    negative; the cashbook records the same payment positive), so comparing
    signed strings would find nothing precisely when there is something to
    find. Compared as Decimals, never floats.
    """
    try:
        want = abs(Decimal(str(amount)))
    except (InvalidOperation, ValueError, TypeError):
        return {"bank": [], "cashbook": [], "error": f"{amount!r} is not an amount."}

    def rows(sql: str, args: tuple) -> list:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]

    where, args = "run_id=?", [run_id]
    if period:
        where += " AND period=?"
        args.append(period)

    bank = rows(f"""SELECT row_index, page, date, tran_id, narration, amount,
                           running_balance, is_fee, is_reversal
                    FROM bank_line WHERE {where}
                    ORDER BY row_index""", tuple(args))
    cash = rows(f"""SELECT row_index, date, description, category, amount,
                           sheet_ref
                    FROM cashbook_entry WHERE {where}
                    ORDER BY row_index""", tuple(args))

    def at_amount(rs: list) -> list:
        out = []
        for r in rs:
            try:
                if abs(Decimal(str(r["amount"] or "0"))) == want:
                    out.append(r)
            except InvalidOperation:
                continue
            if len(out) >= limit:
                break
        return out

    return {"bank": at_amount(bank), "cashbook": at_amount(cash),
            "bank_scanned": len(bank), "cashbook_scanned": len(cash)}


def save_matches(conn, run_id: int, matches, period: Optional[str] = None) -> int:
    rows = [
        (run_id, period, m.origin_period, m.clearing_period, m.method, m.cardinality, str(m.score),
         json.dumps(m.bank_indexes), json.dumps(m.cashbook_row_indexes))
        for m in matches
    ]
    conn.executemany(
        """INSERT INTO match
           (run_id,period,origin_period,clearing_period,method,cardinality,score,bank_line_ids,cashbook_entry_ids)
           VALUES (?,?,?,?,?,?,?,?,?)""", rows)
    conn.commit()
    return len(rows)


def save_exceptions(conn, run_id: int, exceptions) -> int:
    rows = [
        (run_id, e.period, e.kind, e.risk_score, e.reason_code, e.detail,
         e.attribution)
        for e in exceptions
    ]
    conn.executemany(
        """INSERT INTO exception
           (run_id,period,kind,risk_score,reason_code,detail,attribution)
           VALUES (?,?,?,?,?,?,?)""", rows)
    conn.commit()
    return len(rows)


def save_plan(conn, run_id: int, plan_json: str) -> int:
    cur = conn.execute(
        "INSERT INTO plan(run_id, body_json) VALUES (?,?)", (run_id, plan_json))
    # only move forward — a rebuild after approval drops back to 'planned' so it
    # has to be re-approved, but never un-reconciles a finished run.
    conn.execute("UPDATE runs SET status='planned' WHERE id=? AND status "
                 "IN ('open','draft','planned','approved')", (run_id,))
    conn.commit()
    return cur.lastrowid


def approve_plan(conn, plan_id: int, approved_by: str = "user") -> None:
    """Record human approval — the gate the reconcile step checks before running."""
    conn.execute(
        "UPDATE plan SET approved=1, approved_at=datetime('now'), approved_by=? "
        "WHERE id=?", (approved_by, plan_id))
    row = conn.execute("SELECT run_id FROM plan WHERE id=?", (plan_id,)).fetchone()
    if row is not None:
        conn.execute("UPDATE runs SET status='approved' WHERE id=? AND status "
                     "IN ('open','draft','planned')", (row["run_id"],))
    conn.commit()


def is_plan_approved(conn, plan_id: int) -> bool:
    row = conn.execute("SELECT approved FROM plan WHERE id=?", (plan_id,)).fetchone()
    return bool(row and row["approved"])


def latest_plan(conn, user_id: Optional[int] = None):
    """The most recent plan row visible to this user (or None).

    Legacy rows (runs.user_id IS NULL) are shared company history and visible
    to everyone; new rows are private to their owner.
    """
    if user_id is None:
        return conn.execute(
            "SELECT * FROM plan ORDER BY id DESC LIMIT 1").fetchone()
    return conn.execute(
        """SELECT p.* FROM plan p JOIN runs r ON r.id = p.run_id
           WHERE r.user_id IS NULL OR r.user_id = ?
           ORDER BY p.id DESC LIMIT 1""", (user_id,)).fetchone()


def plan_for_run(conn, run_id: int):
    """The newest plan row belonging to one run (or None)."""
    return conn.execute(
        "SELECT * FROM plan WHERE run_id=? ORDER BY id DESC LIMIT 1",
        (run_id,)).fetchone()


def approve_latest_plan(conn, approved_by: str = "user",
                        user_id: Optional[int] = None) -> Optional[int]:
    row = latest_plan(conn, user_id)
    if row is None:
        return None
    approve_plan(conn, row["id"], approved_by)
    return row["id"]


def save_run_result(conn, run_id: int, result_json: str) -> None:
    """Keep the full reconcile summary so past runs can be viewed later."""
    conn.execute(
        "INSERT OR REPLACE INTO run_result(run_id, result_json) VALUES (?,?)",
        (run_id, result_json))
    conn.execute("UPDATE runs SET status='reconciled' WHERE id=?", (run_id,))
    conn.commit()


def list_runs(conn, user_id: Optional[int] = None) -> list[dict]:
    """Every run visible to this user, newest first, with whether a viewable
    result is stored. Legacy rows (user_id NULL) are visible to everyone."""
    if user_id is None:
        rows = conn.execute(
            """SELECT r.id, r.created_at, r.label, r.status,
                      EXISTS(SELECT 1 FROM run_result rr WHERE rr.run_id = r.id)
                          AS has_result
               FROM runs r ORDER BY r.id DESC""").fetchall()
    else:
        rows = conn.execute(
            """SELECT r.id, r.created_at, r.label, r.status,
                      EXISTS(SELECT 1 FROM run_result rr WHERE rr.run_id = r.id)
                          AS has_result
               FROM runs r
               WHERE r.user_id IS NULL OR r.user_id = ?
               ORDER BY r.id DESC""", (user_id,)).fetchall()
    return [dict(r) for r in rows]


def run_owner(conn, run_id: int) -> Optional[int]:
    """The user_id that owns this run (None = legacy/shared, or no such run)."""
    row = conn.execute("SELECT user_id FROM runs WHERE id=?", (run_id,)).fetchone()
    return None if row is None else row["user_id"]


# --- the one active run per user -----------------------------------------------
# `runs.status` is the workflow stage:
#   open/draft -> planned -> approved -> reconciled -> archived
# 'open' is the legacy spelling of 'draft'. Exactly one run per user is NOT
# archived at a time — that is "the run you are working on". make_plan and
# run_reconcile reuse it; "New run" archives it and clears the workspace.

def active_run(conn, user_id: Optional[int] = None):
    """The user's current, un-archived run row, or None."""
    if user_id is None:
        return conn.execute(
            "SELECT * FROM runs WHERE status != 'archived' "
            "ORDER BY id DESC LIMIT 1").fetchone()
    return conn.execute(
        "SELECT * FROM runs WHERE (user_id = ? OR user_id IS NULL) "
        "AND status != 'archived' ORDER BY id DESC LIMIT 1",
        (user_id,)).fetchone()


def get_or_create_active_run(conn, user_id: Optional[int] = None,
                             label: str = "") -> int:
    """The active run's id, creating a fresh draft if there is none (or the only
    one left is already reconciled — a finished run is not one you keep editing).
    """
    row = active_run(conn, user_id)
    if row is not None and row["status"] != "reconciled":
        return row["id"]
    return create_run(conn, label=label or "draft", user_id=user_id)


def set_run_status(conn, run_id: int, status: str) -> None:
    conn.execute("UPDATE runs SET status=? WHERE id=?", (status, run_id))
    conn.commit()


def archive_active_run(conn, user_id: Optional[int] = None) -> Optional[int]:
    """Mark the user's active run archived so a new one can take its place.
    Returns the archived run's id, or None if there was nothing active."""
    row = active_run(conn, user_id)
    if row is None:
        return None
    conn.execute("UPDATE runs SET status='archived' WHERE id=?", (row["id"],))
    conn.commit()
    return row["id"]


def drop_plans_for_run(conn, run_id: int) -> None:
    """Delete a run's plan rows and send it back to 'draft' — used when the
    human unlocks the file step after planning, so the stale plan can't be
    approved against a changed file set."""
    conn.execute("DELETE FROM plan WHERE run_id=?", (run_id,))
    conn.execute("UPDATE runs SET status='open' WHERE id=? AND status "
                 "IN ('planned','approved')", (run_id,))
    conn.commit()


def get_run_result(conn, run_id: int) -> Optional[str]:
    row = conn.execute("SELECT result_json FROM run_result WHERE run_id=?",
                       (run_id,)).fetchone()
    return row["result_json"] if row else None


def save_adhoc_table(conn, run_id: int, table, period: Optional[str] = None) -> int:
    rows = [
        (run_id, table.file, table.sheet, table.shape, period, e.name,
         _money(e.amount), _money(e.gross), _money(e.paye), e.bank,
         e.account_number, e.transfer_ref, e.station)
        for e in table.entries
    ]
    conn.executemany(
        """INSERT INTO adhoc_entry
           (run_id,source_file,sheet,shape,period,name,amount,gross,paye,bank,
            account_number,transfer_ref,station)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
    conn.commit()
    return len(rows)


# --- rulings on records outside the chosen period ---------------------------

def save_window_decision(conn, side: str, period: str, decision: str,
                         reason: str = "", decided_by: str = "user",
                         user_id: Optional[int] = None) -> None:
    """Record a human's ruling on out-of-period records.

    `decision` is 'count' (genuine — roll into the opening) or 'drop' (a data
    error — exclude and leave the opening as the file states). Re-deciding the
    same side+period (for the same user) replaces the previous ruling, and the
    timestamp moves with it, so the run always reports the ruling actually in
    force.
    """
    if decision not in ("count", "drop"):
        raise ValueError(f"decision must be 'count' or 'drop', got {decision!r}")
    conn.execute(
        "INSERT INTO window_decision "
        "(user_id, side, period, decision, reason, decided_by) "
        "VALUES (?,?,?,?,?,?) "
        "ON CONFLICT(user_id, side, period) DO UPDATE SET "
        "  decision=excluded.decision, reason=excluded.reason, "
        "  decided_by=excluded.decided_by, created_at=datetime('now')",
        (user_id, side, period, decision, reason, decided_by))
    conn.commit()


def save_ruling_decision(conn, item_id: str, period: str, decision: str,
                         note: str = "", decided_by: str = "reviewer",
                         user_id: Optional[int] = None) -> None:
    """A human's verdict on ONE of the investigator's rulings.

    This is the signature the whole design promises: the AI proposes, a person
    disposes. 'accept' makes the ruling count as settled; 'reject' sends the
    item back to UNEXPLAINED with the reviewer's note attached. Re-deciding
    replaces — the ruling in force is always the latest, and the trail keeps
    who and when for the auditor who asks "who accepted this?".

    Keyed by item_id, never amount: an amount is shared by several unrelated
    items (thirty identical bank charges, eight different lines at 3.75), so a
    decision keyed on it landed on whichever items happened to share the
    figure. `amount_key` stays in the row only so an OLD decision, saved before
    this migration, still reads back; nothing new is ever written under it.
    """
    if decision not in ("accept", "reject"):
        raise ValueError(f"decision must be 'accept' or 'reject', got {decision!r}")
    conn.execute(
        "INSERT INTO ruling_decision "
        "(user_id, item_id, period, decision, note, decided_by) "
        "VALUES (?,?,?,?,?,?) "
        "ON CONFLICT(user_id, item_id, period) DO UPDATE SET "
        "  decision=excluded.decision, note=excluded.note, "
        "  decided_by=excluded.decided_by, created_at=datetime('now')",
        (user_id, item_id, period, decision, note, decided_by))
    conn.commit()


def ruling_decisions(conn, user_id: Optional[int] = None) -> dict:
    """Every reviewer verdict in force for this user, keyed by item_id -> {...}.

    A handful of pre-migration rows may carry only `amount_key` (no item_id) —
    those are returned keyed by that amount, exactly as before, so a decision
    made before this migration is not silently dropped. Every row written from
    here on has an item_id and is keyed by it. Legacy rows (user_id NULL) are
    shared history and always included.
    """
    if user_id is None:
        rows = conn.execute(
            "SELECT item_id, amount_key, period, decision, note, decided_by, created_at "
            "FROM ruling_decision").fetchall()
    else:
        rows = conn.execute(
            "SELECT item_id, amount_key, period, decision, note, decided_by, created_at "
            "FROM ruling_decision WHERE user_id IS NULL OR user_id = ?",
            (user_id,)).fetchall()
    out = {}
    for r in rows:
        key = r["item_id"] or r["amount_key"]
        if not key:
            continue
        out[key] = {"period": r["period"], "decision": r["decision"],
                    "note": r["note"], "decided_by": r["decided_by"],
                    "at": r["created_at"]}
    return out


def window_decisions(conn, user_id: Optional[int] = None) -> dict:
    """Every ruling in force for this user, keyed (side, period) -> {...}.
    Legacy rows (user_id NULL) are shared history and always included."""
    if user_id is None:
        rows = conn.execute(
            "SELECT side, period, decision, reason, decided_by, created_at "
            "FROM window_decision").fetchall()
    else:
        rows = conn.execute(
            "SELECT side, period, decision, reason, decided_by, created_at "
            "FROM window_decision WHERE user_id IS NULL OR user_id = ?",
            (user_id,)).fetchall()
    return {(r["side"], r["period"]): dict(r) for r in rows}


# --- users -------------------------------------------------------------------

def create_user(conn, username: str, pass_hash: str, salt: str,
                role: str = "member", display_name: str = "",
                email: Optional[str] = None) -> int:
    """Create a user account. Returns the new id. Raises on duplicate username.

    `email` is stored as-given; uniqueness is the caller's responsibility
    (the public /api/signup endpoint enforces it; the CLI does not).
    """
    if role not in ("member", "admin"):
        raise ValueError(f"role must be 'member' or 'admin', got {role!r}")
    cur = conn.execute(
        "INSERT INTO users(username, pass_hash, salt, display_name, role, email) "
        "VALUES (?,?,?,?,?,?)",
        (username, pass_hash, salt, display_name or None, role,
         (email or "").strip().lower() or None))
    conn.commit()
    return cur.lastrowid


def get_user_by_username(conn, username: str) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM users WHERE username=?",
                        (username,)).fetchone()


def get_user_by_id(conn, user_id: int) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM users WHERE id=?",
                        (user_id,)).fetchone()


def list_users(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT id, username, display_name, role, active, created_at "
        "FROM users ORDER BY id").fetchall()
    return [dict(r) for r in rows]


def set_user_active(conn, user_id: int, active: bool) -> None:
    conn.execute("UPDATE users SET active=? WHERE id=?", (int(active), user_id))
    conn.commit()


def set_user_password(conn, user_id: int, pass_hash: str, salt: str) -> None:
    conn.execute("UPDATE users SET pass_hash=?, salt=? WHERE id=?",
                 (pass_hash, salt, user_id))
    conn.commit()


def user_count(conn) -> int:
    return conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]

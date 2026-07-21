"""Shared workflow logic — one code path for both the CLI and the web screen.

Keeps the four steps (ingest → plan → approve → reconcile) in one place so the
command line and the browser can never drift apart. Each function returns plain
data (dicts/objects), never prints, so the caller decides how to show it.
"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from . import storage
from .config import settings
from .money import quantize
from .pipeline import ingest
from .planning import build_plan, render_plan_text


def list_inputs() -> dict:
    """What's sitting in the data folder, grouped by kind — WITHOUT parsing.

    The home screen calls this on every view, so it must be instant: it only
    looks at filenames (classify is name-based), never opens the workbooks or
    the 120-page PDF. The real parsing happens in make_plan / run_reconcile.
    """
    import glob

    from .pipeline import _is_junk, classify, load_roles

    files = [f for f in glob.glob(str(settings.data_dir / "*"))
             if not Path(f).is_dir() and not _is_junk(f)]
    pins = load_roles(settings.data_dir)
    statement = next((f for f in files if classify(f) == "statement"), None)
    cashbook = next((f for f in files if classify(f) == "cashbook"), None)
    adhoc = [f for f in files if classify(f) == "adhoc"]
    unknown = [f for f in files if classify(f) == "unknown"
               and Path(f).suffix.lower() in (".xlsx", ".xls", ".pdf", ".csv")]

    # Every input file with its resolved role and whether a human pinned it.
    # The UI uses this to draw a role picker per file (no naming needed).
    catalog = []
    for f in sorted(files):
        name = Path(f).name
        catalog.append({
            "name": name,
            "role": classify(f),          # statement|cashbook|adhoc|ignore|unknown
            "pinned": name in pins,       # True = the human chose it explicitly
        })
    return {
        "statement_file": statement,
        "statement_present": statement is not None,
        "cashbook_present": cashbook is not None,
        "cashbook_file": cashbook,
        "adhoc_files": adhoc,
        "unknown_files": unknown,
        "files": catalog,
    }


def set_roles(assignments: dict) -> dict:
    """Pin files to roles (the human's explicit choice, overriding the name
    guess). `assignments` maps bare filename -> role. A role of "auto" (or any
    value not in VALID_ROLES) clears the pin, handing the file back to guessing.
    Returns the merged role map."""
    from .pipeline import ROLES_FILE, VALID_ROLES, load_roles

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    roles = load_roles(settings.data_dir)
    for raw_name, role in (assignments or {}).items():
        name = Path(str(raw_name)).name          # strip any path tricks
        if not name:
            continue
        if role in VALID_ROLES:
            roles[name] = role
        else:                                    # "auto"/unknown clears the pin
            roles.pop(name, None)
    (settings.data_dir / ROLES_FILE).write_text(
        json.dumps(roles, indent=2), encoding="utf-8")
    return roles


def clear_role(name: str) -> None:
    """Forget a file's pin — used when the file is removed."""
    from .pipeline import ROLES_FILE, load_roles

    bare = Path(str(name)).name
    roles = load_roles(settings.data_dir)
    if bare in roles:
        roles.pop(bare, None)
        (settings.data_dir / ROLES_FILE).write_text(
            json.dumps(roles, indent=2), encoding="utf-8")


def make_plan(with_ai: bool = True, feedback: str | None = None,
              history: list | None = None) -> dict:
    """Build the draft plan, save it UNAPPROVED, return its text + id.
    `feedback` is the human's reply to the previous draft; `history` is the
    running discussion thread so far — together they let each rebuild build on
    the last instead of starting fresh. The updated thread is returned so the
    caller can persist it for the next round."""
    bundle = ingest(settings.data_dir)
    plan = build_plan(bundle, with_ai=with_ai, feedback=feedback, history=history)
    conn = storage.connect()
    run_id = storage.create_run(conn, label="plan")
    plan_id = storage.save_plan(conn, run_id,
                                json.dumps(plan.to_dict(), default=str))
    return {"plan_id": plan_id, "text": render_plan_text(plan),
            "approved": False, "thread": plan.messages}


def approve_plan() -> dict:
    conn = storage.connect()
    plan_id = storage.approve_latest_plan(conn, approved_by="user")
    return {"plan_id": plan_id, "approved": plan_id is not None}


def plan_status() -> dict:
    """Is there a plan, and is it approved? (drives the UI gate)."""
    conn = storage.connect()
    row = storage.latest_plan(conn)
    if row is None:
        return {"exists": False, "approved": False, "plan_id": None}
    return {"exists": True, "approved": bool(row["approved"]),
            "plan_id": row["id"]}


def _data_signature() -> str:
    """A cheap fingerprint of the data folder: name, size and mtime of each
    file. Changes whenever a file is added, removed or edited — so a cache
    keyed on it can never serve stale periods."""
    import hashlib
    parts = []
    for p in sorted(Path(settings.data_dir).glob("*")):
        if p.is_file():
            st = p.stat()
            parts.append(f"{p.name}:{st.st_size}:{int(st.st_mtime)}")
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def available_periods() -> dict:
    """The months (YYYY-MM) actually present in the data, so the UI can offer a
    range to reconcile within and default to the full detected span.

    CACHED: this used to re-ingest every file on every call — ~8 minutes on the
    real folder — which made the UI's month picker time out and come back empty.
    The answer only changes when the files do, so it is cached against a
    signature of the folder.
    """
    from .dates import period_key

    cache_file = settings.output_dir / "_periods_cache.json"
    sig = _data_signature()
    if cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if cached.get("signature") == sig:
                return cached["result"]
        except Exception:  # noqa: BLE001 — a corrupt cache just means recompute
            pass

    bundle = ingest(settings.data_dir)
    seen: set[str] = set()
    for ln in bundle.statement_lines:
        p = period_key(ln.date)
        if p:
            seen.add(p)
    if bundle.cashbook:
        for e in bundle.cashbook.entries:
            p = period_key(e.date)
            if p:
                seen.add(p)
    periods = sorted(seen)
    result = {"periods": periods,
              "from": periods[0] if periods else None,
              "to": periods[-1] if periods else None}
    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps({"signature": sig, "result": result}),
                              encoding="utf-8")
    except Exception:  # noqa: BLE001 — failing to cache must not fail the call
        pass
    return result


def _apply_period_window(bundle, period_from: str | None,
                         period_to: str | None):
    """Drop every bank line / cashbook entry outside [from, to] (inclusive,
    YYYY-MM) IN PLACE.

    Crucially, entries dated BEFORE the window are not simply discarded — their
    net effect is rolled up and returned as a carry-forward, so the opening
    balance at the window's start reflects them. Otherwise a legitimate prior
    entry (e.g. a 2024 cashbook payment) would silently inflate the closing
    balance. Entries AFTER the window are pure future and just dropped.

    Returns (lo, hi, bank_carry, cashbook_carry), or None if no window.
    """
    if not (period_from and period_to):
        return None
    from .dates import period_key
    lo, hi = sorted((period_from, period_to))
    Z = Decimal("0")

    def bucket(d) -> str:
        p = period_key(d)
        if p is None:
            return "drop"          # undated: cannot place in time, exclude
        if p < lo:
            return "before"        # prior period: roll into the opening
        if p > hi:
            return "after"         # future: drop, does not affect this window
        return "in"

    bank_carry = Z
    kept_bank = []
    for ln in bundle.statement_lines:
        b = bucket(ln.date)
        if b == "in":
            kept_bank.append(ln)
        elif b == "before":
            bank_carry += ln.amount
    bundle.statement_lines = kept_bank

    cb_carry = Z
    if bundle.cashbook:
        kept_cb = []
        for e in bundle.cashbook.entries:
            b = bucket(e.date)
            if b == "in":
                kept_cb.append(e)
            elif b == "before":
                cb_carry += e.amount
        bundle.cashbook.entries = kept_cb

    return (lo, hi, quantize(bank_carry), quantize(cb_carry))


def run_reconcile(period_from: str | None = None,
                  period_to: str | None = None,
                  ai_review: bool = False) -> dict:
    """Full deterministic run — REFUSES unless a plan is approved. Returns a
    summary dict with both the new month-by-month results AND the legacy
    tieout structure for backward compatibility with the dashboard.

    `period_from`/`period_to` (YYYY-MM) hard-bound the run: anything dated
    outside the window is dropped before any maths, so out-of-range months
    (e.g. a stray December from the prior year) are excluded entirely."""
    from .anomaly import run_all
    from .batch import salary_section
    from .matching import cashbook_rows, reconcile, check_partition
    from .orchestrator import run_orchestrated_reconciliation
    from .report import write_report, default_output_path
    from .tieout import build_tieout

    conn = storage.connect()
    row = storage.latest_plan(conn)
    if row is None or not row["approved"]:
        return {"ok": False,
                "error": "No approved plan. Build a plan, review it, then approve "
                         "it before reconciling."}

    bundle = ingest(settings.data_dir)
    window = _apply_period_window(bundle, period_from, period_to)
    rows = cashbook_rows(bundle.cashbook.entries) if bundle.cashbook else []

    # --- NEW: Run the orchestrated month-by-month reconciliation ---
    bank_opening = bundle.statement_header.get("opening", Decimal("0")) or Decimal("0")
    cashbook_opening = (bundle.cashbook.opening if bundle.cashbook
                        and bundle.cashbook.opening is not None else Decimal("0"))
    # Roll pre-window movement into the opening balances, so windowing to a
    # later start does not silently drop (and thereby distort) prior entries.
    if window:
        bank_opening = quantize(bank_opening + window[2])
        cashbook_opening = quantize(cashbook_opening + window[3])
    year_summary = run_orchestrated_reconciliation(
        bank_lines=bundle.statement_lines,
        cashbook_entries=bundle.cashbook.entries if bundle.cashbook else [],
        bank_opening_balance=bank_opening,
        cashbook_opening_balance=cashbook_opening,
        # OFF by default: reconciliation is pure arithmetic and must never wait
        # on the network. Turn it on to have the AI audit the rule-based reason
        # tags (one call per month). If the key is missing or the call fails,
        # itemise.py silently keeps the deterministic tags either way.
        ai_review=ai_review,
        # The supporting schedules anchor the batch matching (their totals tie a
        # bank outflow to a cashbook outflow). Windowing already dropped any that
        # fall outside the period.
        adhoc_tables=bundle.adhoc_tables,
    )

    # --- LEGACY: Still run the flat matching + tieout for backward compat ---
    result = reconcile(bundle.statement_lines, rows)
    as_of = max((l.date for l in bundle.statement_lines), default=date.today())
    exceptions = run_all(bundle, result, rows, as_of=as_of)

    run_id = storage.create_run(conn, label="reconcile")
    storage.save_bank_lines(conn, run_id, bundle.statement_lines)
    if bundle.cashbook:
        storage.save_cashbook_entries(conn, run_id, bundle.cashbook.entries)
    storage.save_matches(conn, run_id, result.matches)
    storage.save_exceptions(conn, run_id, exceptions)

    salary = salary_section(bundle)
    tie = build_tieout(bundle, result, rows)
    report_path = write_report(bundle, result, exceptions, rows,
                               default_output_path(), salary=salary, tieout=tie,
                               year_summary=year_summary)

    # one honest line per month: take the strongest option's verdict
    _rank = {"EXACT": 0, "INDIVIDUAL": 1, "NEAR": 2, "NOT_FOUND": 3}
    salary_lines, salary_months = [], []
    for sec in salary:
        best = min(sec["options"],
                   key=lambda o: _rank.get(o["verdict_code"], 9))
        salary_lines.append(f"{sec['period']}: {best['verdict']}")
        salary_months.append({
            "period": sec["period"],
            "verdict": best["verdict_code"],
            "support_total": str(best["support_total"]),
            "off_by": str(best.get("bulk_off_by") or "0"),
            "pct_matched": str(best.get("pct_matched") or "0"),
        })

    by_kind: dict[str, int] = {}
    for e in exceptions:
        by_kind[e.kind] = by_kind.get(e.kind, 0) + 1

    # --- Build the new month-by-month output for the API ---
    monthly_output = []
    for m in year_summary.monthly_results:
        monthly_output.append({
            "period": m.period,
            "status": m.status,
            "bank_opening": str(m.bank_opening),
            "bank_closing": str(m.bank_closing),
            "bank_credits": str(m.bank_credits),
            "bank_debits": str(m.bank_debits),
            "bank_net": str(m.bank_net),
            "cashbook_opening": str(m.cashbook_opening),
            "cashbook_closing": str(m.cashbook_closing),
            "cashbook_credits": str(m.cashbook_credits),
            "cashbook_debits": str(m.cashbook_debits),
            "cashbook_net": str(m.cashbook_net),
            "adjusted_bank_balance": str(m.adjusted_bank_balance),
            "adjusted_cashbook_balance": str(m.adjusted_cashbook_balance),
            "variance": str(m.variance),
            "unrecorded_bank_credits": str(m.unrecorded_bank_credits),
            "unrecorded_bank_debits": str(m.unrecorded_bank_debits),
            "outstanding_deposits": str(m.outstanding_deposits),
            "outstanding_payments": str(m.outstanding_payments),
            "matched_count": m.matched_count,
            "unmatched_bank_count": m.unmatched_bank_count,
            "unmatched_cashbook_count": m.unmatched_cashbook_count,
            "match_rate": m.match_rate,
            "bank_line_count": m.bank_line_count,
            "cashbook_line_count": m.cashbook_line_count,
            "difference": str(m.difference),
            "explained_total": str(m.explained_total),
            "unreconciled_variance": str(m.unreconciled_variance),
            "reconciling_groups": m.reconciling_groups,
            "needs_confirmation_count": m.needs_confirmation_count,
            # Section H: every transaction causing the gap, + the unexplained rest
            "reconciling_items": m.reconciling_items,
            "variance_residual": str(m.variance_residual),
            "variance_items": [
                {"group": vi.group, "description": vi.description,
                 "amount": str(vi.amount), "root_cause": vi.root_cause,
                 "action_required": vi.action_required}
                for vi in m.variance_items
            ],
            "narrative": m.narrative,
            "action_plan": m.action_plan,
        })

    out = {
        "ok": True,
        "run_id": run_id,
        "window": {"from": window[0], "to": window[1]} if window else None,
        "partition_holds": check_partition(result, bundle.statement_lines, rows),
        "matches": len(result.matches),
        "exceptions": len(exceptions),
        "salary_lines": salary_lines,
        "salary_months": salary_months,
        "exceptions_by_kind": by_kind,
        "report_path": str(report_path),
        # Legacy tieout (for existing dashboard charts)
        "tieout": {
            "opening_difference": str(tie.opening_difference),
            "closing_difference": str(tie.closing_difference),
            "total_difference": str(tie.total_difference),
            "consistent": tie.consistent,
            "months_to_review": tie.months_to_review,
            "months": [{"period": m.period, "bank_net": str(m.bank_net),
                        "books_net": str(m.cashbook_net),
                        "bank_in": str(m.bank_in), "bank_out": str(m.bank_out),
                        "books_in": str(m.cashbook_in),
                        "books_out": str(m.cashbook_out),
                        "difference": str(m.difference),
                        "running": str(m.cumulative_difference),
                        "status": m.status}
                       for m in tie.months],
        },
        # NEW: month-by-month constellation results
        "monthly_results": monthly_output,
        "year_summary": {
            "period_from": year_summary.period_from,
            "period_to": year_summary.period_to,
            "total_months": year_summary.total_months,
            "months_that_tie": year_summary.months_that_tie,
            "months_needing_review": year_summary.months_needing_review,
            "total_variance": str(year_summary.total_variance),
            "arithmetic_consistent": year_summary.arithmetic_consistent,
            "overall_match_rate": year_summary.overall_match_rate,
            "total_matched_lines": year_summary.total_matched_lines,
            "total_lines": year_summary.total_lines,
            "total_difference": str(year_summary.total_difference),
            "total_explained": str(year_summary.total_explained),
            "total_unreconciled_variance": str(year_summary.total_unreconciled_variance),
            "total_needs_confirmation": year_summary.total_needs_confirmation,
            "total_bank_credits": str(year_summary.total_bank_credits),
            "total_bank_debits": str(year_summary.total_bank_debits),
            "total_cashbook_credits": str(year_summary.total_cashbook_credits),
            "total_cashbook_debits": str(year_summary.total_cashbook_debits),
            "gap_convention": "BANK_MINUS_CASHBOOK",
            "gap_breakdown": [
                {
                    "category": b.category,
                    "description": b.description,
                    "item_count": b.item_count,
                    "amount": str(b.amount),
                    "impact_on_gap": str(b.impact_on_gap),
                    "sign_convention": b.sign_convention,
                } for b in getattr(year_summary, "gap_breakdown", [])
            ],
        },
        "top": [{"risk": e.risk_score, "kind": e.kind, "detail": e.detail[:90]}
                for e in exceptions[:10]],
    }
    # archive the summary so past runs stay viewable (money kept as strings)
    storage.save_run_result(conn, run_id, json.dumps(out, default=str))
    return out


def list_runs() -> list[dict]:
    """Every past run, newest first."""
    return storage.list_runs(storage.connect())


def get_run_result(run_id: int) -> dict | None:
    """The stored summary of one past run (or None if it has none)."""
    raw = storage.get_run_result(storage.connect(), run_id)
    return json.loads(raw) if raw else None


def approve_run(run_id: int) -> dict:
    """Pin one run as THE approved version.

    Runs are immutable versions; approving is the human act that makes one of
    them the signed statement. Exactly one run is approved at a time, so there
    is never ambiguity about which figure was accepted. Approving a different
    run supersedes the previous one — the old run is kept, never rewritten, so
    the trail of what was approved when stays intact.
    """
    conn = storage.connect()
    raw = storage.get_run_result(conn, run_id)
    if raw is None:
        return {"ok": False,
                "error": f"Run #{run_id} has no stored result to approve."}
    with conn:
        conn.execute("UPDATE runs SET status='reconciled' WHERE status='approved'")
        conn.execute("UPDATE runs SET status='approved' WHERE id=?", (run_id,))
    return {"ok": True, "approved_run": run_id}

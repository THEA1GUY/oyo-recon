"""Shared workflow logic — one code path for both the CLI and the web screen.

Keeps the four steps (ingest → plan → approve → reconcile) in one place so the
command line and the browser can never drift apart. Each function returns plain
data (dicts/objects), never prints, so the caller decides how to show it.
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from . import storage
from .config import settings
from .pipeline import ingest
from .planning import build_plan, render_plan_text


def list_inputs() -> dict:
    """What's sitting in the data folder, grouped by kind — WITHOUT parsing.

    The home screen calls this on every view, so it must be instant: it only
    looks at filenames (classify is name-based), never opens the workbooks or
    the 120-page PDF. The real parsing happens in make_plan / run_reconcile.
    """
    import glob

    from .pipeline import _is_junk, classify

    files = [f for f in glob.glob(str(settings.data_dir / "*"))
             if not Path(f).is_dir() and not _is_junk(f)]
    statement = next((f for f in files if classify(f) == "statement"), None)
    cashbook = next((f for f in files if classify(f) == "cashbook"), None)
    adhoc = [f for f in files if classify(f) == "adhoc"]
    unknown = [f for f in files if classify(f) == "unknown"
               and Path(f).suffix.lower() in (".xlsx", ".xls", ".pdf", ".csv")]
    return {
        "statement_file": statement,
        "statement_present": statement is not None,
        "cashbook_present": cashbook is not None,
        "cashbook_file": cashbook,
        "adhoc_files": adhoc,
        "unknown_files": unknown,
    }


def make_plan(with_ai: bool = True, feedback: str | None = None) -> dict:
    """Build the draft plan, save it UNAPPROVED, return its text + id.
    `feedback` is the human's reply to the previous draft — the AI must take
    it on board when rebuilding."""
    bundle = ingest(settings.data_dir)
    plan = build_plan(bundle, with_ai=with_ai, feedback=feedback)
    conn = storage.connect()
    run_id = storage.create_run(conn, label="plan")
    plan_id = storage.save_plan(conn, run_id,
                                json.dumps(plan.to_dict(), default=str))
    return {"plan_id": plan_id, "text": render_plan_text(plan), "approved": False}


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


def run_reconcile() -> dict:
    """Full deterministic run — REFUSES unless a plan is approved. Returns a
    summary dict (counts, salary tie-outs, report path) or a refusal."""
    from .anomaly import run_all
    from .batch import salary_section
    from .matching import cashbook_rows, reconcile, check_partition
    from .report import write_report, default_output_path
    from .tieout import build_tieout

    conn = storage.connect()
    row = storage.latest_plan(conn)
    if row is None or not row["approved"]:
        return {"ok": False,
                "error": "No approved plan. Build a plan, review it, then approve "
                         "it before reconciling."}

    bundle = ingest(settings.data_dir)
    rows = cashbook_rows(bundle.cashbook.entries) if bundle.cashbook else []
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
    tie = build_tieout(bundle)
    report_path = write_report(bundle, result, exceptions, rows,
                               default_output_path(), salary=salary, tieout=tie)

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

    out = {
        "ok": True,
        "run_id": run_id,
        "partition_holds": check_partition(result, bundle.statement_lines, rows),
        "matches": len(result.matches),
        "exceptions": len(exceptions),
        "salary_lines": salary_lines,
        "salary_months": salary_months,
        "exceptions_by_kind": by_kind,
        "report_path": str(report_path),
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

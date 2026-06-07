"""Command-line entry point.

Workflow (approval-gated):
    python -m oyorecon.cli ingest      # show what was parsed
    python -m oyorecon.cli plan        # facts + AI-discovered discrepancies -> saved draft
    python -m oyorecon.cli approve      # a human approves the latest plan
    python -m oyorecon.cli reconcile   # REFUSES unless a plan is approved
    python -m oyorecon.cli brief        # plain-English narration of the plan
"""
from __future__ import annotations

import sys
from datetime import date

from . import storage
from .config import settings
from .pipeline import ingest
from .planning import build_plan, render_plan_text


def _utf8():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass


def cmd_ingest() -> None:
    bundle = ingest(settings.data_dir)
    print(f"statement: {len(bundle.statement_lines)} lines ({bundle.statement_file})")
    if bundle.cashbook:
        print(f"cashbook:  {len(bundle.cashbook.entries)} entries, "
              f"{len(bundle.cashbook.categories)} categories")
    print(f"adhoc:     {len(bundle.adhoc_tables)} tables from "
          f"{len(bundle.adhoc_files)} files")
    if bundle.unknown_files:
        print(f"unknown:   {bundle.unknown_files}")


def cmd_plan() -> None:
    """Build the draft plan (facts + AI discovery, every number verified) and save
    it as UNAPPROVED. Nothing reconciles until it's approved."""
    bundle = ingest(settings.data_dir)
    plan = build_plan(bundle, with_ai=True)
    conn = storage.connect()
    run_id = storage.create_run(conn, label="plan")
    plan_id = storage.save_plan(conn, run_id, __import__("json").dumps(plan.to_dict(),
                                default=str))
    print(render_plan_text(plan))
    print(f"\nplan #{plan_id} saved (UNAPPROVED). Review/edit, then run:")
    print("    python -m oyorecon.cli approve")


def cmd_approve() -> None:
    conn = storage.connect()
    plan_id = storage.approve_latest_plan(conn, approved_by="user")
    if plan_id is None:
        print("No plan to approve. Run `plan` first.")
    else:
        print(f"plan #{plan_id} APPROVED. You can now run `reconcile`.")


def cmd_brief() -> None:
    from .ai import ai_available, narrate_plan
    plan_text = render_plan_text(build_plan(ingest(settings.data_dir), with_ai=False))
    if not ai_available():
        print("(no OPENAI_API_KEY — factual plan only)\n")
        print(plan_text)
        return
    print(narrate_plan(plan_text))


def cmd_reconcile() -> None:
    """Full deterministic run — but ONLY if a plan has been approved."""
    from .anomaly import run_all
    from .matching import cashbook_rows, reconcile, check_partition

    conn = storage.connect()
    row = storage.latest_plan(conn)
    if row is None or not row["approved"]:
        print("REFUSED: no approved plan. Run `plan`, review it, then `approve` "
              "before reconciling.")
        return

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

    from .batch import salary_section
    salary = salary_section(bundle)

    from .report import write_report, default_output_path
    report_path = write_report(bundle, result, exceptions, rows,
                               default_output_path(), salary=salary)

    print(f"run #{run_id} | partition holds: "
          f"{check_partition(result, bundle.statement_lines, rows)}")
    print(f"matches: {len(result.matches)} | exceptions: {len(exceptions)}")
    if salary:
        for sec in salary:
            best = min((o["bulk_off_by"] for o in sec["options"]
                        if o["bulk_off_by"] is not None), default=None)
            tie = f"ties to a bulk transfer (off ₦{best})" if best is not None \
                else "no bulk transfer match"
            print(f"salary {sec['period']}: {len(sec['options'])} source(s), {tie}")
    print(f"report: {report_path}")
    print("\nTOP 10 TO REVIEW:")
    for e in exceptions[:10]:
        print(f"  [{e.risk_score:3}] {e.kind:16} {e.detail[:72]}")


_COMMANDS = {"ingest": cmd_ingest, "plan": cmd_plan, "approve": cmd_approve,
             "brief": cmd_brief, "reconcile": cmd_reconcile}


def main(argv: list[str] | None = None) -> int:
    _utf8()
    argv = argv if argv is not None else sys.argv[1:]
    cmd = argv[0] if argv else "plan"
    fn = _COMMANDS.get(cmd)
    if fn is None:
        print(__doc__)
        return 1
    fn()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

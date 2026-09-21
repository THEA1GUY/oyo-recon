"""Command-line entry point.

Workflow (approval-gated):
    python -m oyorecon.cli ingest      # show what was parsed
    python -m oyorecon.cli plan        # facts + AI-discovered discrepancies -> saved draft
    python -m oyorecon.cli approve      # a human approves the latest plan
    python -m oyorecon.cli reconcile   # REFUSES unless a plan is approved
    python -m oyorecon.cli brief        # plain-English narration of the plan
    python -m oyorecon.cli accountant  # the AI accountant runs the engagement
                                       # (plans first, may ask you questions)
    python -m oyorecon.cli ask "..."   # ask the accountant one question
"""
from __future__ import annotations

import sys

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
    from . import service
    out = service.make_plan(with_ai=True)
    print(out["text"])
    print(f"\nplan #{out['plan_id']} saved (UNAPPROVED). Review/edit, then run:")
    print("    python -m oyorecon.cli approve")


def cmd_approve() -> None:
    from . import service
    out = service.approve_plan()
    if out["plan_id"] is None:
        print("No plan to approve. Run `plan` first.")
    else:
        print(f"plan #{out['plan_id']} APPROVED. You can now run `reconcile`.")


def cmd_brief() -> None:
    from .ai import ai_available, narrate_plan
    plan_text = render_plan_text(build_plan(ingest(settings.data_dir), with_ai=False))
    if not ai_available():
        print("(no AI key — factual plan only)\n")
        print(plan_text)
        return
    print(narrate_plan(plan_text))


def cmd_reconcile() -> None:
    """Full deterministic run — but ONLY if a plan has been approved."""
    from . import service
    out = service.run_reconcile()
    if not out["ok"]:
        print(f"REFUSED: {out['error']}")
        return

    print(f"run #{out['run_id']} | partition holds: {out['partition_holds']}")
    print(f"matches: {out['matches']} | exceptions: {out['exceptions']}")

    t = out.get("tieout")
    if t:
        print("\nRECONCILIATION STATEMENT (books vs bank):")
        from .money import format_money
        print(f"  opening gap: {format_money(t['opening_difference'])}  ->  "
              f"closing gap: {format_money(t['closing_difference'])}")
        print(f"  every unit of the gap accounted for (math consistent): "
              f"{t['consistent']}")
        print(f"  months that tie vs need review: "
              f"{sum(1 for m in t['months'] if m['status'] == 'TIES')} tie / "
              f"{t['months_to_review']} review")
        for m in t["months"]:
            flag = "OK " if m["status"] == "TIES" else (
                "   " if m["status"] in ("NO_BANK", "NO_CASHBOOK") else ">> ")
            print(f"    {flag}{m['period']}  books {m['books_net']:>16}  "
                  f"bank {m['bank_net']:>16}  gap {m['difference']:>15}  {m['status']}")

    for line in out["salary_lines"]:
        print(f"salary {line}")
    print(f"report: {out['report_path']}")
    print("\nTOP 10 TO REVIEW:")
    for e in out["top"]:
        print(f"  [{e['risk']:3}] {e['kind']:16} {e['detail'][:72]}")


def _ask_on_terminal(question: str) -> str:
    """The accountant's line to the human: print the question, wait for typing."""
    print("\n" + "=" * 64)
    print("THE ACCOUNTANT NEEDS YOU:")
    print(question)
    print("=" * 64)
    try:
        answer = input("your answer (press Enter to skip)> ").strip()
    except EOFError:
        answer = ""
    return answer or "(the human gave no answer — treat as an open question)"


def _print_progress(p: dict) -> None:
    """Live line per tool call, printed as the engagement runs -- an 80-turn
    session should not look frozen until the final report. The one-time Jev
    summary (fired before the AI's own loop starts) prints as its own line,
    not folded into the per-turn feed below it."""
    if p.get("kind") == "jev_summary":
        cats = ", ".join(f"{k} ({v})" for k, v in (p.get("by_category") or {}).items())
        print(f"  [jev] auto-resolved {p['auto_resolved']} of "
             f"{p['candidates_considered']} candidate pair(s)"
             + (f" — {cats}" if cats else ""))
        return
    line = f"  [turn {p['turn']:>2}] {p['tool']}"
    lf = p.get("latest_finding")
    if lf:
        line += f" -> {lf['severity'].upper()}: {lf['title']}"
    elif p["tool"] in ("explain_item", "explain_group"):
        line += f" (explained so far: {p['explained']})"
    print(line)


def cmd_accountant() -> None:
    """The AI accountant performs the whole engagement with code as its tools.
    It proposes its plan first and can ask YOU questions mid-work (answer in
    this window). Every number it cites is checked against what the tools
    actually returned; the full tool log is the audit trail. Saved to
    output/accountant_report.txt."""
    from .accountant import render_report_text, run_accountant
    ask = _ask_on_terminal if sys.stdin.isatty() else None
    rep = run_accountant(ask_fn=ask, on_progress=_print_progress)
    text = render_report_text(rep)
    print(text)
    out = settings.output_dir / "accountant_report.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"\nsaved: {out}")


def cmd_ask(question: str) -> int:
    """Ask the AI accountant one question about the records. It investigates
    with the code-checked tools (search, proofs, tie-out) before answering."""
    from .accountant import render_report_text, run_accountant
    if not question.strip():
        print('usage: python -m oyorecon.cli ask "your question here"')
        return 1
    ask = _ask_on_terminal if sys.stdin.isatty() else None
    rep = run_accountant(ask_fn=ask, question=question)
    print(render_report_text(rep))
    return 1 if rep.error else 0


_COMMANDS = {"ingest": cmd_ingest, "plan": cmd_plan, "approve": cmd_approve,
             "brief": cmd_brief, "reconcile": cmd_reconcile,
             "accountant": cmd_accountant}


def _cmd_user(argv: list[str]) -> int:
    """Admin accounts for the hosted box: add/list/disable/enable/password."""
    from . import auth, storage

    if not argv:
        print("usage: python -m oyorecon.cli user "
              "<add|list|disable|enable|password> ...")
        return 1
    conn = storage.connect()
    action = argv[0]
    if action == "list":
        for u in storage.list_users(conn):
            state = "active" if u["active"] else "DISABLED"
            print(f"  {u['id']:>3}  {u['username']:<20} {state:<8} "
                  f"{u['role']:<7} {u['display_name'] or ''}")
        return 0
    if action == "add" and len(argv) >= 2:
        username = argv[1].strip().lower()
        opts = dict(a.split("=", 1) for a in argv[2:] if "=" in a)
        password = opts.get("password", "")
        if not password:
            print("add needs --password=X (min 8 characters)")
            return 1
        if len(password) < 8:
            print("password must be at least 8 characters")
            return 1
        role = "admin" if "--admin" in argv[2:] else "member"
        pass_hash, salt = auth.hash_password(password)
        try:
            uid = storage.create_user(conn, username, pass_hash, salt,
                                      role=role, display_name=opts.get("name", ""))
        except Exception as e:  # noqa: BLE001 — duplicate username, mostly
            print(f"could not add {username}: {e}")
            return 1
        print(f"user #{uid} '{username}' added ({role})")
        return 0
    if action in ("disable", "enable") and len(argv) >= 2:
        username = argv[1].strip().lower()
        user = storage.get_user_by_username(conn, username)
        if user is None:
            print(f"no user named '{username}'")
            return 1
        storage.set_user_active(conn, user["id"], action == "enable")
        print(f"'{username}' {action}d")
        return 0
    if action == "password" and len(argv) >= 2:
        username = argv[1].strip().lower()
        opts = dict(a.split("=", 1) for a in argv[2:] if "=" in a)
        password = opts.get("password", "")
        if len(password) < 8:
            print("password must be at least 8 characters")
            return 1
        user = storage.get_user_by_username(conn, username)
        if user is None:
            print(f"no user named '{username}'")
            return 1
        pass_hash, salt = auth.hash_password(password)
        storage.set_user_password(conn, user["id"], pass_hash, salt)
        print(f"password changed for '{username}'")
        return 0
    print("usage: python -m oyorecon.cli user "
          "<add|list|disable|enable|password> ...")
    return 1


def main(argv: list[str] | None = None) -> int:
    _utf8()
    argv = argv if argv is not None else sys.argv[1:]
    cmd = argv[0] if argv else "plan"
    if cmd == "ask":
        return cmd_ask(" ".join(argv[1:]))
    if cmd == "user":
        return _cmd_user(argv[1:])
    fn = _COMMANDS.get(cmd)
    if fn is None:
        print(__doc__)
        return 1
    fn()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

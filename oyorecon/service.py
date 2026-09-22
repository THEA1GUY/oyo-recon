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

from . import problems, storage
from .config import settings
from .money import quantize
from .pipeline import ingest
from .planning import build_plan, render_plan_text


def user_data_dir(user_id: int | None = None) -> Path:
    """The data folder this user works in.

    Web users get private folders (data/<username>/); the CLI and legacy paths
    (user_id None) keep the shared base folder.
    """
    if user_id is None:
        return settings.data_dir
    user = storage.get_user_by_id(storage.connect(), user_id)
    if user is None:
        return settings.data_dir
    return settings.data_dir / user["username"]


def user_output_dir(user_id: int | None = None) -> Path:
    """The output folder for this user's generated reports and caches."""
    if user_id is None:
        return settings.output_dir
    user = storage.get_user_by_id(storage.connect(), user_id)
    if user is None:
        return settings.output_dir
    return settings.output_dir / user["username"]


def list_inputs(user_id: int | None = None) -> dict:
    """What's sitting in the data folder, grouped by kind — WITHOUT parsing.

    The home screen calls this on every view, so it must be instant: it only
    looks at filenames (classify is name-based), never opens the workbooks or
    the 120-page PDF. The real parsing happens in make_plan / run_reconcile.
    """
    import glob

    from .pipeline import _is_junk, classify, load_roles

    data_dir = user_data_dir(user_id)
    files = [f for f in glob.glob(str(data_dir / "*"))
             if not Path(f).is_dir() and not _is_junk(f)]
    pins = load_roles(data_dir)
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
    # Pre-flight flags so the home screen can surface duplicate / mislabelled
    # files BEFORE any AI or parsing. The mislabelled check opens each TO BANK /
    # WAGES workbook, so with a full year of files this is ~0.5s — too slow to
    # redo on every /api/state. Cache it against the folder fingerprint.
    pf = _preflight_cached(data_dir, statement, cashbook)
    return {
        "statement_file": statement,
        "statement_present": statement is not None,
        "cashbook_present": cashbook is not None,
        "cashbook_file": cashbook,
        "adhoc_files": adhoc,
        "unknown_files": unknown,
        "files": catalog,
        "preflight": {
            "ok": pf.ok,
            "flags": [{"kind": fl.kind, "severity": fl.severity,
                       "message": fl.message, "files": fl.files,
                       "month": fl.month} for fl in pf.flags],
        },
    }


def set_roles(assignments: dict, user_id: int | None = None) -> dict:
    """Pin files to roles (the human's explicit choice, overriding the name
    guess). `assignments` maps bare filename -> role. A role of "auto" (or any
    value not in VALID_ROLES) clears the pin, handing the file back to guessing.
    Returns the merged role map."""
    from .pipeline import ROLES_FILE, VALID_ROLES, load_roles

    data_dir = user_data_dir(user_id)
    data_dir.mkdir(parents=True, exist_ok=True)
    roles = load_roles(data_dir)
    for raw_name, role in (assignments or {}).items():
        name = Path(str(raw_name)).name          # strip any path tricks
        if not name:
            continue
        if role in VALID_ROLES:
            roles[name] = role
        else:                                    # "auto"/unknown clears the pin
            roles.pop(name, None)
    (data_dir / ROLES_FILE).write_text(
        json.dumps(roles, indent=2), encoding="utf-8")
    return roles


def clear_role(name: str, user_id: int | None = None) -> None:
    """Forget a file's pin — used when the file is removed."""
    from .pipeline import ROLES_FILE, load_roles

    data_dir = user_data_dir(user_id)
    bare = Path(str(name)).name
    roles = load_roles(data_dir)
    if bare in roles:
        roles.pop(bare, None)
        (data_dir / ROLES_FILE).write_text(
            json.dumps(roles, indent=2), encoding="utf-8")


def add_custom_instruction(text: str, user_id: int | None = None) -> dict:
    """Save one standing instruction. Routed by Jev (investigation_note vs.
    jev_classifier); an unroutable instruction (no key, network down) is
    kept as investigation_note -- the safe default, since every saved
    instruction is investigation context regardless of kind, and that
    never needs Jev to be true.

    Replaces the old pre-run plan-and-approve briefing: nothing here blocks
    a run, and a saved instruction applies to every future run on this
    data folder until disabled."""
    from . import jev
    from .pipeline import load_instructions, save_instructions

    text = (text or "").strip()
    if not text:
        return {"ok": False, "error": "Instruction text is empty."}
    data_dir = user_data_dir(user_id)
    instructions = load_instructions(data_dir)

    routed = jev.route_custom_instruction(text)
    kind = routed["kind"] if routed and routed["kind"] in ("investigation_note", "jev_classifier") \
        else "investigation_note"
    next_id = max([i.get("id", 0) for i in instructions], default=0) + 1
    entry = {
        "id": next_id, "text": text, "kind": kind,
        "label": f"custom_{next_id}" if kind == "jev_classifier" else None,
        "active": True, "created_at": date.today().isoformat(),
    }
    instructions.append(entry)
    save_instructions(data_dir, instructions)
    return {"ok": True, "instruction": entry}


def list_custom_instructions(user_id: int | None = None) -> list:
    from .pipeline import load_instructions
    return load_instructions(user_data_dir(user_id))


def set_custom_instruction_active(instruction_id: int, active: bool,
                                  user_id: int | None = None) -> dict:
    """Soft-disable (or re-enable) a saved instruction -- kept, not deleted,
    so a rule can be turned back on without retyping it."""
    from .pipeline import load_instructions, save_instructions

    data_dir = user_data_dir(user_id)
    instructions = load_instructions(data_dir)
    found = False
    for i in instructions:
        if i.get("id") == instruction_id:
            i["active"] = active
            found = True
            break
    if not found:
        return {"ok": False, "error": f"no instruction #{instruction_id}"}
    save_instructions(data_dir, instructions)
    return {"ok": True}


def make_plan(with_ai: bool = True, feedback: str | None = None,
              history: list | None = None,
              period_from: str | None = None,
              period_to: str | None = None,
              user_id: int | None = None) -> dict:
    """Build the draft plan, save it UNAPPROVED, return its text + id.
    `feedback` is the human's reply to the previous draft; `history` is the
    running discussion thread so far — together they let each rebuild build on
    the last instead of starting fresh. The updated thread is returned so the
    caller can persist it for the next round.

    `period_from`/`period_to` scope the plan to the months the human chose
    BEFORE planning. Without them the planner described the whole dataset and
    the human approved a plan for months the run then narrowed — the approved
    plan and the executed work disagreed.
    """
    bundle = _ingest_cached(user_id)
    if period_from or period_to:
        bundle = _window_safe_bundle(bundle)
        _apply_period_window(bundle, period_from, period_to, user_id)
    plan = build_plan(bundle, with_ai=with_ai, feedback=feedback, history=history)
    conn = storage.connect()
    # Reuse the run in progress — one run carries the whole upload → plan →
    # approve → reconcile lifecycle. A fresh draft is created only when there is
    # no active run (or the last one is already reconciled).
    run_id = storage.get_or_create_active_run(conn, user_id, label="plan")
    plan_id = storage.save_plan(conn, run_id,
                                json.dumps(plan.to_dict(), default=str))
    return {"plan_id": plan_id, "text": render_plan_text(plan),
            "approved": False, "thread": plan.messages}


def approve_plan(user_id: int | None = None) -> dict:
    conn = storage.connect()
    plan_id = storage.approve_latest_plan(conn, approved_by="user",
                                          user_id=user_id)
    return {"plan_id": plan_id, "approved": plan_id is not None}


def plan_status(user_id: int | None = None) -> dict:
    """Is there a plan, and is it approved? (drives the UI gate)."""
    conn = storage.connect()
    row = storage.latest_plan(conn, user_id)
    if row is None:
        return {"exists": False, "approved": False, "plan_id": None}
    return {"exists": True, "approved": bool(row["approved"]),
            "plan_id": row["id"]}


# --- workflow lifecycle: one run from upload to reconcile ---------------------

_STAGE_ORDER = ("draft", "planned", "approved", "reconciled")


def _stage(status: str) -> str:
    return "draft" if status in ("open", "", None) else status


def _count_inputs(user_id: int | None = None) -> int:
    from .pipeline import _is_junk
    d = user_data_dir(user_id)
    if not d.exists():
        return 0
    return sum(1 for p in d.glob("*") if p.is_file() and not _is_junk(str(p)))


def workflow_state(user_id: int | None = None) -> dict:
    """The single source of truth for which step the UI shows and what is
    locked. Everything is derived from the one active run's stage."""
    conn = storage.connect()
    run = storage.active_run(conn, user_id)
    stage = _stage(run["status"]) if run else "draft"
    files = _count_inputs(user_id)
    # plan facts come from THIS run's own plan, not the newest plan anywhere —
    # a fresh draft after a finished run must not inherit the old approval.
    prow = storage.plan_for_run(conn, run["id"]) if run else None
    has_plan = prow is not None
    plan_approved = bool(prow and prow["approved"])
    has_result = bool(run and storage.get_run_result(conn, run["id"]))
    # files are editable only before a plan exists — once planned, changing the
    # file set silently invalidates the plan, so it must be an explicit unlock.
    can_edit_files = stage == "draft"
    return {
        "run_id": run["id"] if run else None,
        "stage": stage,
        "file_count": files,
        "can_edit_files": can_edit_files,
        "can_plan": files > 0 and stage in ("draft", "planned", "approved"),
        "can_approve": has_plan and not plan_approved,
        # No longer gated on plan approval -- the plan is optional context
        # for the investigator now, not a precondition to run. Files present
        # and no result yet is the whole requirement; run_reconcile's own
        # preflight check is the real, data-driven gate.
        "can_reconcile": files > 0 and not has_result,
        "has_plan": has_plan,
        "plan_approved": plan_approved,
        "has_result": has_result,
    }


def start_new_run(user_id: int | None = None) -> dict:
    """Archive the run in progress and wipe the workspace — uploaded files,
    role pins, and the plan/reconcile caches — so the next run truly starts
    from nothing. Returns the fresh workflow_state."""
    conn = storage.connect()
    archived = storage.archive_active_run(conn, user_id)

    data_dir = user_data_dir(user_id)
    if data_dir.exists():
        for p in data_dir.glob("*"):
            if p.is_file():
                try:
                    p.unlink()
                except OSError:
                    pass
    out_dir = user_output_dir(user_id)
    for name in ("_last_reconcile.json", "_last_plan.txt", "_plan_thread.json"):
        f = out_dir / name
        if f.exists():
            try:
                f.unlink()
            except OSError:
                pass
    _BUNDLE_CACHE.clear()
    _PREFLIGHT_CACHE.clear()
    return {"ok": True, "archived_run": archived, "workflow": workflow_state(user_id)}


def unlock_files(user_id: int | None = None) -> dict:
    """Re-open the file step after a plan was built: drop the plan (it no longer
    matches whatever files are about to change) and move the run back to draft.
    Refused once a result is stored — that run is history, use New run."""
    conn = storage.connect()
    run = storage.active_run(conn, user_id)
    if run is None:
        return {"ok": True, "workflow": workflow_state(user_id)}
    if storage.get_run_result(conn, run["id"]):
        return {"ok": False,
                "error": "This run is already reconciled. Start a new run to "
                         "change files."}
    storage.drop_plans_for_run(conn, run["id"])
    for name in ("_last_plan.txt", "_plan_thread.json"):
        f = user_output_dir(user_id) / name
        if f.exists():
            try:
                f.unlink()
            except OSError:
                pass
    return {"ok": True, "workflow": workflow_state(user_id)}


def _data_signature(data_dir: Path | None = None) -> str:
    """A cheap fingerprint of the data folder: name, size and mtime of each
    file. Changes whenever a file is added, removed or edited — so a cache
    keyed on it can never serve stale periods."""
    import hashlib
    parts = []
    folder = data_dir or settings.data_dir
    for p in sorted(Path(folder).glob("*")):
        if p.is_file():
            st = p.stat()
            parts.append(f"{p.name}:{st.st_size}:{int(st.st_mtime)}")
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


# Parsing 30 files takes minutes, and every request re-did it — which timed the
# UI out. Cache the parsed bundle, but key it on the FILE FINGERPRINT, never
# blindly: the moment any file is added, removed or edited the signature
# changes, this misses, and we re-parse. So a different dataset can NEVER be
# served the previous one's parse — the safety the fingerprint buys is exactly
# what makes caching allowable here.
_BUNDLE_CACHE: dict = {}

# Same idea for the pre-flight audit: it opens every payroll workbook for the
# mislabelled check (~0.5s on a full year), and /api/state runs it on every
# poll. One entry per folder, keyed on the file fingerprint, so a changed
# folder always re-audits.
_PREFLIGHT_CACHE: dict = {}


def _preflight_cached(data_dir: Path, statement=None, cashbook=None):
    from .preflight import preflight_audit
    key = str(data_dir)
    sig = _data_signature(data_dir)
    hit = _PREFLIGHT_CACHE.get(key)
    if hit and hit[0] == sig:
        return hit[1]
    result = preflight_audit(data_dir, statement, cashbook)
    _PREFLIGHT_CACHE[key] = (sig, result)
    return result


def _ingest_cached(user_id: int | None = None,
                   data_dir: Path | None = None):
    """Ingest, reusing the last parse when the files are unchanged.

    One cache entry per data folder (web users have private folders; the CLI
    shares the base one), so two users can never receive each other's parse.
    """
    folder = data_dir or user_data_dir(user_id)
    sig = _data_signature(folder)
    entry = _BUNDLE_CACHE.get(str(folder))
    if entry is not None and entry["sig"] == sig:
        return entry["bundle"]
    bundle = ingest(folder)
    _BUNDLE_CACHE[str(folder)] = {"sig": sig, "bundle": bundle}
    return bundle


def available_periods(user_id: int | None = None) -> dict:
    """The months (YYYY-MM) actually present in the data, so the UI can offer a
    range to reconcile within and default to the full detected span.

    CACHED: this used to re-ingest every file on every call — ~8 minutes on the
    real folder — which made the UI's month picker time out and come back empty.
    The answer only changes when the files do, so it is cached against a
    signature of the folder.
    """
    from .dates import period_key

    cache_file = user_output_dir(user_id) / "_periods_cache.json"
    sig = _data_signature(user_data_dir(user_id))
    if cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if cached.get("signature") == sig:
                return cached["result"]
        except Exception:  # noqa: BLE001 — a corrupt cache just means recompute
            pass

    bundle = _ingest_cached(user_id)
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


def _window_safe_bundle(bundle):
    """A private copy to trim.

    `_apply_period_window` mutates in place, and `_ingest_cached` hands back a
    SHARED object — so a three-month run permanently trimmed the cache and the
    next run, even a full-year one, silently reconciled 629 bank lines instead
    of 2,608 with no error anywhere. Callers had to remember to copy; one did
    and one did not. Copying is now the caller's single line and the rule is
    stated once, here.
    """
    import copy
    return copy.deepcopy(bundle)


def _apply_period_window(bundle, period_from: str | None,
                         period_to: str | None, user_id: int | None = None):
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

    # The chosen window is a statement of intent: report THIS period. Anything
    # outside it is excluded from the report — but money dated BEFORE the window
    # still changed the balance the period starts from, so it is rolled into the
    # opening rather than deleted. That is arithmetic, not a judgement, and it
    # must never happen quietly: every excluded item is recorded below and
    # surfaced to the user. Nothing here names a date or a client — it reports
    # whatever it actually finds.
    excluded = {"before": [], "after": [], "undated": 0, "rulings": []}

    # A human may have already ruled on an out-of-period record: 'count' it as
    # genuine (roll into the opening) or 'drop' it as a data error (exclude, and
    # leave the opening as the file states). Default is 'count' — the safe,
    # arithmetically correct choice — so money is never dropped unless somebody
    # deliberately said so, on the record.
    try:
        rulings = storage.window_decisions(storage.connect(), user_id)
    except Exception as e:  # noqa: BLE001 — a storage fault must not silently
        rulings = {}        # change the numbers; default to counting, and say so
        excluded["rulings_error"] = f"{type(e).__name__}: {e}"

    def ruling_for(side: str, d) -> str:
        return (rulings.get((side, period_key(d)), {}) or {}).get("decision", "count")

    def note(side: str, where: str, d, amount, decision: str = ""):
        if where == "drop":
            excluded["undated"] += 1
        else:
            excluded[where].append({"side": side, "period": period_key(d),
                                    "amount": str(quantize(amount)),
                                    "decision": decision})

    bank_carry = Z
    kept_bank = []
    for ln in bundle.statement_lines:
        b = bucket(ln.date)
        if b == "in":
            kept_bank.append(ln)
        else:
            d = ruling_for("bank", ln.date) if b == "before" else "excluded"
            note("bank", b, ln.date, ln.amount, d)
            if b == "before" and d == "count":
                bank_carry += ln.amount    # genuine: it set the opening balance
    bundle.statement_lines = kept_bank

    cb_carry = Z
    if bundle.cashbook:
        kept_cb = []
        for e in bundle.cashbook.entries:
            b = bucket(e.date)
            if b == "in":
                kept_cb.append(e)
            else:
                d = ruling_for("cashbook", e.date) if b == "before" else "excluded"
                note("cashbook", b, e.date, e.amount, d)
                if b == "before" and d == "count":
                    cb_carry += e.amount
        bundle.cashbook.entries = kept_cb

    # the rulings actually relied on by THIS run, for the audit trail
    excluded["rulings"] = [
        {"side": s, "period": p, **v} for (s, p), v in rulings.items()
        if any(r["side"] == s and r["period"] == p for r in excluded["before"])]

    bundle.window_excluded = excluded

    # Roll the pre-window movement INTO the bundle's own opening balances, so
    # every consumer downstream (tie-out, variance engine, monthly balances)
    # sees the same corrected starting point. Doing it here — once, at the
    # source — is what stops one report dropping money another one keeps: the
    # tie-out previously read the raw openings and silently lost everything
    # that happened before the window.
    if bank_carry:
        bundle.statement_header["opening"] = quantize(
            (bundle.statement_header.get("opening") or Z) + bank_carry)
    if cb_carry and bundle.cashbook is not None:
        bundle.cashbook.opening = quantize(
            (bundle.cashbook.opening or Z) + cb_carry)

    return (lo, hi, quantize(bank_carry), quantize(cb_carry))


def decide_out_of_window(side: str, period: str, decision: str,
                         reason: str = "", decided_by: str = "user",
                         user_id: int | None = None) -> dict:
    """Record a human's ruling on records outside the chosen period.

    'count' — genuine money that set the opening balance (the default).
    'drop'  — a data error: exclude it and leave the opening as the file states.

    The ruling is stored with who made it and when, and reported on every run
    that relies on it. Excluding money from a statement someone signs is an
    adjustment; it must be traceable to a person, not a click.
    """
    if decision not in ("count", "drop"):
        return {"ok": False, "error": "decision must be 'count' or 'drop'"}
    if decision == "drop" and not (reason or "").strip():
        return {"ok": False,
                "error": "dropping records changes the reported figures — say why"}
    try:
        storage.save_window_decision(storage.connect(), side, period,
                                     decision, reason.strip(), decided_by,
                                     user_id=user_id)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    return {"ok": True, "side": side, "period": period, "decision": decision,
            "note": "re-run the reconciliation for this to take effect"}


def list_out_of_window_decisions(user_id: int | None = None) -> dict:
    """Every ruling in force, for display and for the audit trail."""
    try:
        d = storage.window_decisions(storage.connect(), user_id)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}", "decisions": []}
    return {"ok": True, "decisions": [{"side": s, "period": p, **v}
                                      for (s, p), v in d.items()]}


def _window_notice(bundle, window) -> dict | None:
    """Plain-English account of what the chosen period left out.

    The calendar is the user's intent — so anything outside it is excluded from
    the report. But money dated BEFORE the window still set the balance the
    period opens on, so it is rolled into the opening. That is stated here
    rather than done quietly. Entirely data-driven: it names whatever periods
    and amounts it actually found, never a fixed date.
    """
    ex = getattr(bundle, "window_excluded", None)
    if not window or not ex:
        return None
    before, after = ex.get("before", []), ex.get("after", [])
    if not (before or after or ex.get("undated")):
        return None

    def total(rows):
        return quantize(sum((Decimal(r["amount"]) for r in rows), Decimal("0")))

    msgs = []
    counted = [r for r in before if r.get("decision") != "drop"]
    dropped = [r for r in before if r.get("decision") == "drop"]
    if counted:
        periods = sorted({r["period"] for r in counted if r["period"]})
        msgs.append(
            f"{len(counted)} entr{'y' if len(counted) == 1 else 'ies'} dated before "
            f"{window[0]} ({', '.join(periods)}) totalling {total(counted)} were "
            f"COUNTED — rolled into the opening balance. They are outside the "
            f"period you chose, but they still set the balance it starts from. "
            f"If any is a data error, mark it dropped and it will be excluded.")
    if dropped:
        periods = sorted({r["period"] for r in dropped if r["period"]})
        msgs.append(
            f"{len(dropped)} entr{'y' if len(dropped) == 1 else 'ies'} dated before "
            f"{window[0]} ({', '.join(periods)}) totalling {total(dropped)} were "
            f"DROPPED as a data error by a human ruling — excluded entirely, and "
            f"the opening balance is left exactly as the file states it.")
    if after:
        periods = sorted({r["period"] for r in after if r["period"]})
        msgs.append(
            f"{len(after)} entr{'y' if len(after) == 1 else 'ies'} dated after "
            f"{window[1]} ({', '.join(periods)}) totalling {total(after)} were "
            f"excluded entirely — they belong to a later period.")
    if ex.get("undated"):
        msgs.append(f"{ex['undated']} undated row(s) could not be placed in time "
                    f"and were excluded.")
    # One choice per (side, period) found before the window, so the UI can offer
    # "count it / drop it" per group and show the ruling already in force.
    groups: dict = {}
    for r in before:
        key = (r["side"], r["period"])
        g = groups.setdefault(key, {"side": r["side"], "period": r["period"],
                                    "count": 0, "total": Decimal("0"),
                                    "decision": r.get("decision") or "count"})
        g["count"] += 1
        g["total"] += Decimal(r["amount"])
    choices = [{**g, "total": str(quantize(g["total"]))} for g in groups.values()]

    return {"headline": "Some records fall outside the period you selected",
            "details": msgs,
            # each is a decision a human can make; default 'count' (safe)
            "choices": choices,
            # the rulings this run actually relied on — the audit trail
            "rulings_applied": ex.get("rulings", []),
            "rulings_error": ex.get("rulings_error"),
            "rolled_into_opening": str(total(counted)) if counted else "0",
            "dropped_by_ruling": str(total(dropped)) if dropped else "0",
            "excluded_after": str(total(after)) if after else "0",
            "undated_excluded": ex.get("undated", 0)}


# The categories the statement knows how to name and give an action for. A
# reason that is not one of these is NOT quietly relabelled as routine — it
# becomes "other", which the statement titles "Unclassified — needs a human".
_CATEGORIES = {
    "bank_charge", "direct_credit", "reversal", "timing", "pass_through",
    "opening_difference", "duplicate", "erroneous_payment",
    "unrecorded_credit", "unrecorded_debit",
}


def _category_of(reason: str) -> str:
    """Map a variance reason onto a statement category, or 'other'.

    Reasons are written for humans ("timing — cleared next month"), so only the
    leading clause is meaningful as a key.
    """
    head = (reason or "").split("—")[0].strip().lower()
    key = "_".join(head.split())
    if key in _CATEGORIES:
        return key
    # tolerate plurals/near-misses without inventing a category
    for c in _CATEGORIES:
        if key.startswith(c) or c.startswith(key) and key:
            return c
    return "other"


def _classify_unexplained(item) -> tuple:
    """Deterministic reason + action for one unexplained variance item.

    The engine already classifies many leftovers via the rule table (bank
    charges, reversals, schedule-documented transfers) and via the carry-forward
    pass (timing). The output layer used to THROW all of that away, flattening
    every unexplained line to category 'other' / 'needs investigation' — which
    is how a ₦50 bank charge and a ₦12m vendor payment both rendered as
    "Investigate". This restores the reason where one exists, and adds plain
    category-level reasons for the two shapes the rules deliberately leave open
    (a bank-only line and a books-only line are structurally different kinds of
    variance even when neither is individually explained).

    Returns (category, root_cause, action, settled) — settled True means the
    category itself is the explanation (bank charge, reversal, timing) and the
    item needs no human ruling.
    """
    label = (item.label or "")
    reason = (item.reason or "").strip()
    amount = item.contribution
    # The engine gave it a reason (rule hit, schedule, carry-forward, reversal
    # pair) — use it, and map the reason to a statement category.
    if reason:
        category = _category_of(reason)
        return category, reason, ("Settled — no action" if category in (
            "bank_charge", "reversal", "timing", "direct_credit") else "Confirm"), True

    # No engine reason. Fall back to deterministic shape-based reasons: the
    # SIDE tells us which side of the gap the line sits on, and that is a real,
    # useful reason even though it does not name the counterparty.
    side = (item.side or "").upper()
    if side == "BANK":
        if amount > 0:
            return ("unrecorded_credit",
                    "Bank receipt with no cashbook entry — money came in on the "
                    "statement that the books never recorded. It is a credit the "
                    "cashbook must post, or a duplicate to investigate.",
                    "Confirm the receipt against the cashbook and post it",
                    False)
        return ("unrecorded_debit",
                "Bank payment with no cashbook entry — money went out on the "
                "statement that the books never recorded. It is a payment the "
                "cashbook must post, or an error to investigate.",
                "Confirm the payment against the cashbook and post it",
                False)
    if side == "CASHBOOK":
        if amount > 0:
            return ("timing",
                    "Cashbook receipt with no bank entry yet — recorded in the "
                    "books, awaiting clearance on the bank statement (a deposit "
                    "in transit).",
                    "Monitor for clearing in a later statement",
                    False)
        return ("timing",
                "Cashbook payment with no bank entry yet — recorded in the "
                "books, awaiting clearance on the bank statement (an unpresented "
                "cheque or transfer).",
                "Monitor for clearing in a later statement",
                False)
    return ("other",
            "no explanation yet — needs investigation",
            "Investigate", False)


def _rate(total: int, matched: int) -> float:
    """Percent of lines paired. Zero lines is 0%, not a division by zero."""
    return round(100.0 * matched / total, 1) if total else 0.0


def _investigate(monthly_output: list, window=None,
                 data_dir: Path | None = None,
                 on_progress=None, plan_text: str | None = None) -> dict:
    """Run the investigator and attach its conclusions to the residual items.

    THE DIVISION OF LABOUR
        The engine computes the gap and splits it into items — arithmetic, where
        a guess is unacceptable. What each item MEANS, whether it is a problem,
        and what anyone should do about it are judgement, and they belong here,
        to a model that can read narrations and research counterparties.

        Until this existed the statement shipped `narrative: ""` and
        `action_plan: []` on every month, and the Action column was filled by a
        rule table — advice-shaped text that no one had thought about.

    NO INVESTIGATION, NO REPORT
        A reconciliation whose items have no causes is not a reconciliation. If
        the investigator cannot run, the caller refuses rather than shipping a
        statement that looks complete because its empty fields render as blanks.
    """
    from .accountant import run_accountant

    rep = run_accountant(period_from=window[0] if window else None,
                         period_to=window[1] if window else None,
                         data_dir=data_dir, on_progress=on_progress,
                         plan_text=plan_text)

    # A stopped investigation is not the same as an absent one. When the turn
    # budget runs out the report STILL carries every explanation established
    # before it stopped — and the first version of this threw all of them away
    # because `error` was set, turning 40 turns of real work into nothing.
    #
    # So: no explanations at all is a failure and the run is refused. Some
    # explanations is partial work, which is kept and labelled. What was never
    # reached simply stays UNEXPLAINED, which is the honest state and exactly
    # what the statement is meant to show.
    got = list(rep.explanations or [])
    if rep.error:
        problems.record("running the investigation", rep.error,
                        detail=f"{len(got)} item(s) were explained before it stopped")
    # A failed investigation is NOT the same as a failed reconciliation. The
    # engine output is exact and complete; only the MEANING of the residual
    # items is missing. When the investigator never ran (no key, dead network,
    # turn-1 auth failure), the items keep their deterministic shape-based
    # causes ("bank payment with no cashbook entry — confirm") and stay
    # UNEXPLAINED — the honest state, and exactly what the statement is meant
    # to show. Refusing the whole run here threw away a complete, verified
    # engine result because one AI call failed, and was the reason a single
    # dead key made the entire product dark. The flag below lets the UI say
    # plainly that no investigation happened, instead of shipping a blank.
    if rep.error and not got:
        return {"ok": True, "verdict": rep.verdict, "summary": rep.summary,
                "complete": False, "incomplete_reason": rep.error,
                "unavailable": True,
                "findings": [f.__dict__ for f in (rep.findings or [])],
                "explanations": [], "attached": 0,
                "usage": rep.usage, "turns": rep.turns,
                "unverified": rep.unverified_summary_figures,
                "coverage": rep.coverage or {}}

    # amount -> conclusion, matched back onto the items the engine produced
    # Rulings attach to item ids. Matching on amount meant a ruling landed on
    # every item sharing the figure — AWAKAN's -950,000 relabelled NGF ABUJA,
    # one 3.75 VAT ruling relabelled hundreds of unrelated 3.75 lines. An id
    # names one item, so there is nothing to disambiguate and no heuristic to
    # get wrong. Rulings from older runs carry no id and are simply not applied.
    by_id = {e["item_id"]: e for e in got if e.get("item_id")}

    attached = 0
    for m in monthly_output:
        notes = []
        for it in m.get("reconciling_items", []):
            e = by_id.get(it.get("item_id"))
            if not e:
                continue
            attached += 1
            it["category"] = e.get("category") or it.get("category", "other")
            it["root_cause"] = e.get("what_it_is") or it["root_cause"]
            it["evidence"] = e.get("evidence", "")
            # The suggested action now comes from the investigation, not a
            # lookup table. An item it could not establish keeps saying so.
            it["action"] = e.get("action") or it["action"]
            it["recommendation"] = e.get("recommendation", "")
            it["status"] = e.get("status", "UNEXPLAINED")
            notes.append(e)
        m["action_plan"] = [
            {"item": n.get("label") or n.get("what_it_is", ""),
             "amount": n.get("amount", ""), "action": n.get("action", ""),
             "status": n.get("status", ""),
             "recommendation": n.get("recommendation", "")}
            for n in notes if n.get("action")]
        # Mirror onto the month-list view, which renders the same list.
        m["variance_items"] = [
            {"group": r.get("category", "other"), "description": r["description"],
             "amount": r["amount"], "root_cause": r["root_cause"],
             "action_required": r["action"],
             "recommendation": r.get("recommendation", "")}
            for r in m.get("reconciling_items", [])]

        recompute_month_metrics(m)

    return {"ok": True, "verdict": rep.verdict, "summary": rep.summary,
            "complete": not rep.error,
            "incomplete_reason": rep.error or "",
            "findings": [f.__dict__ for f in (rep.findings or [])],
            "explanations": rep.explanations, "attached": attached,
            "usage": rep.usage, "turns": rep.turns,
            "unverified": rep.unverified_summary_figures,
            "coverage": rep.coverage or {}}


def recompute_month_metrics(m: dict) -> None:
    """Re-derive one month's explained metrics from its item list.

    The metrics were first computed by the engine BEFORE the investigation ran;
    left stale they contradict the page they sit on — "0.0% explained" printed
    beside nineteen AI explanations, which the first mini run surfaced. Any
    step that changes item statuses (the investigation attaching rulings, a
    reviewer accepting or rejecting one) calls this afterwards, so the numbers
    always describe the list as it now stands. One definition:
      still open = engine-unexplained items not currently ruled EXPLAINED.
    """
    open_g = Decimal("0")
    tot_g = Decimal("0")
    open_n = 0
    for it in m.get("reconciling_items", []):
        amt = abs(Decimal(str(it.get("amount", "0")).replace(",", "") or "0"))
        tot_g += amt
        was_open = str(it.get("root_cause", "")).startswith("no explanation yet")
        # "EXPLAINED" only counts if it carries a real explanation. The
        # investigator can attach a bare EXPLAINED status with no evidence
        # (a failed/rushed loop on a weak model does exactly this); treating
        # that as settled flipped whole months to RECONCILED while the year
        # total still listed the items as open — the drawer said "₦0.00,
        # RECONCILED" against a header of "48 open items".
        really_explained = (it.get("status") == "EXPLAINED"
                            and str(it.get("evidence", "")).strip())
        now_open = ((was_open and not really_explained)
                    or it.get("status") == "UNEXPLAINED")
        if now_open:
            open_g += amt
            open_n += 1
    if not tot_g:
        return
    m["unexplained_count"] = open_n
    m["unexplained_gross"] = str(quantize(open_g))
    m["explained_pct"] = round(100.0 * float((tot_g - open_g) / tot_g), 1)
    mat = Decimal(str(m.get("materiality", "0") or "0"))
    m["severity"] = _severity(open_g, mat, bool(m.get("adds_up", True)))
    m["status"] = ("RECONCILED" if m["severity"] == "clean" and m.get("adds_up")
                   else "MATERIAL" if m["severity"] == "severe" else "REVIEW")


def apply_ruling_decisions(result: dict, user_id: int | None = None) -> dict:
    """Overlay the reviewer's verdicts onto a stored run result.

    Applied at READ time, in this one place, wherever a result is served. The
    stored run stays exactly as the engine produced it — an auditor can always
    see what the machine said before anyone touched it — and the reviewer's
    rulings are a layer on top:

      accept -> the item's status is confirmed and stamped with who/when.
      reject -> the item goes back to UNEXPLAINED, carrying the reviewer's
                note, and the month's metrics are recomputed so the dashboard
                never counts a rejected explanation as settled.
    """
    if not result or not result.get("ok"):
        return result
    conn = storage.connect()
    decisions = storage.ruling_decisions(conn, user_id)
    if not decisions:
        result["review"] = {"decided": 0, "accepted": 0, "rejected": 0}
        return result
    accepted = rejected = 0
    for m in result.get("monthly_results", []):
        touched = False
        for it in m.get("reconciling_items", []):
            # item_id first — the id names exactly one item, so there is
            # nothing to disambiguate, and a ruling the API accepted and stored
            # must show up wherever that item is read. This used to skip every
            # item without a `status`, i.e. every item the AI had not annotated:
            # /api/ruling accepted a verdict on one, saved it, and the page
            # then rendered as though nothing had happened — a reviewer's
            # recorded rejection silently vanished, along with the residual
            # going back on the worklist.
            d = decisions.get(it.get("item_id") or "")
            if d is None and it.get("status"):
                # Legacy fallback for a decision saved before item_id existed,
                # keyed on the amount. Deliberately limited to items the
                # investigation annotated: an amount can name more than one
                # line, so matching it loosely against raw engine rows would
                # attach someone's verdict to a different item of equal size.
                key = str(it.get("amount", "")).replace(",", "")
                d = decisions.get(key)
            if not d:
                continue
            it["review"] = {"decision": d["decision"], "by": d["decided_by"],
                            "at": d["at"], "note": d["note"]}
            if d["decision"] == "reject":
                rejected += 1
                it["status"] = "UNEXPLAINED"
                it["action"] = (f"Rejected by {d['decided_by']}: "
                                f"{d['note'] or 'no reason recorded'} — "
                                f"needs a new explanation.")
                touched = True
            else:
                accepted += 1
        if touched:
            recompute_month_metrics(m)
        # keep the mirrored list in step with the arbitrated one
        m["variance_items"] = [
            {"group": r.get("category", "other"), "description": r["description"],
             "amount": r["amount"], "root_cause": r["root_cause"],
             "action_required": r["action"],
             "recommendation": r.get("recommendation", "")}
            for r in m.get("reconciling_items", [])]
    result["review"] = {"decided": accepted + rejected,
                        "accepted": accepted, "rejected": rejected}
    return result


def _materiality(period_activity: Decimal, run_avg_activity: Decimal) -> Decimal:
    """How large an unexplained amount must be before it warrants alarm.

    Derived entirely from this client's own money: a share of what actually
    moved through the account this period, floored by a share of the run's
    average period so a quiet month cannot make small change look serious.
    Both shares are settings, so no figure here belongs to any one client.
    """
    pct = settings.materiality_pct / Decimal("100")
    floor_pct = settings.materiality_floor_pct / Decimal("100")
    return quantize(max(abs(period_activity) * pct, abs(run_avg_activity) * floor_pct))


def _severity(unexplained_gross: Decimal, materiality: Decimal, adds_up: bool) -> str:
    """clean | attention | severe | broken — what the COLOUR should mean.

    Judged on gross, not net: two unexplained halves of the same movement can
    net to nothing while both remain unexplained, and netting them away would
    paint the worst months green. Judged on size, never on sign — money missing
    from the bank and money missing from the books are equally unexplained.
    """
    if not adds_up:
        return "broken"
    if unexplained_gross == Decimal("0"):
        return "clean"
    return "severe" if unexplained_gross >= materiality else "attention"


def run_variance_only(user_id: int | None = None) -> dict:
    """The variance-first reconciliation with no plan and no matching stack —
    just the exact gap and its decomposition. Read-only, so it is the quickest
    way to see the investigator engine's output while testing."""
    from .dates import period_key
    from .matching import cashbook_rows
    from .variance import (EvidenceIndex, explain_year, offsetting_summary,
                           residual_items)

    bundle = _ingest_cached(user_id)
    rows = cashbook_rows(bundle.cashbook.entries) if bundle.cashbook else []
    periods = sorted({period_key(l.date) for l in bundle.statement_lines if l.date})
    idx = EvidenceIndex(bundle.statement_lines, rows, bundle.adhoc_tables)
    year = explain_year(bundle.statement_lines, rows, bundle.adhoc_tables,
                        periods, index=idx)
    return {
        "ok": True,
        "files_used": bundle.usage.get("summary", ""),
        "annual_variance": str(year.total_variance),
        "residual_unreconciled": str(year.residual),
        "invariant_holds": all(m.consistent for m in year.months),
        "months": [
            {"period": m.period, "variance": str(m.variance),
             "residual": str(m.residual),
             "explained_items": len(m.explained),
             "unexplained_items": len(m.unexplained)}
            for m in year.months],
        "residual_worklist": [
            {"period": i["period"], "amount": str(i["amount"]), "line": i["line"]}
            for i in residual_items(year, limit=30)],
    }


def run_reconcile(period_from: str | None = None,
                  period_to: str | None = None,
                  user_id: int | None = None,
                  on_progress=None) -> dict:
    """Full deterministic run — REFUSES unless a plan is approved. Returns a
    summary dict with both the new month-by-month results AND the legacy
    tieout structure for backward compatibility with the dashboard.

    `period_from`/`period_to` (YYYY-MM) hard-bound the run: anything dated
    outside the window is dropped before any maths, so out-of-range months
    (e.g. a stray December from the prior year) are excluded entirely.

    `on_progress(dict)`, if given, is threaded down to run_accountant and
    called live as the AI investigation proceeds -- see its docstring."""
    from .anomaly import run_all
    from .batch import salary_section
    from .matching import cashbook_rows, reconcile, check_partition
    from .report import write_report
    from .tieout import build_tieout

    from . import problems
    problems.clear()          # this run's problems, not a previous run's

    conn = storage.connect()
    # No plan-approval gate anymore -- the plan step is optional context for
    # the investigator (see accountant.run_accountant's plan_text), not a
    # precondition for running. The preflight check right below is the real
    # gate: it catches the actual data problems (missing core file, duplicate
    # month) an approval could never have caught anyway.

    # Copy before trimming: the cache is shared and the window mutates.
    bundle = _ingest_cached(user_id)
    # Pre-flight gate: name-level errors (duplicate same-month files, missing
    # core files) block the run — an expensive AI run must not reconcile
    # against a data folder with known traps. Warnings don't block.
    pf = getattr(bundle, "preflight", None) or {}
    if not pf.get("ok", True):
        errors = [fl for fl in pf.get("flags", []) if fl.get("severity") == "error"]
        if errors:
            names = sorted({n for fl in errors for n in fl.get("files", [])})
            detail = "; ".join(fl["message"] for fl in errors[:4])
            return {"ok": False,
                    "error": (f"Pre-flight check failed — {len(errors)} data issue"
                              f"{'s' if len(errors) != 1 else ''} in the folder "
                              f"{'that block the run' if names else ''}. "
                              f"{detail}" + (f" Affected files: {', '.join(names)}"
                                             if names else ""))}
    from .log import info, warn
    info("ingest", "statement %d lines, cashbook %d entries, adhoc %d tables",
         len(bundle.statement_lines),
         len(bundle.cashbook.entries) if bundle.cashbook else 0,
         len(bundle.adhoc_tables))
    if period_from or period_to:
        bundle = _window_safe_bundle(bundle)
    window = _apply_period_window(bundle, period_from, period_to, user_id)
    rows = cashbook_rows(bundle.cashbook.entries) if bundle.cashbook else []
    info("ingest", "window %s -> %s: %d bank lines in scope",
         window[0] if window else "-", window[1] if window else "-",
         len(bundle.statement_lines))

    # --- The reconciliation: VARIANCE-FIRST ---
    # The gap is bank_net - cashbook_net (exact); reconciling items always sum
    # back to it. Reversals, schedule-backed transfers and cross-month timing are
    # settled deterministically; what remains is the residual worklist a human
    # (or the AI investigator) explains. There is no separate matching "engine"
    # deciding the number — matching only ever EXPLAINS the gap.
    from .dates import period_key
    from .variance import (EvidenceIndex, explain_year, offsetting_summary,
                           residual_items)

    # Opening balances come from the documents themselves — the statement's own
    # stated opening and the cashbook's own opening row. Nothing is hardcoded.
    # _apply_period_window has already rolled any pre-window movement into these,
    # so read them straight: rolling again here would double-count it.
    bank_open = bundle.statement_header.get("opening", Decimal("0")) or Decimal("0")
    cb_open = (bundle.cashbook.opening if bundle.cashbook
               and bundle.cashbook.opening is not None else Decimal("0"))

    vperiods = sorted({period_key(l.date) for l in bundle.statement_lines if l.date})
    vidx = EvidenceIndex(bundle.statement_lines, rows, bundle.adhoc_tables)
    # The engine gets the openings too, so its headline is the CLOSING gap
    # (opening difference + movements) — the same figure the tie-out reports,
    # instead of a movement-only number that silently disagrees with it.
    vyear = explain_year(bundle.statement_lines, rows, bundle.adhoc_tables,
                         vperiods, index=vidx,
                         bank_opening=bank_open, cashbook_opening=cb_open)
    info("engine", "closing gap %s | residual net %s gross %s (offsetting %s)",
         vyear.closing_difference, vyear.residual, vyear.residual_gross,
         vyear.residual_offsetting)
    info("engine", "unexplained items %d across %d months",
         vyear.unexplained_count, len(vyear.months))

    # Findings (duplicates, stale items, implausible dates) come from the
    # arithmetic anomaly detectors; the flat match + tie-out are kept only for
    # the Excel matches sheet and the balance proof, NOT for deciding variance.
    result = reconcile(bundle.statement_lines, rows)
    as_of = max((l.date for l in bundle.statement_lines), default=date.today())
    exceptions = run_all(bundle, result, rows, as_of=as_of)
    info("engine", "flat matches %d | exceptions %d",
         len(result.matches), len(exceptions))

    # Reconcile into the SAME active run (whatever plan/files it already
    # holds, if any -- the plan is optional now, so this can no longer read
    # the run id off an approved plan row that might not exist), not a new
    # one. Clear any earlier parse/result on it first so a re-run replaces
    # rather than stacks.
    run_id = storage.get_or_create_active_run(conn, user_id, label="reconcile")
    storage.clear_run_data(conn, run_id)
    storage.save_bank_lines(conn, run_id, bundle.statement_lines)
    if bundle.cashbook:
        storage.save_cashbook_entries(conn, run_id, bundle.cashbook.entries)
    storage.save_matches(conn, run_id, result.matches)
    storage.save_exceptions(conn, run_id, exceptions)

    salary = salary_section(bundle)
    tie = build_tieout(bundle, result, rows)
    report_path = write_report(bundle, result, exceptions, rows,
                               user_output_dir(user_id) / "oyo_reconciliation.xlsx",
                               salary=salary, tieout=tie,
                               year_summary=None)

    # one honest line per month: take the strongest option's verdict
    _rank = {"EXACT": 0, "INDIVIDUAL": 1, "NEAR": 2, "NOT_FOUND": 3}
    salary_lines, salary_months = [], []
    # Payroll schedules are read from files, not from the windowed bundle, so
    # a three-month run still reported all twelve months' payroll — a tab
    # counting periods the run does not cover.
    _lo = window[0] if window else None
    _hi = window[1] if window else None
    salary = [sec for sec in salary
              if not window
              or (not sec.get("period"))
              or ((_lo is None or sec["period"] >= _lo)
                  and (_hi is None or sec["period"] <= _hi))]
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
            # how many staff transfers this month's schedule actually paired
            # against the bank — the payroll tier's work, shown to the reader.
            "matched_staff": int(best.get("matched_n") or 0),
            "staff_total": int(best.get("staff_total") or 0),
        })

    by_kind: dict[str, int] = {}
    for e in exceptions:
        by_kind[e.kind] = by_kind.get(e.kind, 0) + 1

    # --- Per-month output, driven by the VARIANCE-FIRST engine ---
    #   difference     = the exact gap (bank_net - cashbook_net) that month
    #   variance       = the UNRECONCILED residual after explanation (sign-off #)
    #   variance_items = the still-unexplained items — the investigator's worklist
    # Balances and match counts are exact arithmetic from the month's own lines,
    # so the traditional statement (which gets signed) has real figures, not the
    # variance number alone.
    from collections import defaultdict
    bank_by_p: dict = defaultdict(list)
    cb_by_p: dict = defaultdict(list)
    for l in bundle.statement_lines:
        if l.date:
            bank_by_p[period_key(l.date)].append(l)
    for r in rows:
        if r.date:
            cb_by_p[period_key(r.date)].append(r)
    # per-month matched/unmatched counts from the flat matcher (arithmetic only)
    matched_bank = {i for mt in result.matches for i in mt.bank_indexes}
    matched_cb = {i for mt in result.matches for i in mt.cashbook_row_indexes}

    # The run's own yardstick for "a normal month", used to floor materiality so
    # a quiet period cannot make small change look serious. Derived from the
    # data in hand — nothing about any client is assumed.
    _acts = [quantize(sum((abs(x.amount) for x in bank_by_p.get(mm.period, [])),
                          Decimal("0"))) for mm in vyear.months]
    avg_activity = (quantize(sum(_acts, Decimal("0")) / len(_acts)) if _acts
                    else Decimal("0"))

    monthly_output = []
    for m in vyear.months:  # noqa: PLR1702
        bl, cr = bank_by_p.get(m.period, []), cb_by_p.get(m.period, [])
        b_cred = quantize(sum((x.amount for x in bl if x.amount > 0), Decimal("0")))
        b_deb = quantize(sum((x.amount for x in bl if x.amount < 0), Decimal("0")))
        c_cred = quantize(sum((x.total for x in cr if x.total > 0), Decimal("0")))
        c_deb = quantize(sum((x.total for x in cr if x.total < 0), Decimal("0")))
        b_close = quantize(bank_open + b_cred + b_deb)
        c_close = quantize(cb_open + c_cred + c_deb)

        matched_bank_m = {x.row_index for x in bl if x.row_index in matched_bank}
        matched_cb_m = {x.row_index for x in cr if x.row_index in matched_cb}

        explained = [i for i in m.items if i.reason]
        unexplained = sorted(m.unexplained, key=lambda i: -abs(i.contribution))
        # THE ADJUSTMENTS, SPLIT BY WHICH SIDE THEY CORRECT.
        #
        # This is the classic statement and the split is the whole point:
        #   * items the BOOKS have and the bank has not yet cleared adjust the
        #     BANK balance (deposits in transit, unpresented payments);
        #   * items the BANK has and the books never recorded adjust the
        #     CASHBOOK balance (charges, direct credits, missed postings).
        # Getting the sides wrong makes the two adjusted balances fail to meet.
        #
        # Every item carries its side already, so the split is read from the
        # data rather than guessed from the wording of a reason.
        # Bucketed by SIDE and direction, never by sign alone. A cashbook item
        # carries -amount (variance = bank_net - cashbook_net), so a genuine
        # deposit in transit — money IN, in the books, not yet on the bank —
        # has a NEGATIVE contribution and a sign-only split filed it under
        # "outstanding payments": the exact opposite of what it is.
        _cb = [i for i in m.items if i.side == "CASHBOOK"]
        _bk = [i for i in m.items if i.side == "BANK"]
        out_dep = quantize(sum((-i.contribution for i in _cb
                                if i.contribution < 0), Decimal("0")))
        out_pay = quantize(sum((i.contribution for i in _cb
                                if i.contribution > 0), Decimal("0")))
        unrec_cr = quantize(sum((i.contribution for i in _bk
                                 if i.contribution > 0), Decimal("0")))
        unrec_db = quantize(sum((-i.contribution for i in _bk
                                 if i.contribution < 0), Decimal("0")))

        # A CASHBOOK-side item means the books recorded something the bank has
        # not — so it adjusts the BANK. A BANK-side item is the reverse. The
        # item's contribution is signed against the gap (bank +, cashbook -),
        # so the cashbook adjustment is its contribution and the bank one is
        # its negation.
        adj_to_bank = quantize(sum((-i.contribution for i in m.items
                                    if i.side == "CASHBOOK"), Decimal("0")))
        adj_to_books = quantize(sum((i.contribution for i in m.items
                                     if i.side != "CASHBOOK"), Decimal("0")))
        # The items explain this month's MOVEMENT, so adjusting by them alone
        # leaves exactly the gap the month opened with. That opening gap is a
        # real reconciling item — last period's unresolved difference brought
        # forward — and stating it explicitly is what lets the two adjusted
        # balances meet instead of quietly missing by a constant.
        opening_gap = quantize(bank_open - cb_open)
        adj_bank = quantize(b_close + adj_to_bank)
        adj_books = quantize(c_close + adj_to_books + opening_gap)
        # This difference is ZERO BY ALGEBRA, for any input whatsoever — the
        # items are constructed to sum to the variance, so the two adjusted
        # balances cannot fail to meet. Feed the engine pure garbage and it
        # still "proves". Presenting it as a proof was exactly the kind of
        # check-that-checks-nothing this system exists to avoid, so it is
        # reported as what it is: a presentation identity.
        adj_gap = quantize(adj_bank - adj_books)

        # THE REAL SIGNAL. When the decomposition does not reach the variance
        # the engine appends an "unaccounted residual" item and then sets
        # consistent = True — the sum ties again, but only because a plug was
        # inserted. That plug is the genuine arithmetic failure, and it is
        # otherwise invisible: it folds silently into the adjustments above.
        slack = quantize(sum((i.contribution for i in m.items
                              if i.label == "unaccounted residual"), Decimal("0")))

        # Lead with what NEEDS ATTENTION, then the settled items. A reader
        # should see the worklist first, not a wall of "already handled". The
        # action wording is plain English, not a bare "none".
        recon_items = []
        # 1) unexplained — the actual worklist, biggest first.
        #
        # EVERY unexplained item is listed, not the top 40. The proof adds these
        # up, so a capped list would leave a remainder that looks like missing
        # money when it is really just a display limit. Volume is a rendering
        # problem (the statement collapses big groups); it is not a reason to
        # under-report the gap.
        for i in unexplained:
            category, cause, action, _settled = _classify_unexplained(i)
            recon_items.append({
                "item_id": i.uid,          # what a ruling attaches to
                "category": category, "side": i.side,
                "date": i.date.isoformat() if i.date else "",
                "description": i.label, "amount": str(i.contribution),
                "root_cause": cause,
                "action": action})
        # 2) explained but low-confidence — a human should glance at these
        # 3) explained and settled — accounted for, nothing to do
        for i in explained:
            if i.contribution == Decimal("0"):
                continue                     # settled to nothing (paired reversal)
            settled = i.confidence == "high"
            recon_items.append({
                "item_id": i.uid,
                "category": _category_of(i.reason), "side": i.side,
                "date": i.date.isoformat() if i.date else "",
                "description": i.label, "amount": str(i.contribution),
                "root_cause": i.evidence or i.reason,
                "action": ("Settled — no action" if settled else "Confirm")})

        # The month list and the statement render the SAME list under two names.
        # They used to be built separately, drifted apart, and disagreed on
        # screen — the list showing a residual while the statement said the
        # books tied. One source, two projections.
        rows_out = [{"group": r["category"], "description": r["description"],
                     "amount": r["amount"], "root_cause": r["root_cause"],
                     "action_required": r["action"]} for r in recon_items]

        # TWO different questions, previously muddled into one number.
        #
        #   (a) Does the page ADD UP?  opening gap + every listed item = closing
        #       gap. Pure arithmetic. The engine's invariant says the items sum
        #       to the variance, so this ties or the engine is broken — and if
        #       it is broken the reader must see it, hence `proof_gap`.
        #
        #   (b) Is the gap EXPLAINED?  a listed item still says "Investigate"
        #       until someone gives it a reason. Listing is not explaining.
        #
        # A month is RECONCILED only when both hold. The old code answered (a)
        # and printed the answer as if it were (b).
        # listed vs the items is NOT a proof of the books. b_close and c_close
        # are computed a few lines up from the same openings, and `listed` is
        # the same items the variance is defined as — so this is zero by
        # algebra, exactly like the adjusted balances. It is kept only for what
        # it CAN still catch: the rendered list drifting from the item list, as
        # when a display cap silently dropped items past the fortieth. That is a
        # rendering fault, not an arithmetic one, and it is named as such.
        listed = quantize(sum((Decimal(r["amount"]) for r in recon_items), Decimal("0")))
        render_gap = quantize(
            (quantize(bank_open - cb_open) + listed) - quantize(b_close - c_close))
        proof_gap = render_gap
        unexplained_value = quantize(sum((i.contribution for i in unexplained), Decimal("0")))
        unexplained_gross = quantize(sum((abs(i.contribution) for i in unexplained), Decimal("0")))
        explained_gross = quantize(sum((abs(i.contribution) for i in explained), Decimal("0")))
        # The status rides on the plug — the one signal that can genuinely go
        # wrong — plus the rendering check. It must never ride on an identity.
        adds_up = (slack == Decimal("0")) and (render_gap == Decimal("0"))
        ties = adds_up and not unexplained

        # Progress, not a verdict. "Nothing unexplained" is the right bar to
        # PASS, but as the only signal it flattens every month to REVIEW and
        # hides whether the work is going well. This says how far along it is.
        total_gross = quantize(explained_gross + unexplained_gross)
        explained_pct = (round(100.0 * float(explained_gross / total_gross), 1)
                         if total_gross else 100.0)
        activity = quantize(abs(b_cred) + abs(b_deb))
        materiality = _materiality(activity, avg_activity)
        severity = _severity(unexplained_gross, materiality, adds_up)

        # The engine EXPLAINS bank lines that the legacy flat matcher never
        # touches — schedule-documented bulk transfers, payroll staff matches,
        # rule-classified charges. Those are accounted for, so the honest KPI is
        # the union: flat-matched OR engine-explained. The old "matched" count
        # (flat matcher only) understated the work — 14 vs ~200 on real data.
        engine_bank_rows = {i.row_index for i in m.items
                            if i.side == "BANK" and i.row_index is not None
                            and i.reason}
        accounted_bank = matched_bank_m | engine_bank_rows
        matched_count = len([i for i in (x.row_index for x in bl)
                             if i in accounted_bank])
        unmatched_bank_count = len([x for x in bl
                                    if x.row_index not in accounted_bank])
        matched_cb_count = len([x for x in cr if x.row_index in matched_cb])
        unmatched_cashbook_count = len([x for x in cr
                                        if x.row_index not in matched_cb])

        monthly_output.append({
            "period": m.period,
            # Three rungs, not two. Everything-or-nothing marked every month
            # alike and buried which one an auditor should open first.
            "status": ("RECONCILED" if ties else
                       "MATERIAL" if severity == "severe" else "REVIEW"),
            "proof_gap": str(proof_gap),          # ≠0 means the page does not add up
            "adds_up": adds_up,
            "unexplained_count": len(unexplained),
            "unexplained_value": str(unexplained_value),
            "unexplained_gross": str(unexplained_gross),
            "explained_gross": str(explained_gross),
            "explained_pct": explained_pct,       # progress, 0–100
            "severity": severity,                 # clean|attention|severe|broken
            "materiality": str(materiality),      # the bar this month was judged against
            "activity": str(activity),
            "variance": str(m.residual),
            "difference": str(m.variance),
            "explained_total": str(quantize(m.variance - m.residual)),
            "unreconciled_variance": str(m.residual),
            "bank_opening": str(bank_open), "bank_credits": str(b_cred),
            "bank_debits": str(b_deb), "bank_net": str(quantize(b_cred + b_deb)),
            "bank_closing": str(b_close),
            "cashbook_opening": str(cb_open), "cashbook_credits": str(c_cred),
            "cashbook_debits": str(c_deb), "cashbook_net": str(quantize(c_cred + c_deb)),
            "cashbook_closing": str(c_close),
            "outstanding_deposits": str(out_dep), "outstanding_payments": str(out_pay),
            "unrecorded_bank_credits": str(unrec_cr), "unrecorded_bank_debits": str(unrec_db),
            # ACTUALLY adjusted. These used to be the unadjusted closings
            # under an "adjusted" label, so the statement listed adjustments it
            # never applied and the two balances could not meet.
            "adjusted_bank_balance": str(adj_bank),
            "adjusted_cashbook_balance": str(adj_books),
            "adjustment_to_bank": str(adj_to_bank),
            "adjustment_to_books": str(adj_to_books),
            "opening_difference_brought_forward": str(opening_gap),
            "adjusted_gap": str(adj_gap),          # identity: always 0.00
            # The honest pair: the balances meeting is presentation, the plug
            # is the thing that can actually go wrong.
            "adjusted_is_identity": True,
            "unaccounted_plug": str(slack),
            "arithmetic_sound": slack == Decimal("0"),
            "matched_count": matched_count,
            "unmatched_bank_count": unmatched_bank_count,
            "unmatched_cashbook_count": unmatched_cashbook_count,
            # Both counts, or the reader gets "-7/0". The statement shows rows
            # PAIRED as (total - unmatched), which goes negative the moment the
            # total is missing — an impossible figure that looked like a maths
            # bug when it was really an unpopulated field.
            "bank_line_count": len(bl),
            "cashbook_line_count": len(cr),
            "match_rate": _rate(len(bl) + len(cr), matched_count + matched_cb_count),
            "needs_confirmation_count": len(unexplained),
            "variance_items": rows_out,
            "reconciling_items": recon_items,
            # What the listed items FAIL to account for. Zero whenever the
            # engine's invariant holds; anything else is an arithmetic fault in
            # this system, not a finding about the client's books.
            "variance_residual": str(quantize(-proof_gap)),
            # Filled by the investigation, which runs after this loop. Empty
            # here means the run was refused before reaching it.
            "narrative": "", "action_plan": [],
        })
        bank_open, cb_open = b_close, c_close

    variance_first = {
        "annual_variance": str(vyear.total_variance),
        "residual_unreconciled": str(vyear.residual),
        "invariant_holds": all(m.consistent for m in vyear.months),
        "months": [
            {"period": m.period, "variance": str(m.variance),
             "residual": str(m.residual),
             "explained_items": len(m.explained),
             "unexplained_items": len(m.unexplained)}
            for m in vyear.months],
        "residual_worklist": [
            {"period": i["period"], "amount": str(i["amount"]), "line": i["line"]}
            for i in residual_items(vyear, limit=30)],
        # How much of the unexplained pile cancels within itself — a
        # measurement. The PAIRS are the investigator's to establish (it has an
        # offsetting_candidates tool); naming them here from amount overlap
        # would be this module guessing meaning, which it must not do.
        "offsetting": offsetting_summary(vyear),
    }

    # THE INVESTIGATION. The engine has computed the gap exactly and split it
    # into items; nothing yet says what any of them MEAN. That is this step.
    #
    # It runs before the report is assembled, and a failure here refuses the
    # whole run: a statement whose items have no causes and no actions is not a
    # reconciliation, and shipping one would be the same error as reporting an
    # empty item list as "the books tie" — a blank that renders as an answer.
    # The plan step's business-understanding text (built and possibly
    # discussed with the human BEFORE this run started) -- not re-shown, fed
    # STRAIGHT to the investigator, so the turn that used to start cold in
    # front of Jev's residual instead opens already knowing what the files
    # are and what the business does.
    plan_text_path = user_output_dir(user_id) / "_last_plan.txt"
    plan_text = (plan_text_path.read_text(encoding="utf-8")
                if plan_text_path.exists() else None)
    inv = _investigate(monthly_output, window,
                       data_dir=user_data_dir(user_id), on_progress=on_progress,
                       plan_text=plan_text)

    info("investigation", "done: %d turns, verdict=%r, %d findings, %d unverified",
         inv.get("turns", 0), inv.get("verdict", ""),
         len(inv.get("findings") or []),
         len(inv.get("unverified") or []))

    # The investigation mutated monthly_output (attaching explanations, then
    # recompute_month_metrics per month). The year headline was built from the
    # pre-investigation `vyear` and would otherwise disagree with the months it
    # sits above — the drawer showed "48 open items" over twelve "₦0.00,
    # RECONCILED" rows. Re-derive the counts from the months as they now stand.
    _open_items = sum(int(m.get("unexplained_count", 0)) for m in monthly_output)
    _months_open = sum(1 for m in monthly_output
                       if int(m.get("unexplained_count", 0)) > 0)
    _year_counts = {
        "residual_items": _open_items,
        "months_needing_review": _months_open,
        "months_that_tie": len(monthly_output) - _months_open,
    }
    out = {
        "ok": True,
        "run_id": run_id,
        "investigation": {k: inv[k] for k in
                          ("verdict", "summary", "findings", "attached",
                           "usage", "turns", "unverified", "coverage",
                           "complete", "incomplete_reason", "unavailable")
                          if k in inv},
        "window": {"from": window[0], "to": window[1]} if window else None,
        # What the chosen window EXCLUDED, stated plainly. Money before the
        # window still moved the opening balance, so it is disclosed rather
        # than folded in silently; money after it, and undated rows, are simply
        # not part of this period.
        "window_notice": _window_notice(bundle, window),
        # Steps that failed but did not stop the run. Reported so an empty
        # result can never be mistaken for a finding.
        "problems": problems.summary(),
        "variance_first": variance_first,
        "partition_holds": check_partition(result, bundle.statement_lines, rows),
        # Engine-accounted bank lines: flat-matched OR engine-explained
        # (schedule, payroll, rule). The legacy flat matcher alone understated
        # the work the engine actually did.
        "matches": len({i.row_index for m in vyear.months
                        for i in m.items
                        if i.side == "BANK" and i.row_index is not None
                        and i.reason}
                       | {i for mt in result.matches for i in mt.bank_indexes}),
        "flat_matches": len(result.matches),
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
            # On a windowed run the identity holds by construction (both
            # closings are computed), so it is NOT the independent check that a
            # full run performs against the statement's printed closing. The UI
            # must be able to tell those two apart instead of claiming the
            # stronger proof it did not do.
            "closing_check_available": tie.closing_check_available,
            "closing_is_computed": tie.closing_is_computed,
            "stated_bank_closing": (str(tie.stated_bank_closing)
                                    if tie.stated_bank_closing is not None else None),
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
        # month-by-month, from the variance-first engine
        "monthly_results": monthly_output,
        "year_summary": {
            "period_from": vperiods[0] if vperiods else "",
            "period_to": vperiods[-1] if vperiods else "",
            "total_months": len(vyear.months),
            # counts re-derived from monthly_output AFTER the investigation, so
            # the header agrees with the month rows beneath it.
            "months_that_tie": _year_counts["months_that_tie"],
            "months_needing_review": _year_counts["months_needing_review"],
            # total_variance drives the headline: the UNRECONCILED residual, the
            # number a client signs — not the raw gap and not a match artefact.
            "total_variance": str(vyear.residual),
            # The residual read honestly: the NET alone is misleading when
            # unexplained items offset each other, so the size and the
            # offsetting portion travel with it.
            "residual_gross": str(vyear.residual_gross),
            "residual_offsetting": str(vyear.residual_offsetting),
            "residual_items": _year_counts["residual_items"],
            "residual_overstates_gap": vyear.overstates_gap,
            "residual_caveat": (
                "The unexplained items offset each other, so this net is not "
                "the amount genuinely missing — it is larger than the whole "
                "gap. Pair the offsetting items (usually money in that went "
                "straight back out) before quoting it."
                if vyear.overstates_gap else None),
            # the CLOSING gap (opening difference + movements) — matches the
            # tie-out, so the dashboard shows one difference, not two
            "total_difference": str(vyear.closing_difference),
            "opening_difference": str(vyear.opening_difference),
            "movement_difference": str(vyear.total_variance),
            "arithmetic_consistent": all(m.consistent for m in vyear.months),
            "total_explained": str(quantize(vyear.total_variance - vyear.residual)),
            "total_unreconciled_variance": str(vyear.residual),
            "gap_convention": "BANK_MINUS_CASHBOOK",
        },
        "top": [{"risk": e.risk_score, "kind": e.kind, "detail": e.detail[:90]}
                for e in exceptions[:10]],
    }
    # archive the summary so past runs stay viewable (money kept as strings)
    storage.save_run_result(conn, run_id, json.dumps(out, default=str))
    return out


def _run_headline(result: dict | None) -> dict:
    """The handful of figures the run-history table shows for one run.

    The table has to be scannable — a reader wants to see which run left money
    unreconciled without opening each one. Everything here comes from the
    stored result the engine already wrote; nothing is recomputed, so a row can
    never disagree with the statement it links to.

    Money stays a STRING all the way to the browser. These are Decimals
    serialised by the engine; parsing them into a float here to "tidy them up"
    is how a signed figure picks up a rounding error.
    """
    if not result or not result.get("ok"):
        return {}
    ys = result.get("year_summary") or {}
    months = result.get("monthly_results") or []
    return {
        "verdict": result.get("verdict") or "",
        "period_from": ys.get("period_from") or "",
        "period_to": ys.get("period_to") or "",
        "months_total": ys.get("total_months") or len(months),
        "months_tie": ys.get("months_that_tie"),
        "months_review": ys.get("months_needing_review"),
        # The residual an auditor signs, not the raw gap. Gross travels with it
        # because a net of zero can hide two large offsetting items.
        "total_variance": ys.get("total_variance"),
        "residual_gross": ys.get("residual_gross"),
        "residual_items": ys.get("residual_items"),
    }


def list_runs(user_id: int | None = None) -> list[dict]:
    """Every past run visible to this user, newest first, each with the
    headline figures from its stored result.

    The register row on its own (id, label, status) cannot answer the question
    the history page exists to answer — "which of these runs still has money
    unaccounted for". A run with no stored result keeps the bare row: it never
    finished, and inventing zeros for it would read as a clean month.
    """
    conn = storage.connect()
    out = []
    for row in storage.list_runs(conn, user_id):
        run = dict(row)
        # History = runs that produced something. A run with no stored result
        # that was never certified is an abandoned draft (one is created the
        # moment a plan build starts, and the pre-lifecycle code made one per
        # plan build) — it would otherwise flood the page with empty rows.
        if not run.get("has_result") and run.get("status") != "approved":
            continue
        if row.get("has_result"):
            raw = storage.get_run_result(conn, row["id"])
            if raw:
                run.update(_run_headline(json.loads(raw)))
        out.append(run)
    return out


def _dec(s) -> Decimal:
    """A money string from a stored result as a Decimal.

    Always via `str`: these figures were written by the engine as strings
    precisely so they never pass through a float. A blank or absent value is
    zero, which is what a month with nothing unreconciled looks like.
    """
    if s in (None, ""):
        return Decimal("0")
    return Decimal(str(s))


def _movement(a: Decimal, b: Decimal) -> str:
    """Which direction the unreconciled figure moved, from a to b.

    Named from the auditor's point of view, not the arithmetic's: LESS money
    unaccounted for is "improved" regardless of sign, so a residual going from
    -50,000 to -10,000 improved. Magnitude is what is being judged.
    """
    if abs(b) == abs(a):
        return "unchanged"
    return "improved" if abs(b) < abs(a) else "worsened"


def compare_runs(run_a: int, run_b: int,
                 user_id: int | None = None) -> dict:
    """Diff two stored runs of the same books.

    Runs are immutable versions, so the question a reviewer actually has is
    "what changed between these two, and did it get better". This answers it
    from the two stored results — no re-running, no engine involvement, so
    comparing an old pair years later gives the same answer it gave then.

    Three kinds of change are reported, because they mean different things:
      * a month present in both whose residual moved (work happened),
      * a month whose status crossed a rung (REVIEW -> RECONCILED is the one
        worth celebrating; the reverse is worth a second look),
      * a month present in only ONE run — the two runs covered different
        periods, so their headline totals are not comparable like-for-like and
        the caller is told so rather than left to compare them anyway.

    A run owned by another user is treated as not existing, exactly as
    `get_run_result` does. Without that, comparison would be a way to read
    someone else's figures through a side door.
    """
    if run_a == run_b:
        return {"ok": False,
                "error": "Pick two different runs — comparing a run with "
                         "itself has nothing to show."}
    res_a = get_run_result(run_a, user_id)
    res_b = get_run_result(run_b, user_id)
    missing = [str(r) for r, res in ((run_a, res_a), (run_b, res_b))
               if res is None]
    if missing:
        return {"ok": False,
                "error": ("No stored result for run "
                          + " and ".join("#" + m for m in missing)
                          + " — a run that never finished has nothing to "
                            "compare.")}

    conn = storage.connect()
    rows = {r["id"]: r for r in storage.list_runs(conn, user_id)}

    def side(run_id: int, res: dict) -> dict:
        row = rows.get(run_id, {})
        out = {"run_id": run_id, "created_at": row.get("created_at", ""),
               "label": row.get("label") or "", "status": row.get("status", "")}
        out.update(_run_headline(res))
        return out

    a, b = side(run_a, res_a), side(run_b, res_b)

    months_a = {m.get("period", ""): m
                for m in (res_a.get("monthly_results") or [])}
    months_b = {m.get("period", ""): m
                for m in (res_b.get("monthly_results") or [])}

    months = []
    for period in sorted(set(months_a) | set(months_b)):
        ma, mb = months_a.get(period), months_b.get(period)
        if ma is None or mb is None:
            only = months_b.get(period) or months_a.get(period)
            months.append({
                "period": period,
                "change": "added" if ma is None else "removed",
                "a_status": (ma or {}).get("status"),
                "b_status": (mb or {}).get("status"),
                "a_unexplained": (ma or {}).get("unexplained_gross"),
                "b_unexplained": (mb or {}).get("unexplained_gross"),
                "delta": str(only.get("unexplained_gross") or "0"),
                "status_changed": True,
            })
            continue
        ua, ub = _dec(ma.get("unexplained_gross")), _dec(mb.get("unexplained_gross"))
        sa, sb = ma.get("status") or "", mb.get("status") or ""
        months.append({
            "period": period,
            "change": _movement(ua, ub),
            "a_status": sa, "b_status": sb,
            "a_unexplained": str(ma.get("unexplained_gross") or "0"),
            "b_unexplained": str(mb.get("unexplained_gross") or "0"),
            "delta": str(quantize(ub - ua)),
            "status_changed": sa != sb,
        })

    ta, tb = _dec(a.get("total_variance")), _dec(b.get("total_variance"))
    same_coverage = set(months_a) == set(months_b)
    changed = [m for m in months
               if m["change"] != "unchanged" or m["status_changed"]]

    return {
        "ok": True,
        "a": a, "b": b,
        "same_coverage": same_coverage,
        "verdict_changed": a.get("verdict") != b.get("verdict"),
        "totals": {"a": str(a.get("total_variance") or "0"),
                   "b": str(b.get("total_variance") or "0"),
                   "delta": str(quantize(tb - ta)),
                   "change": _movement(ta, tb)},
        "months": months,
        "months_changed": len(changed),
        "summary": _compare_summary(a, b, months, ta, tb, same_coverage),
    }


def _compare_summary(a: dict, b: dict, months: list[dict],
                     ta: Decimal, tb: Decimal, same_coverage: bool) -> str:
    """One sentence a reader can act on, so the drawer says something before
    they read the table.

    Deliberately carries no money figure: the caller renders the delta right
    below this line, formatted with the tenant's currency and thousands
    separators. A raw "1052500.00" in prose next to a formatted "₦1,052,500.00"
    reads like two different numbers.
    """
    moved = [m for m in months if m["change"] in ("improved", "worsened")]
    crossed = [m for m in months if m["status_changed"]]
    if not same_coverage:
        return ("These two runs cover different months, so their totals are "
                "not comparable like-for-like — read the month rows.")
    if not moved and not crossed:
        return (f"Run #{b['run_id']} reproduced run #{a['run_id']} exactly: "
                "same months, same figures.")
    tail = ""
    if crossed:
        n = len(crossed)
        tail = f"; {n} month{'' if n == 1 else 's'} changed status"
    direction = _movement(ta, tb)
    if direction == "unchanged":
        return (f"Run #{b['run_id']} leaves the same amount unreconciled as "
                f"#{a['run_id']}{tail}.")
    verb = "less" if direction == "improved" else "more"
    return (f"Run #{b['run_id']} leaves {verb} unreconciled than "
            f"#{a['run_id']}{tail}.")


def lines_at_amount(run_id: int, amount: str, period: str = "",
                    user_id: int | None = None) -> dict:
    """Provenance for one item: the source rows behind an amount.

    Ownership is checked the same way `get_run_result` checks it — another
    user's run is treated as not existing, so this cannot be used to read the
    raw statement lines of an account the caller has no access to.
    """
    conn = storage.connect()
    row = conn.execute("SELECT user_id FROM runs WHERE id=?",
                       (run_id,)).fetchone()
    # "Not yours" and "no such run" answer identically on purpose: a different
    # message would confirm that someone else's run #42 exists.
    if row is None or (row["user_id"] is not None and user_id is not None
                       and row["user_id"] != user_id):
        return {"ok": False, "error": f"No run #{run_id}."}
    out = storage.lines_at_amount(conn, run_id, amount, period or None)
    if out.get("error"):
        return {"ok": False, "error": out["error"]}
    out["ok"] = True
    return out


def get_run_result(run_id: int, user_id: int | None = None) -> dict | None:
    """The stored summary of one past run (or None if it has none / isn't the
    caller's). A run owned by another user is treated as not existing."""
    conn = storage.connect()
    owner = storage.run_owner(conn, run_id)
    if owner is not None and user_id is not None and owner != user_id:
        return None
    raw = storage.get_run_result(conn, run_id)
    return json.loads(raw) if raw else None


def approve_run(run_id: int, user_id: int | None = None) -> dict:
    """Pin one run as THE approved version.

    Runs are immutable versions; approving is the human act that makes one of
    them the signed statement. Exactly one run is approved at a time, so there
    is never ambiguity about which figure was accepted. Approving a different
    run supersedes the previous one — the old run is kept, never rewritten, so
    the trail of what was approved when stays intact.
    """
    conn = storage.connect()
    owner = storage.run_owner(conn, run_id)
    if owner is not None and user_id is not None and owner != user_id:
        return {"ok": False, "error": f"Run #{run_id} is not yours to approve."}
    raw = storage.get_run_result(conn, run_id)
    if raw is None:
        return {"ok": False,
                "error": f"Run #{run_id} has no stored result to approve."}
    with conn:
        conn.execute(
            "UPDATE runs SET status='reconciled' WHERE status='approved' "
            "AND (user_id IS NULL OR user_id = ?)", (user_id,))
        conn.execute("UPDATE runs SET status='approved' WHERE id=?", (run_id,))
    return {"ok": True, "approved_run": run_id}

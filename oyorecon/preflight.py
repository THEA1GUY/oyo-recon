"""Pre-flight file sanity audit — BEFORE any AI or full parsing.

WHY THIS EXISTS
    The data folder is full of name-level traps that the AI re-discovers every
    run: duplicate "TO BANK" files for the same month, "FAIL"/"FAILED" files
    whose big sheet copies the main transfer, and files whose name says one
    month while the contents say another.

    The parsers and `audit_usage()` catch these AFTER the work is done — an
    expensive AI run has already happened, and the AI must hand-reconcile the
    traps by hand. This module runs FIRST, cheaply (filenames + a ~6-row
    content probe), and emits flags the plan/report/UI can cite by name.

    It never *fixes* anything: the system proposes, a human approves.

SEVERITY
    error   -> blocks a run (genuine double-count risk or missing core file)
    warning -> surfaces but does not block (verification gap, not corruption)
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .dates import adhoc_period

# Filename markers -> what kind of payroll file it is.
_TO_BANK = ("to bank", "to_bank")
_WAGE = ("wage", "wages")
_FAIL = ("fail", "failed", "missed", "miss", "rejected", "returned")

# A "FAIL"/"FAILED"/"MISSED" file is a PAYMENT, not noise: its small sheet is
# the genuinely-failed retry list, and its big sheet is a copy of the main
# TO BANK file (which the duplicate check catches).
@dataclass
class Flag:
    kind: str            # DUPLICATE_FILES | MISLABELLED | FAIL_FILES_PRESENT | MISSING_CORE
    severity: str        # error | warning
    message: str         # plain-English, names the files
    files: list          # offending filenames (bare)
    month: Optional[str] = None  # YYYY-MM if month-specific


@dataclass
class PreflightResult:
    ok: bool                         # False if any error-severity flag
    flags: list = field(default_factory=list)
    month_coverage: dict = field(default_factory=dict)  # YYYY-MM -> {"to_bank", "wage", "fail"}


def _kind(name: str) -> Optional[str]:
    """Which payroll kind a filename represents: to_bank | wage | fail | None."""
    low = name.lower()
    if any(w in low for w in _TO_BANK):
        return "to_bank"
    if any(w in low for w in _WAGE):
        return "wage"
    if any(w in low for w in _FAIL):
        return "fail"
    return None


def _content_month_probe_simple(path: Path) -> Optional[str]:
    """Simpler, robust probe: scan the first ~200 rows of every sheet for a
    'TRANSFER REF.' column and read up to 6 non-empty refs, then ask
    `adhoc_period` on each. First month found wins."""
    try:
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except Exception:
        return None
    try:
        for ws in wb.worksheets:
            rows = list(ws.iter_rows(values_only=True, max_row=200))
            header_idx = None
            for i, r in enumerate(rows):
                if any(str(c).strip().upper() == "TRANSFER REF." for c in r if c is not None):
                    header_idx = i
                    break
            if header_idx is None:
                continue
            ref_col = next((j for j, c in enumerate(rows[header_idx])
                            if str(c).strip().upper() == "TRANSFER REF."), 0)
            hits = 0
            for r in rows[header_idx + 1:]:
                if hits >= 6:
                    break
                val = r[ref_col] if ref_col < len(r) else None
                if not val:
                    continue
                p = adhoc_period(str(val))
                if p:
                    return p
                hits += 1
        return None
    finally:
        wb.close()


def _extract_months(files: list) -> dict:
    """Group bare filenames by (YYYY-MM, kind). Only payroll-like files."""
    by_month: dict[str, dict[str, list]] = {}
    for f in files:
        name = Path(f).name
        k = _kind(name)
        if k is None:
            continue
        m = adhoc_period(name)
        if m is None:
            continue
        by_month.setdefault(m, {}).setdefault(k, []).append(name)
    return by_month


def preflight_audit(data_dir, existing_statement: Optional[str] = None,
                    existing_cashbook: Optional[str] = None) -> PreflightResult:
    """Run the name-level sanity audit over a data folder.

    `existing_statement`/`existing_cashbook` are the files already classified
    as the core inputs (passed in from the pipeline so we don't re-classify);
    if None, the audit finds them by name/extension itself.
    """
    files = sorted(Path(data_dir).glob("*"))
    files = [f for f in files if f.is_file()
             and not f.name.startswith(("~$", ".~", "_roles"))]
    bare = [f.name for f in files]
    flags: list[Flag] = []

    # ---- core file presence ------------------------------------------------
    # Recognise the statement and cashbook the same way the pipeline does —
    # by name via classify() — not by a hard ".pdf" rule. A bank statement
    # exported to Excel (named "...Statement....xlsx") is a valid statement,
    # and rejecting it here blocked runs the xlsx statement parser handles fine.
    from .pipeline import classify

    stmt = existing_statement or next(
        (f.name for f in files if classify(str(f)) == "statement"), None)
    cb = existing_cashbook or next(
        (f.name for f in files if classify(str(f)) == "cashbook"), None)
    if not stmt:
        flags.append(Flag("MISSING_CORE", "error",
                          "No bank statement (PDF or Excel) in the data folder — "
                          "nothing to reconcile against.", []))
    if not cb:
        flags.append(Flag("MISSING_CORE", "error",
                          "No cashbook (Excel) in the data folder — the office's own record is required.",
                          []))

    # ---- payroll month coverage --------------------------------------------
    # NOTE: a missing WAGES file is NOT flagged. The TO BANK file is the only
    # payroll schedule the reconciliation needs — WAGES is a larger, separate
    # roster that never flows through this account. "No WAGES this month" is
    # normal, not a gap.
    by_month = _extract_months(bare)
    for m, kinds in sorted(by_month.items()):
        if "to_bank" in kinds and len(kinds["to_bank"]) > 1:
            flags.append(Flag(
                "DUPLICATE_FILES", "error",
                f"{m}: {len(kinds['to_bank'])} TO BANK files for the same month — "
                f"double-counting risk. Keep one.",
                kinds["to_bank"], month=m))
        if "fail" in kinds:
            flags.append(Flag(
                "FAIL_FILES_PRESENT", "warning",
                f"{m}: FAIL/FAILED/MISSED file present — its big sheet is a copy "
                f"of the main TO BANK file; only the small retry list is new money.",
                kinds["fail"], month=m))
        if "wage" in kinds and len(kinds["wage"]) > 1:
            flags.append(Flag(
                "DUPLICATE_FILES", "warning",
                f"{m}: {len(kinds['wage'])} WAGES files for the same month — "
                f"which is authoritative?",
                kinds["wage"], month=m))

    # ---- mislabelled: filename month vs content month -----------------------
    # Only TO BANK / WAGE files: a FAIL/MISSED file legitimately carries the
    # ORIGINAL payment month in its refs (ADHOC APRIL, 2025 MISSED contains
    # 'COCJAN&FEB2025'), so its refs pointing elsewhere is expected, not a
    # mislabel. And a file we can't cheaply verify never blocks.
    for f in files:
        k = _kind(f.name)
        if k not in ("to_bank", "wage"):
            continue
        fn_month = adhoc_period(f.name)
        if fn_month is None:
            continue
        content_month = _content_month_probe_simple(f)
        if content_month is None:
            continue  # can't verify cheaply -> don't block on unverifiable
        if content_month != fn_month:
            flags.append(Flag(
                "MISLABELLED", "error",
                f"{f.name} says {fn_month} in its name but its transfer references "
                f"say {content_month} — the month is wrong. Rename or remove it.",
                [f.name], month=fn_month))

    ok = all(fl.severity != "error" for fl in flags)
    return PreflightResult(ok=ok, flags=flags, month_coverage=by_month)

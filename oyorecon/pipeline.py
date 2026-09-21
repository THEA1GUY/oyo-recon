"""Ingest pipeline — find the input files, classify them, parse them all.

Produces an `IngestBundle`: the clean, parsed contents of a data folder plus
light metadata. This is the raw material the plan generator reasons over.

For Excel files, the pipeline uses the UNIVERSAL parser first — it reads the
raw grid and lets the AI (or heuristic fallback) detect what each column
means. This way any bank statement or cashbook layout works, not just the
specific formats we built parsers for. PDF statements still use the PDF parser.
"""
from __future__ import annotations

import glob
import json
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Optional

from .dates import period_key
from .models import BankLine
from .parsers.adhoc import AdhocTable, parse_adhoc
from .parsers.cashbook import CashbookResult
from .parsers.excel_universal import parse_excel_universal
from .parsers.statement import parse_statement, parse_statement_header


def _periods(dates) -> list[str]:
    keys = sorted({period_key(d) for d in dates if d is not None})
    return keys


@dataclass
class IngestBundle:
    statement_lines: list[BankLine] = field(default_factory=list)
    statement_header: dict = field(default_factory=dict)
    statement_file: Optional[str] = None
    cashbook: Optional[CashbookResult] = None
    cashbook_file: Optional[str] = None
    adhoc_tables: list[AdhocTable] = field(default_factory=list)
    adhoc_files: list[str] = field(default_factory=list)
    unknown_files: list[str] = field(default_factory=list)
    read_errors: list[dict] = field(default_factory=list)
    # Schedules whose content duplicates one already loaded. Kept rather than
    # discarded: the completeness rule requires an account of every file, and
    # "we already have this money" is an account.
    duplicate_tables: list = field(default_factory=list)
    duplicate_files: list[str] = field(default_factory=list)
    # Per-file accounting: every input is USED or explicitly REFUSED.
    usage: dict = field(default_factory=dict)
    # Name-level sanity audit, run BEFORE any parsing/AI. Errors here mean the
    # data folder has traps (duplicate months, mislabelled files, missing
    # WAGES) the run should not silently reconcile against.
    preflight: Optional[dict] = None


ROLES_FILE = "_roles.json"
# the roles a human can pin a file to (anything else = let the name decide)
VALID_ROLES = ("statement", "cashbook", "adhoc", "ignore")
INSTRUCTIONS_FILE = "_instructions.json"


def _is_junk(path: str) -> bool:
    """Skip files that aren't real inputs: Excel's '~$' lock/temp files (a few
    hundred bytes, not valid workbooks) and other hidden temp droppings. Also
    skips our own sidecar files (roles, custom instructions)."""
    name = Path(path).name
    if name in (ROLES_FILE, INSTRUCTIONS_FILE):
        return True
    if name.startswith("~$") or name.startswith(".~"):
        return True
    return False


def load_roles(data_dir) -> dict:
    """The human's explicit file→role pins, read from _roles.json. Missing or
    corrupt file = no pins (we fall back to name-based guessing)."""
    p = Path(data_dir) / ROLES_FILE
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 — a broken sidecar must never break ingest
        return {}


def load_instructions(data_dir) -> list:
    """Standing custom instructions, read from _instructions.json — replaces
    the old pre-run plan-and-approve briefing. Each entry:
    {id, text, kind ("investigation_note" | "jev_classifier"), label
    (only for jev_classifier -- the criteria dict key), active, created_at}.
    Missing or corrupt file = none (never blocks a run). Disabled entries
    (active=False) are kept, not deleted, so a rule can be turned back on."""
    p = Path(data_dir) / INSTRUCTIONS_FILE
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:  # noqa: BLE001 — a broken sidecar must never break a run
        return []


def save_instructions(data_dir, instructions: list) -> None:
    p = Path(data_dir) / INSTRUCTIONS_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(instructions, indent=2, default=str), encoding="utf-8")


def classify(path: str) -> str:
    """Decide what a file is. A human's explicit pin (in _roles.json next to the
    file) always wins; only when there's no pin do we guess from the name.

    For Excel files whose name doesn't clearly say what they are, the universal
    parser will use AI to detect the file type at parse time."""
    bare = Path(path).name
    pinned = load_roles(Path(path).parent).get(bare)
    if pinned in VALID_ROLES:
        return pinned

    name = bare.lower()
    if name.endswith(".pdf"):
        return "statement"
    # Name-based guesses for Excel files
    if "statement" in name and name.endswith((".xlsx", ".xls")):
        return "statement"
    if any(w in name for w in ("cashbook", "cash book", "cash_book")):
        return "cashbook"
    adhoc_markers = ("adhoc", "ad-hoc", "to bank", "wage", "payroll", "salary")
    if any(m in name for m in adhoc_markers):
        return "adhoc"
    # If we can't tell from the name, mark as unknown — the user can pin it,
    # or it will be auto-detected by the universal parser at ingest time.
    return "unknown"


def _ingest_excel_universal(f: str, kind: str, bundle: IngestBundle) -> None:
    """Parse any Excel file through the universal parser (AI + heuristic).

    The `kind` is the role the user or name-guesser assigned. If it's
    'unknown', we let the AI decide. If the AI says it's a statement or
    cashbook, we load it as that."""
    # A file already known to be a cashbook has a purpose-built parser for the
    # category-matrix layout (each column a spending category, plus a TOTAL,
    # with running-'Balance' rows mixed in). The generic universal parser
    # misreads that grid as file_type 'other' and returns zero entries, so try
    # the specialised parser first and only fall back if it finds nothing.
    # An Excel bank statement has its own parser (Date/Debit/Credit/Balance).
    # The generic universal parser returns zero lines on some layouts without
    # raising, so route a known statement to the dedicated xlsx parser first.
    if kind == "statement":
        try:
            from .parsers.statement_xlsx import (parse_statement_xlsx,
                                                parse_statement_xlsx_header)
            lines = parse_statement_xlsx(f)
            if lines:
                bundle.statement_file = f
                bundle.statement_lines = lines
                bundle.statement_header = parse_statement_xlsx_header(f)
                return
        except Exception as e:
            bundle.read_errors.append(
                {"file": f, "error": f"statement_xlsx: {type(e).__name__}: {e}"})
            # fall through to the universal parser as a last resort

    if kind == "cashbook":
        try:
            from .parsers.cashbook import parse_cashbook
            cr = parse_cashbook(f)
            if cr.entries:
                bundle.cashbook_file = f
                bundle.cashbook = cr
                return
        except Exception as e:
            bundle.read_errors.append(
                {"file": f, "error": f"cashbook parser: {type(e).__name__}: {e}"})
            # fall through to the universal parser as a last resort

    # A supporting/adhoc schedule (payroll or vendor list keyed on a NAMES
    # column, no Date/Debit/Credit headers) also has a purpose-built parser. The
    # generic universal parser throws on that shape, so route it to parse_adhoc
    # FIRST — otherwise these files fall through to unknown_files and their
    # totals never anchor the matching.
    if kind in ("adhoc", "support"):
        try:
            tables = parse_adhoc(f)
            if tables:
                bundle.adhoc_tables.extend(tables)
                bundle.adhoc_files.append(f)
                return
        except Exception as e:
            bundle.read_errors.append(
                {"file": f, "error": f"adhoc parser: {type(e).__name__}: {e}"})
            # fall through to the universal parser as a last resort

    try:
        result = parse_excel_universal(f)
    except Exception as e:
        bundle.read_errors.append({"file": f, "error": f"{type(e).__name__}: {e}"})
        bundle.unknown_files.append(f)
        return

    detected_type = result["file_type"]

    # If user pinned a role, use that; otherwise trust the AI / heuristic
    effective_type = kind if kind != "unknown" else detected_type

    if effective_type == "statement":
        bundle.statement_file = f
        bundle.statement_lines = result["bank_lines"]
        bundle.statement_header = result["header"]
    elif effective_type == "cashbook":
        bundle.cashbook_file = f
        if result.get("cashbook_result"):
            bundle.cashbook = result["cashbook_result"]
        else:
            # The universal parser may have detected this as a 'statement'
            # (same debit/credit/balance layout). Convert bank_lines to
            # CashbookEntries if that's all we have.
            entries = result.get("cashbook_entries", [])
            if not entries and result.get("bank_lines"):
                from .parsers.excel_universal import schema_to_cashbook_entries
                entries, flow = schema_to_cashbook_entries(
                    result["raw_grid"], result["schema"])
                bundle.cashbook = CashbookResult(
                    entries=entries,
                    opening=result.get("cashbook_opening"),
                    categories=list({e.category for e in entries}) or ["General"],
                    flow=flow,
                )
            else:
                bundle.cashbook = CashbookResult(
                    entries=entries,
                    opening=result.get("cashbook_opening"),
                    categories=list({e.category for e in entries}) or ["General"],
                )
    elif effective_type in ("support", "adhoc"):
        # Try the adhoc parser first (payroll-specific), fall back to generic
        try:
            tables = parse_adhoc(f)
            bundle.adhoc_tables.extend(tables)
            bundle.adhoc_files.append(f)
        except Exception:
            bundle.unknown_files.append(f)
    else:
        bundle.unknown_files.append(f)


def ingest(data_dir: Path) -> IngestBundle:
    bundle = IngestBundle()
    # Pre-flight sanity FIRST — before any parsing or AI. It only reads names
    # (+ a ~6-row content probe), so it's cheap, and its flags are available
    # to the planner, the run gate and the UI before any expensive work.
    from .preflight import preflight_audit
    pf = preflight_audit(data_dir)
    bundle.preflight = {
        "ok": pf.ok,
        "flags": [{"kind": fl.kind, "severity": fl.severity,
                   "message": fl.message, "files": fl.files,
                   "month": fl.month} for fl in pf.flags],
        "month_coverage": pf.month_coverage,
    }
    files = sorted(glob.glob(str(Path(data_dir) / "*")))
    for f in files:
        if Path(f).is_dir() or _is_junk(f):
            continue
        kind = classify(f)
        if kind == "ignore":
            continue

        ext = Path(f).suffix.lower()

        # ---- PDF → always a bank statement (uses PyMuPDF) ----
        if ext == ".pdf":
            try:
                bundle.statement_file = f
                bundle.statement_lines = parse_statement(f)
                bundle.statement_header = parse_statement_header(f)
            except Exception as e:
                bundle.read_errors.append({"file": f, "error": f"{type(e).__name__}: {e}"})
                bundle.unknown_files.append(f)
            continue

        # ---- Excel → universal parser (AI detects the structure) ----
        if ext in (".xlsx", ".xls"):
            _ingest_excel_universal(f, kind, bundle)
            continue

        # ---- CSV → treat as unknown for now ----
        if ext == ".csv":
            bundle.unknown_files.append(f)
            continue

    # Supporting schedules carry no date column, so before anything else can use
    # them they need a period. Without one they are invisible to the date-driven
    # matching engine — parsed, then silently excluded. This runs inside ingest
    # so no caller can forget it.
    from .periods import assign_periods, dedupe_tables
    assign_periods(bundle.adhoc_tables)

    # The same schedule often arrives twice under near-identical names. Every
    # file must be USED, but the same money must not be counted twice, so the
    # duplicate is recorded and set aside rather than loaded.
    usable, dups = dedupe_tables(bundle.adhoc_tables)
    bundle.adhoc_tables = usable
    bundle.duplicate_tables = dups
    bundle.duplicate_files = sorted({getattr(t, "file", "") for t in dups})

    bundle.usage = audit_usage(data_dir, bundle)
    return bundle


def audit_usage(data_dir: Path, bundle: IngestBundle) -> dict:
    """Account for EVERY file the user handed us.

    Three times now a parser existed but was never wired in, so real files were
    read as nothing and the run still reported success — a reconciliation
    against data that silently wasn't there. The rule is simple: every file is
    either USED (and we say how), or explicitly REFUSED (and we say why).
    Nothing is allowed to just disappear.
    """
    on_disk = [f for f in sorted(glob.glob(str(Path(data_dir) / "*")))
               if not Path(f).is_dir() and not _is_junk(f)]
    errored = {e["file"] for e in bundle.read_errors}

    used, refused = {}, {}
    for f in on_disk:
        name = Path(f).name
        if f == bundle.statement_file:
            used[name] = f"bank statement — {len(bundle.statement_lines)} lines"
        elif f == bundle.cashbook_file:
            n = len(bundle.cashbook.entries) if bundle.cashbook else 0
            used[name] = f"cashbook — {n} entries"
        elif f in bundle.adhoc_files:
            tables = [t for t in bundle.adhoc_tables
                      if getattr(t, "file", None) == f]
            rows = sum(len(t.entries) for t in tables)
            # PARSED IS NOT USED. A schedule with no period is invisible to the
            # date-driven matching engine: it is read, counted here, and then
            # silently excluded from the reconciliation. That is exactly how
            # 15,627 entries once dropped out while this audit reported success.
            # Being unable to place a file is a legitimate outcome; failing to
            # SAY so is not.
            undated = [t for t in tables if not getattr(t, "period", None)]
            if tables and len(undated) == len(tables):
                refused[name] = (
                    f"UNUSABLE — {rows} rows parsed but no month could be "
                    f"established, so nothing in this file can reach the "
                    f"reconciliation")
            elif undated:
                used[name] = (f"support schedule — {rows} rows "
                              f"({len(undated)} of {len(tables)} sheets undated "
                              f"and therefore excluded)")
            else:
                periods = sorted({t.period for t in tables if t.period})
                used[name] = (f"support schedule — {rows} rows, "
                              f"{', '.join(periods)}")
        elif f in getattr(bundle, "duplicate_files", []):
            # A real file whose content we have already counted. Loading it
            # again would double the money, so it is deliberately not used —
            # and deliberately not silent.
            used[name] = "duplicate of another schedule — excluded to avoid double-counting"
        elif f in errored:
            why = next(e["error"] for e in bundle.read_errors if e["file"] == f)
            refused[name] = f"could not be read: {why}"
        elif f in bundle.unknown_files:
            refused[name] = "role not recognised — pin it to a role to include it"
        else:
            # Neither used nor explained: exactly the silent-loss case.
            refused[name] = "PARSED TO NOTHING — investigate before trusting this run"

    return {
        "total": len(on_disk),
        "used": used,
        "refused": refused,
        "complete": not refused,
        "summary": (f"{len(used)}/{len(on_disk)} files used"
                    + (f"; {len(refused)} NOT used" if refused else "")),
    }


# --- convenience summaries (facts the plan will use) -------------------------
def statement_periods(bundle: IngestBundle) -> list[str]:
    return _periods(ln.date for ln in bundle.statement_lines)


def cashbook_periods(bundle: IngestBundle) -> list[str]:
    if not bundle.cashbook:
        return []
    return _periods(e.date for e in bundle.cashbook.entries)


def cashbook_category_totals(bundle: IngestBundle, period: Optional[str] = None) -> dict:
    """Per-category signed totals, optionally for one period (YYYY-MM)."""
    out: dict[str, Decimal] = {}
    if not bundle.cashbook:
        return out
    for e in bundle.cashbook.entries:
        if period and period_key(e.date) != period:
            continue
        out[e.category] = out.get(e.category, Decimal("0")) + e.amount
    return out

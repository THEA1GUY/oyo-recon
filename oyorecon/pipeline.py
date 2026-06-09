"""Ingest pipeline — find the input files, classify them, parse them all.

Produces an `IngestBundle`: the clean, parsed contents of a data folder plus
light metadata. This is the raw material the plan generator reasons over. No
AI here — just deterministic reading.
"""
from __future__ import annotations

import glob
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Optional

from .dates import period_key
from .models import BankLine
from .parsers.adhoc import AdhocTable, parse_adhoc
from .parsers.cashbook import CashbookResult, parse_cashbook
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


def _is_junk(path: str) -> bool:
    """Skip files that aren't real inputs: Excel's '~$' lock/temp files (a few
    hundred bytes, not valid workbooks) and other hidden temp droppings. OYO's
    folders always contain these whenever a spreadsheet is open."""
    name = Path(path).name
    if name.startswith("~$") or name.startswith(".~"):
        return True
    return False


def classify(path: str) -> str:
    """Decide what a file is from its name. Robust to OYO's wandering naming:
    support files don't always start with 'ADHOC' (e.g. 'FEBRUARY, 2025 TO
    BANK.xlsx'), so we also treat anything that looks like a payroll/transfer
    sheet ('to bank', 'wage', 'payroll', 'salary') as adhoc."""
    name = Path(path).name.lower()
    if name.endswith(".pdf"):
        return "statement"
    if "cashbook" in name:
        return "cashbook"
    adhoc_markers = ("adhoc", "ad-hoc", "to bank", "wage", "payroll", "salary")
    if any(m in name for m in adhoc_markers):
        return "adhoc"
    return "unknown"


def ingest(data_dir: Path) -> IngestBundle:
    bundle = IngestBundle()
    files = sorted(glob.glob(str(Path(data_dir) / "*")))
    for f in files:
        if Path(f).is_dir() or _is_junk(f):
            continue
        kind = classify(f)
        if kind == "statement":
            bundle.statement_file = f
            bundle.statement_lines = parse_statement(f)
            bundle.statement_header = parse_statement_header(f)
        elif kind == "cashbook":
            bundle.cashbook_file = f
            bundle.cashbook = parse_cashbook(f)
        elif kind == "adhoc":
            try:
                tables = parse_adhoc(f)
            except Exception as e:  # noqa: BLE001 - a corrupt file must not kill the run
                bundle.unknown_files.append(f)
                bundle.read_errors.append({"file": f, "error": f"{type(e).__name__}: {e}"})
                continue
            bundle.adhoc_tables.extend(tables)
            bundle.adhoc_files.append(f)
        elif Path(f).suffix.lower() in (".xlsx", ".xls", ".pdf", ".csv"):
            bundle.unknown_files.append(f)
    return bundle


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

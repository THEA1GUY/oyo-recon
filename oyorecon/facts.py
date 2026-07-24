"""Facts builder — reads ALL uploaded files and creates a data snapshot for the AI.

This is NOT an OYO-specific analyser. It reads every file in the data folder,
samples the first rows, computes basic stats (row counts, date ranges, totals),
and packages everything so the AI planner can understand the business and the
data without ever touching the raw files.

The AI sees:
  • A sample of each file (first ~10 rows, stringified)
  • Basic metadata: row counts, date ranges, column headers
  • For statement/cashbook: opening balances, monthly totals, transaction counts
  • For any other file: column headers and a data sample

The AI then decides what the business is and how to reconcile.
"""
from __future__ import annotations

import glob
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from .dates import period_key
from .money import quantize
from .parsers.excel_universal import read_excel_sheets, _safe
from .pipeline import IngestBundle, statement_periods, cashbook_periods


@dataclass
class Facts:
    """Everything the AI planner needs to understand the uploaded data."""
    # Overview of every file uploaded
    files: list = field(default_factory=list)
    # Statement summary (if present)
    statement_summary: dict = field(default_factory=dict)
    # Cashbook summary (if present)
    cashbook_summary: dict = field(default_factory=dict)
    # Monthly breakdown: {period: {bank_in, bank_out, cb_in, cb_out}}
    monthly_totals: dict = field(default_factory=dict)
    # Coverage: which months have data from which source
    coverage: dict = field(default_factory=dict)
    # All legitimate figures the AI can cite
    figures: list = field(default_factory=list)
    # What the system RESEARCHED about the recurring counterparties in the
    # narrations — computed here, before the plan, so grounding comes first and
    # the plan a human approves already knows who the major payers/payees are.
    researched_entities: list = field(default_factory=list)

    def to_dict(self) -> dict:
        from dataclasses import asdict
        return asdict(self)

    def grounded_values(self) -> set:
        out = set()
        for f in self.figures:
            try:
                out.add(quantize(Decimal(str(f["value"]))))
            except Exception:
                pass
        return out


def _file_sample(path: str, max_rows: int = 10) -> list[dict]:
    """Read sample data from any Excel file for the AI to see."""
    try:
        sheets = read_excel_sheets(path, max_sheets=3)
        samples = []
        for s in sheets:
            header_row = None
            headers = []
            # Try to find the header row (first row with 3+ non-empty cells)
            for i, row in enumerate(s.grid[:15]):
                non_empty = [c for c in row if c is not None and str(c).strip()]
                if len(non_empty) >= 3:
                    header_row = i
                    headers = [str(c).strip() if c else "" for c in row]
                    break

            data_rows = []
            start = (header_row + 1) if header_row is not None else 0
            for row in s.grid[start:start + max_rows]:
                data_rows.append([_safe(c) for c in row])

            # Also grab metadata from rows above header
            metadata_rows = []
            if header_row and header_row > 0:
                for row in s.grid[:header_row]:
                    text = " ".join(str(c) for c in row if c is not None).strip()
                    if text:
                        metadata_rows.append(text)

            samples.append({
                "sheet_name": s.name,
                "total_rows": s.row_count,
                "total_columns": s.col_count,
                "metadata": metadata_rows,
                "column_headers": headers,
                "sample_data": data_rows,
            })
        return samples
    except Exception as e:
        return [{"error": f"{type(e).__name__}: {e}"}]


def _pdf_sample(path: str) -> list[dict]:
    """Read first page text from a PDF for the AI."""
    try:
        import pdfplumber
        with pdfplumber.open(path) as pdf:
            text = (pdf.pages[0].extract_text() or "")[:500]
            tables = pdf.pages[0].extract_tables()
            sample_table = tables[0][:5] if tables else []
        return [{"sheet_name": "PDF Page 1", "text_preview": text,
                 "sample_table": sample_table, "total_pages": len(pdf.pages)}]
    except Exception as e:
        return [{"error": f"{type(e).__name__}: {e}"}]


def build_facts(bundle: IngestBundle) -> Facts:
    facts = Facts()
    fig: list = []

    def add_fig(label: str, value):
        if value is not None:
            try:
                v = quantize(Decimal(str(value)))
                fig.append({"label": label, "value": str(v)})
            except Exception:
                pass

    # ---- Sample EVERY file in the data folder ----
    from .config import settings
    all_files = sorted(glob.glob(str(settings.data_dir / "*")))
    for f in all_files:
        if Path(f).is_dir() or Path(f).name.startswith(("~$", ".~", "_")):
            continue
        ext = Path(f).suffix.lower()
        file_info = {
            "filename": Path(f).name,
            "extension": ext,
            "role": "unknown",
        }
        if ext in (".xlsx", ".xls"):
            file_info["samples"] = _file_sample(f)
        elif ext == ".pdf":
            file_info["samples"] = _pdf_sample(f)
        else:
            file_info["samples"] = []

        # Tag known roles
        if bundle.statement_file and Path(f).name == Path(bundle.statement_file).name:
            file_info["role"] = "bank_statement"
        elif bundle.cashbook_file and Path(f).name == Path(bundle.cashbook_file).name:
            file_info["role"] = "cashbook"
        elif f in bundle.adhoc_files:
            file_info["role"] = "supporting_document"
        elif f in bundle.unknown_files:
            file_info["role"] = "unclassified"

        facts.files.append(file_info)

    # ---- Statement summary ----
    if bundle.statement_file:
        sp = statement_periods(bundle)
        opening = bundle.statement_header.get("opening")
        closing = bundle.statement_header.get("closing")
        facts.statement_summary = {
            "file": Path(bundle.statement_file).name,
            "transaction_count": len(bundle.statement_lines),
            "period": f"{sp[0]} to {sp[-1]}" if sp else "unknown",
            "opening_balance": str(opening) if opening else None,
            "closing_balance": str(closing) if closing else None,
        }
        add_fig("statement opening", opening)
        add_fig("statement closing", closing)

    # ---- Cashbook summary ----
    if bundle.cashbook:
        cp = cashbook_periods(bundle)
        facts.cashbook_summary = {
            "file": Path(bundle.cashbook_file).name,
            "entry_count": len(bundle.cashbook.entries),
            "period": f"{cp[0]} to {cp[-1]}" if cp else "unknown",
            "opening_balance": str(bundle.cashbook.opening) if bundle.cashbook.opening else None,
            "categories": bundle.cashbook.categories,
        }
        add_fig("cashbook opening", bundle.cashbook.opening)

    # ---- Monthly breakdown ----
    bank_by_month: dict = defaultdict(lambda: {"in": Decimal("0"), "out": Decimal("0"), "count": 0})
    for ln in bundle.statement_lines:
        p = period_key(ln.date)
        if p:
            bank_by_month[p]["count"] += 1
            if ln.amount > 0:
                bank_by_month[p]["in"] += ln.amount
            else:
                bank_by_month[p]["out"] += ln.amount

    cb_by_month: dict = defaultdict(lambda: {"in": Decimal("0"), "out": Decimal("0"), "count": 0})
    if bundle.cashbook:
        for e in bundle.cashbook.entries:
            p = period_key(e.date)
            if p:
                cb_by_month[p]["count"] += 1
                if e.amount > 0:
                    cb_by_month[p]["in"] += e.amount
                else:
                    cb_by_month[p]["out"] += e.amount

    all_months = sorted(set(bank_by_month) | set(cb_by_month))
    for m in all_months:
        bk = bank_by_month.get(m, {"in": Decimal("0"), "out": Decimal("0"), "count": 0})
        cb = cb_by_month.get(m, {"in": Decimal("0"), "out": Decimal("0"), "count": 0})
        facts.monthly_totals[m] = {
            "bank_credits": str(quantize(bk["in"])),
            "bank_debits": str(quantize(bk["out"])),
            "bank_txn_count": bk["count"],
            "cashbook_credits": str(quantize(cb["in"])),
            "cashbook_debits": str(quantize(cb["out"])),
            "cashbook_txn_count": cb["count"],
        }
        add_fig(f"{m} bank credits", bk["in"])
        add_fig(f"{m} bank debits", bk["out"])
        add_fig(f"{m} cashbook credits", cb["in"])
        add_fig(f"{m} cashbook debits", cb["out"])

    # ---- Coverage ----
    sp = set(statement_periods(bundle))
    cp = set(cashbook_periods(bundle))
    facts.coverage = {
        "statement_months": sorted(sp),
        "cashbook_months": sorted(cp),
        "overlap_months": sorted(sp & cp),
        "bank_only_months": sorted(sp - cp),
        "cashbook_only_months": sorted(cp - sp),
    }

    facts.figures = fig

    # Research the recurring counterparties NOW, from the raw narrations — the
    # names are already visible before any reconciliation. Grounding the plan on
    # cited facts (not the model's memory) is the whole point of doing it here.
    facts.researched_entities = _research_narration_entities(bundle)
    return facts


def _research_narration_entities(bundle: IngestBundle, limit: int = 6) -> list:
    """Look up the recurring names in the bank narrations, cached. Best-effort:
    a run must never fail because research was unavailable."""
    from . import research
    if not research.research_available():
        return []
    lines = [{"description": (l.narration or ""), "amount": float(l.amount)}
             for l in bundle.statement_lines if l.narration]
    if not lines:
        return []
    try:
        from .config import settings
        found = research.research_unknowns(
            lines, context=settings.client_context,
            country=settings.client_country, limit=limit)
    except Exception as e:  # noqa: BLE001 — research is an aid, not a precondition
        from .problems import record
        record("researching the recurring counterparties for the plan", e,
               detail="the plan is ungrounded — entities must be treated as "
                      "UNIDENTIFIED rather than assumed")
        return []
    return [{"entity": k, "is": f.get("entity_type", ""),
             "industry": f.get("industry", ""),
             "means": f.get("implication", ""),
             "sources": f.get("sources", [])[:2]}
            for k, f in found.items()]

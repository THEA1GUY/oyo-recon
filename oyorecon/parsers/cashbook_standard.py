"""Cashbook parser for standard Debit/Credit/Balance Excel layout.

Handles the common format:
    Date | Reference | Narration | Debit | Credit | Balance

This is a simpler layout than the OYO category-matrix cashbook. The parser
auto-detects which format a file uses and delegates accordingly.
"""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Optional

import openpyxl

from ..dates import parse_date
from ..models import CashbookEntry
from ..money import parse_money, quantize
from .cashbook import CashbookResult

_ZERO = Decimal("0")


def _norm(cell) -> str:
    return str(cell).strip().lower() if cell is not None else ""


def _find_header_row(grid: list[list]) -> Optional[int]:
    """Find a row with 'date' plus 'debit'/'withdrawal' — the standard layout."""
    for i, row in enumerate(grid[:20]):
        labels = {_norm(c) for c in row}
        has_date = any("date" in l for l in labels)
        has_debit = any(w in l for l in labels for w in ("debit", "withdrawal"))
        if has_date and has_debit:
            return i
    return None


def _map_columns(header: list) -> dict:
    cols = {}
    for i, cell in enumerate(header):
        label = _norm(cell)
        if not label:
            continue
        if "date" in label and "col_date" not in cols:
            cols["col_date"] = i
        elif label in ("reference", "reference no.", "ref", "ref no."):
            cols["col_ref"] = i
        elif label in ("narration", "description", "particulars", "details"):
            cols["col_desc"] = i
        elif "debit" in label or "withdrawal" in label:
            cols["col_debit"] = i
        elif "credit" in label or "deposit" in label:
            cols["col_credit"] = i
        elif "balance" in label and "col_balance" not in cols:
            cols["col_balance"] = i
    return cols


_OPENING_RE = re.compile(r"opening\s*balance", re.IGNORECASE)


def parse_cashbook_standard(path: str, sheet: Optional[str] = None) -> CashbookResult:
    """Parse a standard Debit/Credit/Balance cashbook Excel file."""
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb[sheet] if sheet else wb[wb.sheetnames[0]]
    grid = [list(r) for r in ws.iter_rows(values_only=True)]

    hi = _find_header_row(grid)
    if hi is None:
        raise ValueError("Could not find cashbook header row (need 'Date' + 'Debit')")

    cols = _map_columns(grid[hi])
    col_date = cols.get("col_date", 0)
    col_desc = cols.get("col_desc", cols.get("col_ref", 2))
    col_ref = cols.get("col_ref")
    col_debit = cols.get("col_debit")
    col_credit = cols.get("col_credit")
    col_balance = cols.get("col_balance")

    # Look for opening balance in metadata rows above the header
    opening = None
    for i in range(min(hi, 10)):
        row = grid[i]
        text = " ".join(str(c) for c in row if c is not None)
        if _OPENING_RE.search(text):
            for c in row:
                v = parse_money(c)
                if v is not None and v != _ZERO:
                    opening = v
                    break

    entries: list[CashbookEntry] = []
    flow: list = []
    max_col = max(col_date, col_debit or 0, col_credit or 0, col_balance or 0) + 2

    for r_i, row in enumerate(grid[hi + 1:], start=hi + 1):
        row = list(row) + [None] * (max_col - len(row))

        d = parse_date(row[col_date])
        if d is None:
            continue

        desc = str(row[col_desc] or "").replace("\n", " ").strip()
        ref = str(row[col_ref] or "").strip() if col_ref is not None else None

        debit = parse_money(row[col_debit]) if col_debit is not None else None
        credit = parse_money(row[col_credit]) if col_credit is not None else None

        # Standard sign convention: credits are money in (+), debits are money out (-)
        amount = _ZERO
        if credit is not None:
            amount += abs(credit)
        if debit is not None:
            amount -= abs(debit)

        if amount == _ZERO and debit is None and credit is None:
            continue

        entries.append(CashbookEntry(
            row_index=r_i, date=d, description=desc,
            category="General",  # no category matrix in this format
            amount=quantize(amount),
            sheet_ref=ref,
            row_total=quantize(amount),
        ))

        flow.append(("txn", quantize(amount)))

    # If no explicit opening found, derive from first balance - first amount
    if opening is None and entries and col_balance is not None:
        first_data_row = grid[hi + 1]
        first_data_row = list(first_data_row) + [None] * (max_col - len(first_data_row))
        first_bal = parse_money(first_data_row[col_balance])
        if first_bal is not None:
            opening = quantize(first_bal - entries[0].amount)

    return CashbookResult(
        entries=entries,
        opening=opening,
        categories=["General"],
        flow=flow,
    )


def is_standard_cashbook(path: str) -> bool:
    """Check if an Excel file uses the standard Debit/Credit/Balance layout
    rather than the OYO category-matrix format."""
    try:
        wb = openpyxl.load_workbook(path, data_only=True)
        ws = wb[wb.sheetnames[0]]
        grid = [list(r) for r in ws.iter_rows(values_only=True, max_row=15)]
        return _find_header_row(grid) is not None
    except Exception as e:
        # Could not even open it — that is a read failure, NOT evidence that the
        # file isn't a cashbook. Say so rather than quietly answering "no".
        from ..problems import record
        record(f"checking whether {path} is a cashbook", e,
               detail="treated as 'not a cashbook' because it could not be read")
        return False

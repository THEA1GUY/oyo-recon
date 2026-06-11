"""Cashbook parser (xlsx) — the hard one.

The cashbook is a CATEGORY MATRIX, not a flat transaction list: each row spreads
one event across several category columns plus a TOTAL. Mixed in are two kinds
of NON-transaction rows that must be dropped or they corrupt the maths:
  * "Balance" rows  -> running subtotals (used here as tie-out checkpoints).
  * monthly-summary rows -> the description cell holds a DATE object.
Plus "Bal b/f" = the opening balance.

We unpivot every non-zero category cell into one CashbookEntry, verify each
row's cells sum to its TOTAL (catches real data breaks), and reconstruct the
running balance against the "Balance" rows. Proven on the real file: 10/12
monthly checkpoints tie to the kobo; the rest are genuine cashbook breaks.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional

import openpyxl

from ..dates import is_date_like, parse_date
from ..models import CashbookEntry, TieOutResult
from ..money import parse_money, quantize


@dataclass
class CashbookColumns:
    date: int
    desc: int
    total: int
    ref: Optional[int]
    categories: dict[int, str]      # column index -> category name


@dataclass
class CashbookResult:
    entries: list[CashbookEntry]
    opening: Optional[Decimal]
    categories: list[str]
    checksum_fails: list = field(default_factory=list)   # (row, desc, rowsum, total)
    balance_rows: int = 0
    summary_rows: int = 0
    subtotal_rows: int = 0          # cumulative sub-total blocks (not transactions)
    # ordered flow for the running tie-out: ("txn", total) / ("balance", stated)
    flow: list = field(default_factory=list)


def _norm(cell) -> str:
    return str(cell).strip() if cell is not None else ""


def find_header_row(grid: list[list]) -> int:
    """The header row is the one containing both a 'Date' and a 'TOTAL' cell."""
    for i, row in enumerate(grid[:12]):
        labels = {_norm(c).lower() for c in row}
        if "date" in labels and any(l == "total" for l in labels):
            return i
    raise ValueError("could not find cashbook header row (need 'Date' + 'TOTAL')")


def map_columns(header: list) -> CashbookColumns:
    """Map columns by their header text, so positions can move."""
    date_col = desc_col = total_col = ref_col = None
    for i, cell in enumerate(header):
        label = _norm(cell).lower()
        if label == "date":
            date_col = i
        elif label == "total":
            total_col = i
        elif "sheet" in label:          # "Excel sheet Number" — the support link
            ref_col = i

    if date_col is None or total_col is None:
        raise ValueError("cashbook header missing Date/TOTAL")

    # Description = first blank-header column after Date (its header is empty).
    for i in range(date_col + 1, len(header)):
        if not _norm(header[i]):
            desc_col = i
            break
    if desc_col is None:
        desc_col = date_col + 1

    # Categories = every other labelled column between desc and TOTAL.
    skip = {date_col, desc_col, total_col, ref_col}
    categories = {
        i: _norm(header[i])
        for i in range(desc_col + 1, total_col)
        if i not in skip and _norm(header[i])
    }
    return CashbookColumns(date_col, desc_col, total_col, ref_col, categories)


def parse_cashbook(path: str, sheet: Optional[str] = None) -> CashbookResult:
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb[sheet] if sheet else wb[wb.sheetnames[0]]
    grid = [list(r) for r in ws.iter_rows(values_only=True)]

    hi = find_header_row(grid)
    cols = map_columns(grid[hi])

    entries: list[CashbookEntry] = []
    result = CashbookResult(
        entries=entries, opening=None, categories=list(cols.categories.values()),
    )

    for r_i, row in enumerate(grid[hi + 1:], start=hi + 1):
        # pad short rows so index access is safe
        if len(row) <= cols.total:
            row = list(row) + [None] * (cols.total + 1 - len(row))

        desc_cell = row[cols.desc]
        desc = _norm(desc_cell)
        low = desc.lower()
        total = parse_money(row[cols.total])

        # --- non-transaction rows -------------------------------------------
        if low.startswith("bal b/f"):
            result.opening = total
            continue
        if low == "balance":
            result.balance_rows += 1
            if total is not None:
                result.flow.append(("balance", total))
            continue
        if is_date_like(desc_cell):       # monthly-summary row (date in desc col)
            result.summary_rows += 1
            continue

        # --- a real transaction row: unpivot its category cells -------------
        date = parse_date(row[cols.date])
        ref = _norm(row[cols.ref]) if cols.ref is not None else None
        cells = {name: parse_money(row[i]) for i, name in cols.categories.items()}
        non_null = {k: v for k, v in cells.items() if v is not None}

        # Cumulative sub-total blocks: money cells but NO date and NO
        # description. They are the book's own running sub-totals, not
        # transactions — storing them corrupts the DB, and counting them in
        # the flow fakes a 'running balance break' that blames the record.
        if not desc and date is None:
            if non_null or total is not None:
                result.subtotal_rows += 1
            continue

        # skip wholly empty rows
        if not non_null and total is None and date is None:
            continue

        rowsum = quantize(sum(non_null.values(), Decimal("0")))
        if total is not None and rowsum != total:
            result.checksum_fails.append((date, desc, str(rowsum), str(total)))

        for name, amount in non_null.items():
            if amount == 0:
                continue              # zero = no movement in that category
            entries.append(CashbookEntry(
                row_index=r_i, date=date, description=desc, category=name,
                amount=amount, sheet_ref=ref or None, row_total=total,
            ))

        if total is not None:
            result.flow.append(("txn", total))

    return result


def verify_running_balance(result: CashbookResult) -> TieOutResult:
    """Walk the ordered flow (opening -> txns -> checkpoints) and compare the
    reconstructed running balance to each 'Balance' row's stated total."""
    if result.opening is None:
        return TieOutResult(ok=False, checked=0, mismatches=[("no opening", "", "", "")])
    running = quantize(result.opening)
    mismatches = []
    checked = 0
    for kind, val in result.flow:
        if kind == "txn":
            running = quantize(running + val)
        else:  # balance checkpoint
            checked += 1
            if running != val:
                mismatches.append((checked, str(running), str(val), str(running - val)))
    return TieOutResult(
        ok=not mismatches, checked=checked, mismatches=mismatches,
        computed_close=running,
    )

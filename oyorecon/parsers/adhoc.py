"""Adhoc support-file parser (xlsx) — the staff sub-ledgers behind the cashbook.

Two shapes, one per purpose:
  * WAGES   — full payroll: NAMES, GROSS SALARY, PAYE, NET ALL.  (NET = GROSS - PAYE)
  * TO BANK — the actual transfer instructions: TRANSFER REF, NAMES, AMOUNT, account.

Layout wanders (Jan's TO-BANK table sits on Sheet2, March's on Sheet1), so we
scan every sheet, find the header row by its 'NAMES' cell, map columns by name,
and classify the shape. We DON'T decide which table is authoritative — that's an
HITL plan decision (the WAGES total covers all staff; only a subset flows through
this account). The parser just surfaces every table it finds, with integrity
checks attached.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

import openpyxl

from ..models import AdhocEntry
from ..money import parse_money, quantize

# header label -> canonical field
_NAME = ("NAMES", "NAME")
_AMOUNT = ("AMOUNT",)
_NET = ("NET ALL.", "NET ALL", "NET")
_GROSS = ("GROSS SALARY", "GROSS")
_PAYE = ("PAYE",)
_BANK = ("BANK",)
_ACCT = ("ACCOUNT NUMBER", "ACCT NO", "ACCOUNT NO")
_REF = ("TRANSFER REF.", "TRANSFER REF", "REF")
_STATION = ("STATION",)


@dataclass
class AdhocTable:
    file: str
    sheet: str
    shape: str                      # "WAGES" | "TO_BANK" | "UNKNOWN"
    amount_column: str
    entries: list[AdhocEntry]
    total: Decimal
    integrity_ok: Optional[bool] = None   # WAGES: does GROSS - PAYE == NET?
    notes: str = ""


def _norm(cell) -> str:
    return str(cell).strip().upper() if cell is not None else ""


def _find_col(header: list, names: tuple) -> Optional[int]:
    for i, cell in enumerate(header):
        if _norm(cell) in names:
            return i
    return None


def _find_header_row(grid: list[list]) -> Optional[int]:
    for i, row in enumerate(grid[:8]):
        if any(_norm(c) in _NAME for c in row):
            return i
    return None


def _parse_sheet(file: str, sheet: str, grid: list[list]) -> Optional[AdhocTable]:
    hi = _find_header_row(grid)
    if hi is None:
        return None
    header = grid[hi]
    name_c = _find_col(header, _NAME)
    amount_c = _find_col(header, _AMOUNT)
    net_c = _find_col(header, _NET)
    gross_c = _find_col(header, _GROSS)
    paye_c = _find_col(header, _PAYE)
    bank_c = _find_col(header, _BANK)
    acct_c = _find_col(header, _ACCT)
    ref_c = _find_col(header, _REF)
    station_c = _find_col(header, _STATION)

    # classify shape + pick the authoritative amount column
    if gross_c is not None and paye_c is not None and net_c is not None:
        shape, amt_c, amt_name = "WAGES", net_c, "NET ALL."
    elif amount_c is not None:
        shape, amt_c, amt_name = "TO_BANK", amount_c, "AMOUNT"
    elif net_c is not None:
        shape, amt_c, amt_name = "TO_BANK", net_c, "NET ALL."
    else:
        return None   # no usable amount column

    entries: list[AdhocEntry] = []
    g_sum = p_sum = n_sum = Decimal("0")
    for r_i, row in enumerate(grid[hi + 1:], start=hi + 1):
        def cell(idx):
            return row[idx] if idx is not None and idx < len(row) else None

        name = str(cell(name_c)).strip() if cell(name_c) else ""
        amount = parse_money(cell(amt_c))
        # Skip blanks and any total-type row: "TOTAL", "GRAND TOTAL", "SUB-TOTAL".
        # (No real staff name contains the word TOTAL.)
        if not name or amount is None or "TOTAL" in name.upper():
            continue
        gross = parse_money(cell(gross_c))
        paye = parse_money(cell(paye_c))
        if gross is not None:
            g_sum += gross
        if paye is not None:
            p_sum += paye
        net = parse_money(cell(net_c))
        if net is not None:
            n_sum += net
        entries.append(AdhocEntry(
            row_index=r_i, name=name, amount=amount, gross=gross, paye=paye,
            bank=(str(cell(bank_c)).strip() if cell(bank_c) else None),
            account_number=(str(cell(acct_c)).strip() if cell(acct_c) else None),
            transfer_ref=(str(cell(ref_c)).strip() if cell(ref_c) else None),
            station=(str(cell(station_c)).strip() if cell(station_c) else None),
        ))

    if not entries:
        return None

    total = quantize(sum((e.amount for e in entries), Decimal("0")))
    integrity = None
    notes = ""
    if shape == "WAGES":
        integrity = quantize(g_sum - p_sum) == quantize(n_sum)
        notes = f"GROSS {quantize(g_sum)} - PAYE {quantize(p_sum)} = NET {quantize(n_sum)}"
    return AdhocTable(file=file, sheet=sheet, shape=shape, amount_column=amt_name,
                      entries=entries, total=total, integrity_ok=integrity, notes=notes)


def parse_adhoc(path: str) -> list[AdhocTable]:
    """Return every staff table found across all sheets of an adhoc file."""
    wb = openpyxl.load_workbook(path, data_only=True)
    tables: list[AdhocTable] = []
    for sheet in wb.sheetnames:
        grid = [list(r) for r in wb[sheet].iter_rows(values_only=True)]
        table = _parse_sheet(path, sheet, grid)
        if table is not None:
            tables.append(table)
    return tables

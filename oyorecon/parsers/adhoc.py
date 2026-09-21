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

Robust to wording changes: column mapping is tried by EXACT header label first
(fast, free, certain). Only if that fails do we ask the AI to read the columns
by meaning — and then code VERIFIES the AI's guess against the real cell values
(the 'name' column must be text, the 'amount' column must be money) before it is
ever trusted. So OYO can rename their headers and the parser still works, without
the AI being able to silently corrupt a total.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from python_calamine import CalamineWorkbook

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

    # WHICH MONTH THIS SCHEDULE BELONGS TO.
    #
    # Supporting schedules carry no date column — they are a list of payees for
    # a transfer whose date lives on the covering document. Without a period the
    # matching engine (which is entirely date-driven) silently ignores them, and
    # the whole schedule drops out of the reconciliation while every file still
    # reports as "read". That failure hid hundreds of millions once; the field
    # exists so it cannot happen quietly again.
    period: Optional[str] = None          # "YYYY-MM"
    period_source: str = ""               # how we know — filename | ref | ai | none


@dataclass
class _ColMap:
    """Where each field lives in a sheet. header_row is the 0-based row index."""
    header_row: int
    name: Optional[int] = None
    amount: Optional[int] = None
    net: Optional[int] = None
    gross: Optional[int] = None
    paye: Optional[int] = None
    bank: Optional[int] = None
    acct: Optional[int] = None
    ref: Optional[int] = None
    station: Optional[int] = None
    source: str = "headers"          # "headers" | "ai" — how we found the mapping


def _norm(cell) -> str:
    return str(cell).strip().upper() if cell is not None else ""


def _find_col(header: list, names: tuple) -> Optional[int]:
    for i, cell in enumerate(header):
        if _norm(cell) in names:
            return i
    return None


def _find_cols(header: list, names: tuple) -> list[int]:
    return [i for i, cell in enumerate(header) if _norm(cell) in names]


def _pick_name_col(header: list, net: Optional[int], amount: Optional[int],
                   gross: Optional[int]) -> Optional[int]:
    """Pick the NAMES column that belongs to the amounts we will sum.

    Real OYO WAGE sheets hold two blocks side by side (a transfer list and the
    payroll proper), EACH with its own NAMES column. Taking the first one pairs
    names from one block with money from the other — rows present in only one
    block get silently dropped. So: of all NAMES columns, take the one nearest
    to (preferably left of) the authoritative amount column.
    """
    name_cols = _find_cols(header, _NAME)
    if not name_cols:
        return None
    if len(name_cols) == 1:
        return name_cols[0]
    # same preference order as the shape decision below: NET, AMOUNT, GROSS
    target = next((c for c in (net, amount, gross) if c is not None), None)
    if target is None:
        return name_cols[0]
    left = [c for c in name_cols if c < target]
    return max(left) if left else min(name_cols, key=lambda c: abs(c - target))


def _find_header_row(grid: list[list]) -> Optional[int]:
    for i, row in enumerate(grid[:8]):
        if any(_norm(c) in _NAME for c in row):
            return i
    return None


def _resolve_by_headers(grid: list[list]) -> Optional[_ColMap]:
    """Map columns by EXACT header label. Fast, free, certain. None if no
    'NAMES'-style header row is found (then we fall back to the AI)."""
    hi = _find_header_row(grid)
    if hi is None:
        return None
    h = grid[hi]
    amount = _find_col(h, _AMOUNT)
    net = _find_col(h, _NET)
    gross = _find_col(h, _GROSS)
    return _ColMap(
        header_row=hi, source="headers",
        name=_pick_name_col(h, net, amount, gross), amount=amount,
        net=net, gross=gross,
        paye=_find_col(h, _PAYE), bank=_find_col(h, _BANK),
        acct=_find_col(h, _ACCT), ref=_find_col(h, _REF),
        station=_find_col(h, _STATION))


def _resolve_by_ai(grid: list[list]) -> Optional[_ColMap]:
    """Fallback: let the AI read the columns by meaning (handles renamed
    headers). Returns a mapping to be VERIFIED before use. None if AI is off or
    the response is unusable."""
    from ..ai import map_columns_ai            # lazy: no hard AI dependency
    out = map_columns_ai(grid[:12])
    if not out:
        return None
    cols = out.get("columns") or {}
    hr = out.get("header_row")
    if not isinstance(hr, int) or not (0 <= hr < len(grid)):
        return None

    def idx(key):
        v = cols.get(key)
        return v if isinstance(v, int) and 0 <= v < 200 else None

    return _ColMap(
        header_row=hr, source="ai",
        name=idx("name"), amount=idx("amount"), net=idx("net"),
        gross=idx("gross"), paye=idx("paye"), bank=idx("bank"),
        acct=idx("account_number"), ref=idx("transfer_ref"),
        station=idx("station"))


def _col_values(grid: list[list], header_row: int, col: int) -> list:
    """The data cells under one column (rows after the header)."""
    out = []
    for row in grid[header_row + 1:]:
        out.append(row[col] if col < len(row) else None)
    return out


def _verify_colmap(grid: list[list], cm: _ColMap) -> bool:
    """Code check on a (usually AI-proposed) mapping: the NAME column must be
    mostly text, and the chosen AMOUNT/NET column must be mostly money. This is
    the guardrail that stops a wrong AI guess from ever feeding the totals."""
    if cm.name is None:
        return False
    amt_col = cm.amount if cm.amount is not None else cm.net
    if amt_col is None:
        return False

    names = _col_values(grid, cm.header_row, cm.name)
    amts = _col_values(grid, cm.header_row, amt_col)

    def is_text_name(v):
        s = str(v).strip() if v is not None else ""
        return bool(s) and parse_money(v) is None and any(ch.isalpha() for ch in s)

    name_hits = [v for v in names if str(v).strip()]
    amt_hits = [v for v in amts if str(v).strip()]
    if len(name_hits) < 3 or len(amt_hits) < 3:
        return False
    name_ok = sum(is_text_name(v) for v in name_hits) / len(name_hits)
    amt_ok = sum(parse_money(v) is not None for v in amt_hits) / len(amt_hits)
    return name_ok >= 0.6 and amt_ok >= 0.6


def _has_content(grid: list[list], min_cells: int = 3) -> bool:
    """True if the grid has at least a few non-empty cells. Guards against
    wasting an AI call interpreting a genuinely blank sheet — real files had
    leftover unused Sheet2/Sheet3 tabs (Excel creates these by default) with
    zero actual content, and 16 of 17 AI fallback calls measured during a
    real ingest were spent on exactly this: asking an LLM what the columns
    of a blank sheet mean."""
    count = 0
    for row in grid[:12]:
        for v in row:
            if v is not None and str(v).strip():
                count += 1
                if count >= min_cells:
                    return True
    return False


def _parse_sheet(file: str, sheet: str, grid: list[list]) -> Optional[AdhocTable]:
    if not _has_content(grid):
        return None
    cm = _resolve_by_headers(grid)
    if cm is None:                       # headers didn't match -> ask the AI, then verify
        cm = _resolve_by_ai(grid)
        if cm is not None and not _verify_colmap(grid, cm):
            cm = None
    if cm is None:
        return None

    hi = cm.header_row
    name_c, amount_c = cm.name, cm.amount
    net_c, gross_c, paye_c = cm.net, cm.gross, cm.paye
    bank_c, acct_c, ref_c, station_c = cm.bank, cm.acct, cm.ref, cm.station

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
    if cm.source == "ai":
        # flag it: a human should glance at any sheet the AI had to interpret
        notes = (notes + " | " if notes else "") + \
            "columns mapped by AI (headers didn't match) — verified by code"
    return AdhocTable(file=file, sheet=sheet, shape=shape, amount_column=amt_name,
                      entries=entries, total=total, integrity_ok=integrity, notes=notes)


def parse_adhoc(path: str) -> list[AdhocTable]:
    """Return every staff table found across all sheets of an adhoc file.

    Was openpyxl (~8-9s/file on the real 28-file set); calamine reads the
    same file in ~0.01s. It's read-only, which is all this ever needed.
    """
    wb = CalamineWorkbook.from_path(path)
    tables: list[AdhocTable] = []
    for sheet in wb.sheet_names:
        grid = wb.get_sheet_by_name(sheet).to_python()
        table = _parse_sheet(path, sheet, grid)
        if table is not None:
            tables.append(table)
    return tables

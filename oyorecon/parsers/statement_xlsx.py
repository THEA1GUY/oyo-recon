"""Bank statement parser for Excel (.xlsx) files.

Handles the standard Nigerian bank statement layout:
    Value Date | Transaction ID | Description | Debit | Credit | Balance | Remarks

Auto-detects the header row by looking for a row containing 'date' and
either 'debit' or 'withdrawal'. Supports variations in column names.
"""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Optional

import openpyxl

from ..dates import parse_date
from ..models import BankLine
from ..money import parse_money, quantize

_ZERO = Decimal("0")


def _norm(cell) -> str:
    return str(cell).strip().lower() if cell is not None else ""


def _find_header_row(grid: list[list]) -> Optional[int]:
    """The header row contains both a 'date' word and a 'debit'/'withdrawal' word."""
    for i, row in enumerate(grid[:20]):
        labels = {_norm(c) for c in row}
        has_date = any("date" in l for l in labels)
        has_debit = any(w in l for l in labels for w in ("debit", "withdrawal"))
        if has_date and has_debit:
            return i
    return None


def _map_columns(header: list) -> dict:
    """Map column indices by fuzzy header name matching."""
    cols = {}
    for i, cell in enumerate(header):
        label = _norm(cell)
        if not label:
            continue
        if "date" in label and "col_date" not in cols:
            cols["col_date"] = i
        elif "tran" in label and "id" in label:
            cols["col_tran_id"] = i
        elif label in ("description", "narration", "particulars", "details"):
            cols["col_desc"] = i
        elif "debit" in label or "withdrawal" in label:
            cols["col_debit"] = i
        elif "credit" in label or "deposit" in label or "lodgement" in label:
            cols["col_credit"] = i
        elif "balance" in label and "col_balance" not in cols:
            cols["col_balance"] = i
        elif label in ("reference", "reference no.", "ref", "ref no."):
            cols["col_ref"] = i
        elif "remark" in label or "memo" in label:
            cols["col_remarks"] = i
    return cols


_OPENING_RE = re.compile(r"opening\s*balance", re.IGNORECASE)
_CLOSING_RE = re.compile(r"closing\s*balance", re.IGNORECASE)


def _extract_header_balances(grid: list[list], header_row: int) -> dict:
    """Pull opening/closing balances from metadata rows above the header."""
    opening = closing = None
    for i in range(min(header_row, 10)):
        row = grid[i]
        text = " ".join(str(c) for c in row if c is not None)
        if _OPENING_RE.search(text):
            # find the first numeric cell in the row
            for c in row:
                v = parse_money(c)
                if v is not None and v != _ZERO:
                    opening = v
                    break
        if _CLOSING_RE.search(text):
            for c in row:
                v = parse_money(c)
                if v is not None and v != _ZERO:
                    closing = v
                    break
    # also check rows after all data for closing balance
    for i in range(len(grid) - 5, len(grid)):
        if i < 0:
            continue
        row = grid[i]
        text = " ".join(str(c) for c in row if c is not None)
        if _CLOSING_RE.search(text):
            for c in row:
                v = parse_money(c)
                if v is not None and v != _ZERO:
                    closing = v
                    break
    return {"opening": opening, "closing": closing}


def parse_statement_xlsx(path: str, sheet: Optional[str] = None) -> list[BankLine]:
    """Parse every transaction line from an Excel bank statement."""
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb[sheet] if sheet else wb[wb.sheetnames[0]]
    grid = [list(r) for r in ws.iter_rows(values_only=True)]

    hi = _find_header_row(grid)
    if hi is None:
        raise ValueError("Could not find statement header row (need 'Date' + 'Debit'/'Withdrawal')")

    cols = _map_columns(grid[hi])
    col_date = cols.get("col_date", 0)
    col_desc = cols.get("col_desc", cols.get("col_ref", 2))
    col_debit = cols.get("col_debit")
    col_credit = cols.get("col_credit")
    col_balance = cols.get("col_balance")
    col_tran_id = cols.get("col_tran_id")
    col_remarks = cols.get("col_remarks")

    lines: list[BankLine] = []
    idx = 0
    for row in grid[hi + 1:]:
        # pad short rows
        row = list(row) + [None] * (max(col_date, col_debit or 0, col_credit or 0, col_balance or 0) + 2 - len(row))

        d = parse_date(row[col_date])
        if d is None:
            continue  # skip non-transaction rows (subtotals, blanks, closing row)

        desc = str(row[col_desc] or "").replace("\n", " ").strip()
        if not desc:
            desc = "Description missing"
        tran_id = str(row[col_tran_id] or "").strip() if col_tran_id is not None else ""

        debit = parse_money(row[col_debit]) if col_debit is not None else None
        credit = parse_money(row[col_credit]) if col_credit is not None else None
        running = parse_money(row[col_balance]) if col_balance is not None else None

        amount = _ZERO
        if debit is not None:
            amount -= abs(debit)   # debit = money out
        if credit is not None:
            amount += abs(credit)  # credit = money in

        # skip zero-amount rows (subtotal rows sometimes have 0)
        if amount == _ZERO and debit is None and credit is None:
            continue

        narration = desc
        if col_remarks is not None:
            remark = str(row[col_remarks] or "").strip()
            if remark:
                narration = f"{desc} [{remark}]"

        _FEE_PATTERNS = ("COMM", "VAT", "MONEY TRANSFER LEVY", "SMS ALERT",
                         "REV COMM", "REV VAT", "BANK CHARGE", "MAINTENANCE CHARGE",
                         "STAMP DUTY", "COT", "SERVICE CHARGE")
        is_fee = any(p in narration.upper() for p in _FEE_PATTERNS)
        is_reversal = bool(re.match(r"^\s*(?:REV|REVERSAL)\b", narration, re.IGNORECASE))

        lines.append(BankLine(
            row_index=idx, page=0, date=d, tran_id=tran_id,
            narration=narration, amount=quantize(amount),
            running_balance=running,
            is_fee=is_fee, is_reversal=is_reversal,
        ))
        idx += 1
    return lines


def parse_statement_xlsx_header(path: str, sheet: Optional[str] = None) -> dict:
    """Extract opening/closing balances from an Excel bank statement."""
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb[sheet] if sheet else wb[wb.sheetnames[0]]
    grid = [list(r) for r in ws.iter_rows(values_only=True)]

    hi = _find_header_row(grid) or 4
    header = _extract_header_balances(grid, hi)

    # if we didn't find explicit opening/closing text, use the first/last balance cell
    if header["opening"] is None or header["closing"] is None:
        cols = _map_columns(grid[hi]) if hi < len(grid) else {}
        col_balance = cols.get("col_balance")
        if col_balance is not None:
            # scan data rows for first/last valid balance
            for row in grid[hi + 1:]:
                row = list(row) + [None] * (col_balance + 2 - len(row))
                d = parse_date(row[cols.get("col_date", 0)])
                bal = parse_money(row[col_balance])
                if d is not None and bal is not None:
                    if header["opening"] is None:
                        # opening = balance before first transaction
                        # (first_balance - first_amount)
                        col_debit = cols.get("col_debit")
                        col_credit = cols.get("col_credit")
                        amt = _ZERO
                        if col_debit is not None:
                            dv = parse_money(row[col_debit])
                            if dv: amt -= abs(dv)
                        if col_credit is not None:
                            cv = parse_money(row[col_credit])
                            if cv: amt += abs(cv)
                        header["opening"] = quantize(bal - amt)
                    break
            # closing = last valid balance
            for row in reversed(grid[hi + 1:]):
                row = list(row) + [None] * (col_balance + 2 - len(row))
                bal = parse_money(row[col_balance])
                if bal is not None:
                    header["closing"] = bal
                    break

    return header

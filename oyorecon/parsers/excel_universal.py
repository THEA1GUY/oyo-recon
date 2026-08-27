"""Universal Excel reader — reads ANY spreadsheet and uses AI to understand it.

This is the general-purpose ingest layer. Instead of hardcoded column names,
it reads the raw grid from every sheet, sends a sample to the AI, and gets
back a structured schema telling us:
  • What kind of file this is (statement / cashbook / support / other)
  • Where the header row is
  • What each column means (date, amount, description, debit, credit, etc.)
  • Where the opening/closing balances are

The AI's mapping is then used to convert raw rows into BankLine / CashbookEntry
objects. This way, the system works with ANY bank or cashbook layout, not just
the specific formats we happened to see first.
"""
from __future__ import annotations

from .. import policy

import json
import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Optional

import openpyxl

from ..config import settings
from ..dates import parse_date
from ..models import BankLine, CashbookEntry
from ..money import parse_money, quantize

_ZERO = Decimal("0")


# ---------------------------------------------------------------------------
# 1.  Generic grid reader — works with any xlsx
# ---------------------------------------------------------------------------

@dataclass
class SheetData:
    """Raw contents of a single worksheet."""
    name: str
    grid: list[list]           # every row as a list of cell values
    row_count: int
    col_count: int


def read_excel_sheets(path: str, max_sheets: int = 5) -> list[SheetData]:
    """Read up to `max_sheets` worksheets from an Excel file."""
    wb = openpyxl.load_workbook(path, data_only=True)
    sheets = []
    for name in wb.sheetnames[:max_sheets]:
        ws = wb[name]
        grid = [list(r) for r in ws.iter_rows(values_only=True)]
        sheets.append(SheetData(
            name=name, grid=grid,
            row_count=len(grid),
            col_count=max((len(r) for r in grid), default=0),
        ))
    return sheets


def _grid_preview(grid: list[list], max_rows: int = 15) -> list[list]:
    """First N rows, with values stringified for JSON safety."""
    return [
        [_safe(c) for c in row]
        for row in grid[:max_rows]
    ]


def _safe(val) -> str | int | float | None:
    """Make a cell value JSON-safe."""
    if val is None:
        return None
    from datetime import date, datetime
    if isinstance(val, datetime):
        return val.strftime("%d-%b-%Y %H:%M")
    if isinstance(val, date):
        return val.strftime("%d-%b-%Y")
    if isinstance(val, (int, float)):
        return val
    return str(val)


# ---------------------------------------------------------------------------
# 2.  AI schema detection — ask the AI what the columns mean
# ---------------------------------------------------------------------------

_SCHEMA_SYSTEM = (
    "You are an expert financial data analyst. You are given the first rows of "
    "an Excel spreadsheet as a JSON grid (list of rows, each row is a list of "
    "cell values). Your job is to figure out the structure.\n\n"
    "Determine:\n"
    "1. What kind of financial file this is:\n"
    "   - 'statement': A bank statement (transactions from the bank's side)\n"
    "   - 'cashbook': A cash book (the entity's own record of transactions)\n"
    "   - 'support': Supporting schedule (payroll, invoices, receipts, etc.)\n"
    "   - 'chart_of_accounts': Chart of accounts / account codes\n"
    "   - 'other': Something else entirely\n"
    "2. Which row (0-indexed) contains the column headers\n"
    "3. What each column (0-indexed) represents. Map to these standard fields:\n"
    "   - date: Transaction date\n"
    "   - description: Transaction description/narration/particulars\n"
    "   - reference: Reference number / transaction ID / cheque number\n"
    "   - debit: Debit amount (money going out)\n"
    "   - credit: Credit amount (money coming in)\n"
    "   - amount: Single signed amount column (if no separate debit/credit)\n"
    "   - balance: Running balance\n"
    "   - category: Account category / classification\n"
    "   - name: Person/entity name\n"
    "   - account_number: Bank account number\n"
    "   - bank: Bank name\n"
    "   - remarks: Remarks/memo/notes\n"
    "   - ignore: Column with no useful data\n"
    "4. Opening balance: Look for it in metadata rows above the header "
    "(e.g. 'Opening Balance', 'Bal b/f'). Return the numeric value, or null.\n"
    "5. Closing balance: Same, often at the bottom or in metadata. Return "
    "the numeric value, or null.\n\n"
    "RULES:\n"
    "- Only map columns that actually exist in the grid.\n"
    "- Judge by BOTH the header text AND the sample values beneath.\n"
    "- If a column has both debit and credit in one column (signed), use 'amount'.\n"
    "- If debits and credits are in separate columns, use 'debit' and 'credit'.\n"
    "- Return ONLY valid JSON of this exact shape:\n"
    '{"file_type": str, "header_row": int, '
    '"columns": {"<field_name>": int, ...}, '
    '"opening_balance": number|null, "closing_balance": number|null, '
    '"notes": str}'
)


@dataclass
class FileSchema:
    """AI-detected schema of a financial spreadsheet."""
    file_type: str               # statement | cashbook | support | chart_of_accounts | other
    header_row: int              # 0-indexed row number of column headers
    columns: dict[str, int]      # field_name -> column index
    opening_balance: Optional[Decimal] = None
    closing_balance: Optional[Decimal] = None
    notes: str = ""
    ai_used: bool = True


def detect_schema_ai(grid: list[list]) -> Optional[FileSchema]:
    """Ask the AI to identify the file structure. Returns None if AI is unavailable."""
    if not os.getenv(settings.ai.api_key_env):
        return None

    try:
        from oyorecon.ai import _client, fast_model
        client = _client()
        model = fast_model()

        preview = _grid_preview(grid, max_rows=20)
        # Also include the last few rows (might have closing balance)
        if len(grid) > 20:
            preview_text = json.dumps(preview, default=str, indent=1)
            tail = _grid_preview(grid[-5:], max_rows=5)
            preview_text += "\n\n... (rows omitted) ...\n\nLAST 5 ROWS:\n"
            preview_text += json.dumps(tail, default=str, indent=1)
        else:
            preview_text = json.dumps(preview, default=str, indent=1)

        resp = client.chat.completions.create(
            model=model, temperature=0,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": policy.preamble(policy.PARSE) + _SCHEMA_SYSTEM},
                {"role": "user", "content": f"GRID:\n{preview_text}"},
            ],
        )
        raw = json.loads(resp.choices[0].message.content)

        opening = None
        if raw.get("opening_balance") is not None:
            opening = quantize(Decimal(str(raw["opening_balance"])))
        closing = None
        if raw.get("closing_balance") is not None:
            closing = quantize(Decimal(str(raw["closing_balance"])))

        return FileSchema(
            file_type=raw.get("file_type", "other"),
            header_row=raw.get("header_row", 0),
            columns=raw.get("columns", {}),
            opening_balance=opening,
            closing_balance=closing,
            notes=raw.get("notes", ""),
        )
    except Exception as e:
        # AI failed — fall back to heuristic detection. Recorded, because a
        # silent fallback is indistinguishable from the AI having succeeded.
        from ..problems import record
        record("AI column detection for a spreadsheet", e,
               detail="fell back to heuristic detection")
        return None


# ---------------------------------------------------------------------------
# 3.  Heuristic schema detection (no AI fallback)
# ---------------------------------------------------------------------------

def detect_schema_heuristic(grid: list[list]) -> Optional[FileSchema]:
    """Try to detect structure without AI by matching common header keywords."""
    # Find the header row: row with the most non-empty text cells
    best_row, best_count = 0, 0
    for i, row in enumerate(grid[:20]):
        text_count = sum(1 for c in row if c is not None and str(c).strip())
        if text_count > best_count:
            best_count = text_count
            best_row = i

    if best_count < 2:
        return None

    header = grid[best_row]
    columns = {}

    for i, cell in enumerate(header):
        if cell is None:
            continue
        label = str(cell).strip().lower()

        if any(w in label for w in ("date", "value date", "tran date", "posting date")):
            if "date" not in columns:
                columns["date"] = i
        elif any(w in label for w in ("narration", "description", "particulars",
                                       "details", "memo", "transaction detail")):
            columns["description"] = i
        elif any(w in label for w in ("reference", "ref", "tran id", "transaction id",
                                       "cheque", "chq")):
            if "reference" not in columns:
                columns["reference"] = i
        elif any(w in label for w in ("debit", "withdrawal", "dr")):
            columns["debit"] = i
        elif any(w in label for w in ("credit", "deposit", "lodgement", "cr")):
            columns["credit"] = i
        elif "balance" in label:
            columns["balance"] = i
        elif any(w in label for w in ("remark", "note", "memo")):
            columns["remarks"] = i
        elif any(w in label for w in ("category", "account", "code", "type")):
            columns["category"] = i
        elif label == "amount" or label == "total":
            columns["amount"] = i

    if "date" not in columns:
        return None

    # Guess file type
    file_type = "other"
    for row in grid[:5]:
        text = " ".join(str(c) for c in row if c is not None).lower()
        if "statement" in text or "bank" in text:
            file_type = "statement"
            break
        if "cash book" in text or "cashbook" in text:
            file_type = "cashbook"
            break

    # Find opening balance
    opening = None
    for i in range(min(best_row, 10)):
        text = " ".join(str(c) for c in grid[i] if c is not None).lower()
        if "opening" in text or "bal b/f" in text:
            for c in grid[i]:
                v = parse_money(c)
                if v is not None and v != _ZERO:
                    opening = v
                    break

    # Find closing balance
    closing = None
    for i in range(len(grid) - 5, len(grid)):
        if i < 0:
            continue
        text = " ".join(str(c) for c in grid[i] if c is not None).lower()
        if "closing" in text or "balance c/f" in text:
            for c in grid[i]:
                if isinstance(c, (int, float)) and c != 0:
                    closing = quantize(Decimal(str(c)))
                    break
                v = parse_money(c)
                if v is not None and v != _ZERO:
                    closing = v
                    break
            if closing:
                break

    return FileSchema(
        file_type=file_type,
        header_row=best_row,
        columns=columns,
        opening_balance=opening,
        closing_balance=closing,
        ai_used=False,
    )


# ---------------------------------------------------------------------------
# 4.  Schema → typed objects  (BankLine / CashbookEntry)
# ---------------------------------------------------------------------------

def schema_to_bank_lines(grid: list[list], schema: FileSchema) -> list[BankLine]:
    """Convert grid rows to BankLine objects using the AI-detected schema."""
    col_date = schema.columns.get("date")
    col_desc = schema.columns.get("description", schema.columns.get("reference"))
    col_ref = schema.columns.get("reference")
    col_debit = schema.columns.get("debit")
    col_credit = schema.columns.get("credit")
    col_amount = schema.columns.get("amount")
    col_balance = schema.columns.get("balance")
    col_remarks = schema.columns.get("remarks")

    if col_date is None:
        return []

    max_col = max(v for v in schema.columns.values() if isinstance(v, int)) + 2

    lines: list[BankLine] = []
    for r_i, row in enumerate(grid[schema.header_row + 1:]):
        row = list(row) + [None] * (max_col - len(row))

        d = parse_date(row[col_date])
        if d is None:
            continue

        desc = str(row[col_desc] or "").replace("\n", " ").strip() if col_desc is not None else ""
        if not desc:
            desc = "Description missing"
        tran_id = str(row[col_ref] or "").strip() if col_ref is not None else ""

        # Compute signed amount
        amount = _ZERO
        if col_amount is not None:
            v = parse_money(row[col_amount])
            if v is not None:
                amount = v
        else:
            if col_debit is not None:
                v = parse_money(row[col_debit])
                if v is not None:
                    amount -= abs(v)
            if col_credit is not None:
                v = parse_money(row[col_credit])
                if v is not None:
                    amount += abs(v)

        running = None
        if col_balance is not None:
            running = parse_money(row[col_balance])

        narration = desc
        if col_remarks is not None:
            remark = str(row[col_remarks] or "").strip()
            if remark:
                narration = f"{desc} [{remark}]"

        # Fee/reversal detection. SAME list as parsers/statement.py (PDF) and
        # statement_xlsx.py — a fee must be treated identically no matter which
        # format delivered it. "MAINTENANCE" alone is deliberately NOT here: a
        # real payment to a maintenance company is not a fee.
        n_upper = narration.upper()
        _FEE_KW = ("COMM", "VAT", "MONEY TRANSFER LEVY", "SMS ALERT", "REV COMM",
                   "REV VAT", "BANK CHARGE", "MAINTENANCE CHARGE", "STAMP DUTY",
                   "COT", "SERVICE CHARGE")
        import re
        is_fee = any(k in n_upper for k in _FEE_KW)
        is_rev = bool(re.match(r"^\s*(?:REV|REVERSAL)\b", narration, re.IGNORECASE))

        lines.append(BankLine(
            row_index=len(lines), page=0, date=d, tran_id=tran_id,
            narration=narration, amount=quantize(amount),
            running_balance=running, is_fee=is_fee, is_reversal=is_rev,
        ))
    return lines


def schema_to_cashbook_entries(grid: list[list], schema: FileSchema) -> tuple[list[CashbookEntry], list]:
    """Convert grid rows to CashbookEntry objects using the AI-detected schema.
    Returns (entries, flow_list)."""
    col_date = schema.columns.get("date")
    col_desc = schema.columns.get("description", schema.columns.get("reference"))
    col_ref = schema.columns.get("reference")
    col_debit = schema.columns.get("debit")
    col_credit = schema.columns.get("credit")
    col_amount = schema.columns.get("amount")
    col_category = schema.columns.get("category")

    if col_date is None:
        return [], []

    max_col = max(v for v in schema.columns.values() if isinstance(v, int)) + 2

    entries: list[CashbookEntry] = []
    flow: list = []
    for r_i, row in enumerate(grid[schema.header_row + 1:], start=schema.header_row + 1):
        row = list(row) + [None] * (max_col - len(row))

        d = parse_date(row[col_date])
        if d is None:
            continue

        desc = str(row[col_desc] or "").replace("\n", " ").strip() if col_desc is not None else ""
        ref = str(row[col_ref] or "").strip() if col_ref is not None else None
        category = str(row[col_category] or "General").strip() if col_category is not None else "General"

        amount = _ZERO
        if col_amount is not None:
            v = parse_money(row[col_amount])
            if v is not None:
                amount = v
        else:
            if col_credit is not None:
                v = parse_money(row[col_credit])
                if v is not None:
                    amount += abs(v)
            if col_debit is not None:
                v = parse_money(row[col_debit])
                if v is not None:
                    amount -= abs(v)

        if amount == _ZERO:
            continue

        entries.append(CashbookEntry(
            row_index=r_i, date=d, description=desc, category=category,
            amount=quantize(amount), sheet_ref=ref, row_total=quantize(amount),
        ))
        flow.append(("txn", quantize(amount)))

    return entries, flow


# ---------------------------------------------------------------------------
# 5.  Top-level convenience: read file → detect → convert
# ---------------------------------------------------------------------------

def parse_excel_universal(path: str) -> dict:
    """Read any Excel file, detect its schema, and return parsed objects.

    Returns a dict with:
        file_type: str
        schema: FileSchema
        bank_lines: list[BankLine]        (if statement)
        cashbook_entries: list[CashbookEntry]  (if cashbook)
        cashbook_opening: Decimal | None
        header: dict                       (opening/closing balances)
        raw_grid: list[list]
    """
    sheets = read_excel_sheets(path)
    if not sheets:
        raise ValueError(f"No sheets found in {path}")

    # Use the first sheet
    sheet = sheets[0]
    grid = sheet.grid

    # Try AI first, fall back to heuristic
    schema = detect_schema_ai(grid)
    if schema is None:
        schema = detect_schema_heuristic(grid)
    if schema is None:
        raise ValueError(
            f"Could not detect the structure of '{Path(path).name}'. "
            "Please ensure it has column headers (Date, Debit, Credit, etc.)"
        )

    result = {
        "file_type": schema.file_type,
        "schema": schema,
        "bank_lines": [],
        "cashbook_entries": [],
        "cashbook_opening": schema.opening_balance,
        "header": {
            "opening": schema.opening_balance,
            "closing": schema.closing_balance,
        },
        "raw_grid": grid,
        "sheet_name": sheet.name,
    }

    if schema.file_type == "statement":
        result["bank_lines"] = schema_to_bank_lines(grid, schema)
        if result["header"]["closing"] is None or result["header"]["closing"] == _ZERO:
            opening = result["header"]["opening"] or _ZERO
            total_amount = sum((ln.amount for ln in result["bank_lines"]), _ZERO)
            result["header"]["closing"] = quantize(opening + total_amount)
    elif schema.file_type == "cashbook":
        from .cashbook import CashbookResult
        entries, flow = schema_to_cashbook_entries(grid, schema)
        result["cashbook_entries"] = entries
        # Also build a CashbookResult for compatibility
        result["cashbook_result"] = CashbookResult(
            entries=entries,
            opening=schema.opening_balance,
            categories=list({e.category for e in entries}) or ["General"],
            flow=flow,
        )

    return result

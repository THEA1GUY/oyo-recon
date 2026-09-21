"""Bank statement parser (digital PDF, via PyMuPDF).

Proven on the real 120-page OYO statement: reconstructing the running balance
from the parsed amounts reproduces the bank's printed balance on all 2,608
lines, and opening + every transaction lands on the bank's stated closing — to
the kobo. No OCR needed for digital statements.

Key realities handled:
  * Columns: Tran date | Transaction ID | Narration | Withdrawal | Deposit | Running Balance
  * Withdrawals are already negative; deposits positive -> signed `amount`.
  * Each transfer is 3 lines sharing one Transaction ID (payment + COMM + VAT);
    `group_by_tran_id` collapses them when the engine needs the logical payment.
  * Fee lines (COMM/VAT/levy/SMS) and reversals ("REV ...") are flagged.

Was pdfplumber (~35s on the real 120-page statement); PyMuPDF's find_tables()
reads the same table structure in ~20s. Empty cells come back as "" rather
than None, but parse_money("") == parse_money(None) == None, so the row
parsing below is unchanged from the pdfplumber version.
"""
from __future__ import annotations

import re
from decimal import Decimal
from functools import lru_cache

import pymupdf

from ..dates import parse_date
from ..models import BankLine, TieOutResult
from ..money import parse_money, quantize

_HEADER_FIRST_CELL = "Tran date"
_FEE_PATTERNS = ("COMM", "VAT", "MONEY TRANSFER LEVY", "SMS ALERT", "REV COMM",
                 "REV VAT", "BANK CHARGE", "MAINTENANCE CHARGE", "STAMP DUTY",
                 "COT", "SERVICE CHARGE")
_OPENING_RE = re.compile(r"Opening Balance:\s*NGN\s*([\d,]+\.\d{2})", re.IGNORECASE)
_CLOSING_RE = re.compile(r"Closing Balance:\s*NGN\s*([\d,]+\.\d{2})", re.IGNORECASE)


def _is_fee(narration: str) -> bool:
    n = narration.upper()
    return any(p in n for p in _FEE_PATTERNS) or n.startswith(("COMM", "VAT"))


_REVERSAL_RE = re.compile(r"^\s*(?:REV|REVERSAL)\b", re.IGNORECASE)


def _is_reversal(narration: str) -> bool:
    # "REV" must be a standalone token ("REV ...", "REV:", "REV-") — a bare
    # prefix test wrongly flags narrations like "REVENUE SALARY ..." and hides
    # real payments from the salary tie-out.
    return bool(_REVERSAL_RE.match(narration))


def parse_statement_header(pdf_path: str) -> dict:
    """Pull opening/closing balances from the statement's summary box (page 1)."""
    with pymupdf.open(pdf_path) as pdf:
        # sort=True: the summary box's labels and NGN values come back
        # interleaved in raw reading order without it (all labels, then all
        # values), which breaks the regexes below.
        text = pdf[0].get_text(sort=True) or ""
    opening = closing = None
    if m := _OPENING_RE.search(text):
        opening = parse_money(m.group(1))
    if m := _CLOSING_RE.search(text):
        closing = parse_money(m.group(1))
    return {"opening": opening, "closing": closing}


@lru_cache(maxsize=4)
def parse_statement(pdf_path: str) -> list[BankLine]:
    """Parse every transaction line from the statement, in statement order.

    Cached by path: parsing the 120-page PDF costs ~20s, and callers treat the
    result as read-only, so we memoize it for the process lifetime.
    """
    lines: list[BankLine] = []
    idx = 0
    with pymupdf.open(pdf_path) as pdf:
        for page_no, page in enumerate(pdf):
            for table in page.find_tables().tables:
                for row in table.extract():
                    if not row or row[0] == _HEADER_FIRST_CELL:
                        continue
                    d = parse_date(row[0])
                    if d is None:
                        continue  # page header/footer junk, not a transaction
                    tran_id = (row[1] or "").strip()
                    narration = (row[2] or "").replace("\n", " ").strip()
                    withdrawal = parse_money(row[3]) if len(row) > 3 else None
                    deposit = parse_money(row[4]) if len(row) > 4 else None
                    running = parse_money(row[5]) if len(row) > 5 else None

                    amount = Decimal("0")
                    if withdrawal is not None:
                        amount += -abs(withdrawal)   # withdrawals = money out
                    if deposit is not None:
                        amount += abs(deposit)        # deposits = money in

                    lines.append(BankLine(
                        row_index=idx, page=page_no, date=d, tran_id=tran_id,
                        narration=narration, amount=quantize(amount),
                        running_balance=running,
                        is_fee=_is_fee(narration), is_reversal=_is_reversal(narration),
                    ))
                    idx += 1
    return lines


def group_by_tran_id(lines: list[BankLine]) -> dict[str, list[BankLine]]:
    """Group the 3-line FT/COMM/VAT clusters by their shared Transaction ID.

    Lines with a blank Transaction ID are returned each in their own group keyed
    by row index, so nothing is silently merged.
    """
    groups: dict[str, list[BankLine]] = {}
    for ln in lines:
        key = ln.tran_id if ln.tran_id else f"__row{ln.row_index}"
        groups.setdefault(key, []).append(ln)
    return groups


def verify_running_balance(lines: list[BankLine], opening: Decimal) -> TieOutResult:
    """Recompute the running balance from opening + amounts; compare to the
    bank's printed running balance on every line. Zero mismatches => the parse
    is provably correct (right amounts, right signs, right order)."""
    running = quantize(opening)
    mismatches = []
    checked = 0
    for ln in lines:
        running = quantize(running + ln.amount)
        if ln.running_balance is not None:
            checked += 1
            if running != ln.running_balance:
                mismatches.append(
                    (ln.row_index, str(running), str(ln.running_balance),
                     str(running - ln.running_balance))
                )
    return TieOutResult(
        ok=not mismatches, checked=checked, mismatches=mismatches,
        computed_close=running,
    )


def total(lines: list[BankLine]) -> Decimal:
    """Signed sum of all line amounts."""
    return quantize(sum((ln.amount for ln in lines), Decimal("0")))

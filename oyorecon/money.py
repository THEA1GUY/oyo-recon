"""Money handling — exact Decimal arithmetic only.

WHY THIS EXISTS: bank money must be exact. Excel hands us floats that carry
dust at the 8th decimal (e.g. 33447444.290000004), and statements use commas,
currency symbols, parentheses-for-negative, and DR/CR suffixes. Every amount in
the system passes through `parse_money` so it is clean, signed, and quantized to
2 dp before any comparison or sum. Proven on real files: parsing this way
reproduced the bank's own closing balance to the kobo.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Optional, Union

from .config import CENT

Number = Union[int, float, str, Decimal, None]


def quantize(d: Decimal) -> Decimal:
    """Round to 2 dp (kobo), killing float dust. Banker-free, half-up."""
    return d.quantize(CENT, rounding=ROUND_HALF_UP)


def parse_money(val: Number) -> Optional[Decimal]:
    """Parse a messy money value to an exact, 2dp Decimal.

    Returns None for blanks/unparseable cells (so callers can tell "no value"
    apart from a real 0.00). Handles:
      "₦1,234,567.89 DR" -> -1234567.89   (DR = debit/out -> negative)
      "(45,000.00)"       -> -45000.00     (accounting parentheses)
      "$1,234.56"         -> 1234.56
      "1234.56 CR"        -> 1234.56       (CR = credit/in -> positive)
      12345.6700000001    -> 12345.67      (float dust removed)
    """
    if val is None:
        return None
    if isinstance(val, Decimal):
        return quantize(val)
    if isinstance(val, (int, float)):
        return quantize(Decimal(str(val)))

    s = str(val).strip()
    if s == "" or s == "-":
        return None

    upper = s.upper()
    # DR/CR suffix (or prefix) decides sign; strip it before numeric parse.
    sign = 1
    if "DR" in upper:
        sign = -1
    elif "CR" in upper:
        sign = 1

    # Strip currency symbols, commas, whitespace, DR/CR letters.
    cleaned = (
        s.replace(",", "")
        .replace("₦", "")
        .replace("$", "")
        .replace("£", "")
        .replace("€", "")
        .replace("\n", " ")
        .strip()
    )
    cleaned = cleaned.upper().replace("DR", "").replace("CR", "").strip()

    # Accounting negative: (1,234.56) -> -1234.56
    neg_paren = cleaned.startswith("(") and cleaned.endswith(")")
    cleaned = cleaned.strip("()").strip()

    if cleaned in ("", "-"):
        return None
    try:
        d = Decimal(cleaned)
    except InvalidOperation:
        return None

    if neg_paren or sign == -1:
        d = -abs(d)
    return quantize(d)


def format_money(d: Optional[Decimal]) -> str:
    """Human display: ₦1,234,567.89 (negatives in parentheses, accounting style).

    The symbol comes from the tenant's configuration — this product is sold to
    more than one organisation, and not all of them bank in naira.
    """
    if d is None:
        return ""
    from .config import settings
    sym = settings.currency_symbol
    d = quantize(d)
    if d < 0:
        return f"({sym}{-d:,.2f})"
    return f"{sym}{d:,.2f}"


# Kept so existing call sites and any tenant integrations keep working.
format_naira = format_money

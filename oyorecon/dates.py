"""Date handling — normalize every source's date format to a real date object.

The statement writes "03-Jan-2025"; Excel hands us datetime objects; the
cashbook sometimes puts a date in the description cell (its monthly-summary
rows). Everything funnels through `parse_date` so the rest of the system never
touches a raw string. `period_key` buckets a date into its YYYY-MM month.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

# Formats seen across the real files, most-specific first.
_FORMATS = (
    "%d-%b-%Y",    # 03-Jan-2025  (bank statement)
    "%d-%b-%y",    # 03-Jan-25    (2-digit year)
    "%d/%b/%Y",    # 03/Jan/2025
    "%d/%b/%y",    # 03/Jan/25
    "%d/%m/%Y",    # 03/01/2025
    "%Y-%m-%d",    # 2025-01-03   (ISO)
    "%d-%m-%Y",    # 03-01-2025
    "%d-%m-%y",    # 03-01-25
    "%d/%m/%y",    # 03/01/25
    "%m/%d/%Y",    # 01/03/2025   (US, last resort)
)


def parse_date(val) -> Optional[date]:
    """Parse any recognized date form to a date. None if not a date.

    Accepts real datetime/date objects (openpyxl returns these), and strings
    with or without a trailing time component ("2025-02-01 00:00:00").
    """
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val

    s = str(val).strip()
    if not s:
        return None
    # Drop a trailing time part if present ("2025-02-01 00:00:00" -> date).
    head = s.split(" ")[0]
    for candidate in (s, head):
        for fmt in _FORMATS:
            try:
                return datetime.strptime(candidate, fmt).date()
            except ValueError:
                continue
    return None


def is_date_like(val) -> bool:
    """True if the value is (or parses to) a date. Used to spot the cashbook's
    monthly-summary rows, where a date lives in the description column."""
    if isinstance(val, (datetime, date)):
        return True
    return parse_date(val) is not None


def period_key(d: Optional[date]) -> Optional[str]:
    """Bucket a date into its month: date(2025, 1, 3) -> '2025-01'."""
    if d is None:
        return None
    return d.strftime("%Y-%m")


# --- period from a filename --------------------------------------------------
# Support files are usually named by the month they cover ("ADHOC SEPT 2025 TO
# BANK.xlsx"). Three places needed this (the payroll check, the anchored
# matcher, the ingest), so it lives here once rather than being re-derived.

_MONTHS = {m: f"{i:02d}" for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"], 1)}
_MONTHS.update({"sept": "09", "jan": "01", "feb": "02", "aug": "08",
                "oct": "10", "nov": "11", "dec": "12"})


def adhoc_period(filename: str) -> Optional[str]:
    """'ADHOC SEPT 2025 TO BANK.xlsx' -> '2025-09'; None when undatable.

    Longest month-word first, so 'sept' never shadows 'september'.
    """
    import re
    from pathlib import Path
    name = Path(filename).name.lower()
    year = re.search(r"(20\d{2})", name)
    month = next((num for word, num in
                  sorted(_MONTHS.items(), key=lambda kv: -len(kv[0]))
                  if word in name), None)
    return f"{year.group(1)}-{month}" if (year and month) else None

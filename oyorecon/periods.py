"""Working out WHICH MONTH a supporting schedule belongs to.

WHY THIS IS ITS OWN MODULE
    A supporting schedule (a payroll or vendor list) has no date column. It is
    a list of payees behind a single transfer, and the date lives on whatever
    covered that transfer — usually only in the file's NAME.

    That made the period look like a cosmetic detail, so it was never extracted.
    It is not cosmetic. The matching engine is entirely date-driven, so a
    schedule without a period is invisible to it: parsed, counted as "read", and
    then silently excluded from the reconciliation. Hundreds of millions sat
    outside the books that way while every file reported as used.

    So period resolution gets its own module, its own fallback chain, and its
    own loud failure.

THE CHAIN
    1. THE FILENAME. Offices name these files for the month they cover
       ("ADHOC SEPT 2025 TO BANK.xlsx"). It is the most reliable signal there is.
    2. THE TRANSFER REFERENCE inside the rows, which often repeats the month.
    3. THE AI, reading the filename and a sample of the contents. Naming
       conventions differ between organisations, and a model reads
       "PAYROLL_Q3_SEPT.xlsx" or "wages 09-25 final" where a regex will not.
    4. NOTHING. Then we say so, loudly, and the schedule is reported as
       UNUSABLE rather than quietly dropped.

    Every resolution records HOW it was reached (`period_source`), because a
    period inferred by a model is weaker evidence than one stated in a filename,
    and a reviewer is entitled to know which they are looking at.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from . import policy
from .dates import adhoc_period

# ---------------------------------------------------------------------------
# The AI fallback — used only when the deterministic readings fail.
# ---------------------------------------------------------------------------

FILENAME_POLICY = """READING A FILE NAME FOR ITS PERIOD

WHEN: only when the deterministic readers have already failed. They handle the
common shapes; you are here because the name is unusual.

HOW: the file name is EVIDENCE, not decoration. Offices name working papers for
what they contain, and the month is very often in the name even when it is not
in the data. Read it the way a clerk would:
  * month names, abbreviations and misspellings ("SEPT", "SEPTEMBRE", "SETP")
  * numeric months in any order ("09-2025", "2025_09", "0925")
  * quarters or ranges ("Q3", "JUL-SEP") — a range is NOT a single month, so
    return nothing rather than guessing which month within it
  * words like FINAL, REVISED, MISSED, FAILED describe a VERSION, not a period
  * a number that is plainly an amount, a staff count or a reference is not a date

TRUST: return a period only when the name (or the sample rows) actually states
one. If the name carries no month, say so — an unusable schedule that is
reported is safe, while a schedule assigned to the wrong month moves real money
into the wrong reconciliation and is worse than no schedule at all.

Never infer the period from what would make the books balance. You cannot see
the books from here, and if you could, that would be the reason not to.
"""


def _from_filename(name: str) -> Optional[str]:
    return adhoc_period(name)


def _from_reference(entries) -> Optional[str]:
    """The transfer reference on the rows often repeats the month."""
    for e in entries[:20]:
        ref = getattr(e, "transfer_ref", None)
        if ref:
            p = adhoc_period(str(ref))
            if p:
                return p
    return None


def _from_ai(name: str, entries) -> Optional[str]:
    """Let the model read an unusual name. Best-effort and never fatal."""
    from . import ai
    if not ai.ai_available():
        return None
    from pydantic import BaseModel, Field

    class _P(BaseModel):
        period: str = Field("", description='"YYYY-MM", or empty if not stated')
        reasoning: str = ""

    sample = [str(getattr(e, "transfer_ref", "") or getattr(e, "name", ""))[:40]
              for e in entries[:5]]
    try:
        # Only the file name and non-monetary sample text is sent: enough to
        # read a period from, never enough to expose the client's figures.
        got = ai.call_structured(
            policy.preamble(FILENAME_POLICY)
            + '\nReturn JSON: {"period": "YYYY-MM" or "", "reasoning": str}',
            f'file name: {name}\nsample row labels: {sample}',
            _P)
    except Exception:  # noqa: BLE001 — a failed lookup must not fail ingest
        return None
    if got and re.fullmatch(r"\d{4}-\d{2}", got.period or ""):
        return got.period
    return None


def resolve_period(table) -> tuple[Optional[str], str]:
    """Best period for one schedule, and how we reached it.

    Returns (period, source) where source is one of:
    filename | reference | ai | none.
    """
    name = Path(getattr(table, "file", "") or "").name
    entries = list(getattr(table, "entries", []) or [])

    p = _from_filename(name)
    if p:
        return p, "filename"
    p = _from_reference(entries)
    if p:
        return p, "reference"
    p = _from_ai(name, entries)
    if p:
        return p, "ai"
    return None, "none"


def assign_periods(tables) -> list:
    """Stamp every schedule with its period, in place. Returns the same list."""
    for t in tables:
        if getattr(t, "period", None):
            continue
        period, source = resolve_period(t)
        try:
            t.period = period
            t.period_source = source
        except Exception:  # noqa: BLE001 — a frozen/foreign table type
            pass
    return list(tables)


# ---------------------------------------------------------------------------
# Duplicate schedules
# ---------------------------------------------------------------------------

def dedupe_tables(tables) -> tuple[list, list]:
    """Split schedules into (usable, duplicates).

    The same schedule often arrives twice under slightly different names
    ("...FAIL TRANSACTION.xlsx" and "...FAILED TRANSACTION.xlsx"). Both are real
    files, so a rule that every file must be USED would load both and count the
    money twice.

    Identity is (SHAPE, entry count, exact total): two schedules of the SAME
    KIND (both WAGES, or both TO_BANK) listing the same number of payees for
    the same total to the kobo are the same schedule. That is strong enough
    that a coincidence is not a practical concern, and it does not depend on
    anyone naming files consistently.

    The SHAPE is deliberately in the key. A WAGES file and a TO BANK file for
    the same month legitimately have the same count and total (everyone paid,
    net salary == transfer amount) — they are NOT duplicates, they are the two
    halves of one payroll (gross/PAYE verification vs actual transfer). Without
    the shape, the WAGES file would be silently dropped as a "duplicate" of the
    TO BANK file, losing the gross − PAYE = net check with no error. That is a
    silent-loss bug; the key prevents it by only ever collapsing same-kind
    files against each other.
    """
    seen: dict = {}
    usable, dups = [], []
    for t in tables:
        entries = list(getattr(t, "entries", []) or [])
        key = (getattr(t, "shape", "UNKNOWN"), len(entries),
               sum((e.amount for e in entries), _zero()))
        if key in seen:
            dups.append(t)
        else:
            seen[key] = t
            usable.append(t)
    return usable, dups


def _zero():
    from decimal import Decimal
    return Decimal("0")


def unusable_schedules(adhoc_tables) -> list[dict]:
    """Schedules that cannot reach the reconciliation, and why.

    Surfaced so an unplaceable file becomes a stated finding rather than a
    silent omission. This is the completeness rule's teeth: the system is
    allowed to fail to use a document, but never allowed to hide that it did.
    """
    from pathlib import Path
    out = []
    for t in adhoc_tables or []:
        if not getattr(t, "period", None):
            out.append({
                "file": Path(getattr(t, "file", "") or "").name,
                "sheet": getattr(t, "sheet", ""),
                "entries": len(getattr(t, "entries", []) or []),
                "total": getattr(t, "total", _zero()),
                "reason": "no month could be established — this schedule is "
                          "excluded from matching and its value is NOT "
                          "represented in the reconciliation",
            })
    return out

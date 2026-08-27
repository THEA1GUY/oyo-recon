"""Adhoc batch reconciliation — the 'try → reconcile-or-explain → ask' feature.

A salary run is ONE lump in the cashbook but HUNDREDS of transfers on the bank.
We can't brute-force that. Instead we use the support list (WAGES / TO BANK) as
a checklist: each staff entry is matched to its bank transfer by EXACT amount +
fuzzy name. Then, by construction:

        matched (paid)  +  unmatched (failed/returned)  ==  support total

So the leftovers ARE the failures — a named worklist ("these 12 weren't paid").
Code does all the arithmetic; the match is exact-amount, so a wrong name match
can't change a total, only which name a payment is attributed to.

`try_options` runs this for each candidate "authoritative" source and returns
evidence + the targeted question — reconciliation as a conversation, not a stamp.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Optional

from rapidfuzz import fuzz

from .config import settings
from .models import AdhocEntry, BankLine
from .money import quantize

# Words that mark a cashbook row as the salary / adhoc-staff lump. A row whose
# description carries one of these is the books' summary of the payroll run the
# supporting schedule documents — the item the staff transfers pay into.
_SALARY_TOKENS = ("adhoc", "salary", "staff", "wages", "wage", "allowance",
                  "payroll")


def salary_cashbook_row(cb_rows, period: str):
    """Find the cashbook row that records this month's payroll lump.

    Returns the row (or None). The lump is a single cashbook row whose
    description names the staff (e.g. "Adhoc staff January 2025 Allowance") and
    whose amount is negative (a payment out). Fee/charge rows are excluded by
    requiring a salary token. A month with no such row means the payroll was
    not booked — the caller then reports the staff transfers as bank-only,
    never fabricating a cashbook twin.
    """
    from .dates import period_key
    from decimal import Decimal
    cands = []
    for r in cb_rows:
        try:
            total = Decimal(str(r.total))
        except Exception:  # noqa: BLE001 — a malformed total is not a salary lump
            continue
        if (r.date and period_key(r.date) == period and total < 0
                and any(t in (r.description or "").lower() for t in _SALARY_TOKENS)):
            cands.append(r)
    if not cands:
        return None
    # the biggest salary-token row is the lump; a partial row is a second pay run
    return max(cands, key=lambda r: abs(Decimal(str(r.total))))


@dataclass
class BatchResult:
    source: str                       # which support table (file/sheet/shape)
    matched: list = field(default_factory=list)      # [(AdhocEntry, BankLine, score)]
    failures: list = field(default_factory=list)     # AdhocEntry not found in bank
    matched_total: Decimal = Decimal("0")
    failures_total: Decimal = Decimal("0")
    support_total: Decimal = Decimal("0")

    @property
    def ties_out(self) -> bool:
        # always true by construction; a guard against logic regressions
        return quantize(self.matched_total + self.failures_total) == \
            quantize(self.support_total)

    @property
    def coverage(self) -> float:
        n = len(self.matched) + len(self.failures)
        return (len(self.matched) / n) if n else 0.0


def reconcile_batch(
    source: str,
    support_entries: list[AdhocEntry],
    bank_lines: list[BankLine],
    name_threshold: int = 80,
) -> BatchResult:
    """Match each support staffer to a bank transfer by exact amount + fuzzy name."""
    # candidate bank lines: real outgoing payments only
    by_amount: dict[Decimal, list[BankLine]] = defaultdict(list)
    for ln in bank_lines:
        is_fee = getattr(ln, "is_fee", False)
        is_rev = getattr(ln, "is_reversal", False)
        if ln.amount < 0 and not is_fee and not is_rev:
            by_amount[abs(ln.amount)].append(ln)

    used: set[int] = set()
    matched, failures = [], []
    for e in support_entries:
        pool = [ln for ln in by_amount.get(abs(e.amount), [])
                if ln.row_index not in used]
        best, best_score = None, -1.0
        for ln in pool:
            score = fuzz.token_set_ratio(e.name.upper(), ln.narration.upper())
            if score > best_score:
                best, best_score = ln, score
        # SEMANTIC FALLBACK: fuzzy failed (or tied low) but the name may be
        # reordered/abbreviated ("AWAKAN ADEBOWALE" vs "ADEBOWALE OLUFEMI
        # AWAKAN") — exactly what embeddings catch and string-fuzzy misses.
        # Only used when fuzzy did NOT already reach the bar, so it adds
        # recall without disturbing existing exact/fuzzy matches. A high
        # embedding score on a same-amount line is a strong lead; keep the
        # evidence as the similarity score.
        if (best is None or best_score < name_threshold) and pool:
            from .semantic import embed_text
            qv = embed_text(e.name)
            sem_best, sem_score = None, 0.0
            for ln in pool:
                lv = embed_text(ln.narration or "")
                s = sum(x * y for x, y in zip(qv, lv))
                if s > sem_score:
                    sem_best, sem_score = ln, s
            if sem_best is not None and sem_score >= 0.55:
                used.add(sem_best.row_index)
                matched.append((e, sem_best, round(sem_score, 3)))
                continue
        if best is not None and best_score >= name_threshold:
            used.add(best.row_index)
            matched.append((e, best, round(best_score, 1)))
        else:
            failures.append(e)

    matched_total = quantize(sum((abs(e.amount) for e, _, _ in matched), Decimal("0")))
    failures_total = quantize(sum((abs(e.amount) for e in failures), Decimal("0")))
    support_total = quantize(sum((abs(e.amount) for e in support_entries), Decimal("0")))
    return BatchResult(source, matched, failures, matched_total, failures_total,
                       support_total)


def find_bulk_payment(support_total: Decimal, bank_lines: list[BankLine],
                      tolerance_pct: Decimal = Decimal("0.02")) -> list[dict]:
    """Look for a SINGLE bank debit ~= the whole support total (the batch paid in
    one transfer, not staff-by-staff). Returns close candidates, nearest first."""
    target = abs(quantize(support_total))
    tol = target * tolerance_pct
    hits = []
    for ln in bank_lines:
        is_fee = getattr(ln, "is_fee", False)
        is_rev = getattr(ln, "is_reversal", False)
        if ln.amount < 0 and not is_fee and not is_rev:
            diff = abs(abs(ln.amount) - target)
            if diff <= tol:
                hits.append({"date": str(ln.date), "amount": str(ln.amount),
                             "narration": ln.narration[:50], "off_by": str(diff)})
    hits.sort(key=lambda h: Decimal(h["off_by"]))
    return hits


def _bank_window(bank_lines, period: str, carry_days: int) -> list[BankLine]:
    """Bank lines in the period month, plus a carry-forward tail for late clears."""
    year, month = (int(x) for x in period.split("-"))
    start = date(year, month, 1)
    end = (date(year + (month // 12), (month % 12) + 1, 1)
           + timedelta(days=carry_days))
    return [ln for ln in bank_lines if start <= ln.date < end]


def try_options(
    period: str,
    candidate_tables: list,           # list of AdhocTable for this period
    bank_lines: list[BankLine],
    cashbook_salary_paid: Optional[Decimal] = None,
) -> dict:
    """Try reconciling each candidate support table against the bank, and return
    evidence + the targeted question. Nothing is committed — this is the dry-run
    that powers the human's decision."""
    window = _bank_window(bank_lines, period,
                          settings.match.outstanding_window_days)
    options = []
    for t in candidate_tables:
        res = reconcile_batch(f"{t.shape}/{t.sheet}", t.entries, window)
        bulk = find_bulk_payment(res.support_total, window)
        bulk_off_by = Decimal(bulk[0]["off_by"]) if bulk else None
        code, text = _verdict(bulk_off_by, len(res.matched), len(t.entries))
        options.append({
            "source": res.source,
            "support_total": str(res.support_total),
            # how the money likely moved: one bulk transfer, or staff-by-staff
            "bulk_payment_candidates": bulk[:3],
            "paid_individually": str(res.matched_total),
            "staff_matched_individually": len(res.matched),
            "staff_total": len(t.entries),
            "verdict_code": code,
            "verdict": text,
        })

    evidence = {
        "period": period,
        "cashbook_salary_paid": str(cashbook_salary_paid)
        if cashbook_salary_paid is not None else None,
        "options": options,
        "question": ("Which figure is authoritative for this month's salary — "
                     "and should unmatched staff be treated as failed/returned "
                     "transfers?"),
    }
    return evidence


def _verdict(bulk_off_by: Optional[Decimal], matched_n: int,
             staff_total: int) -> tuple[str, str]:
    """An honest, human-readable verdict for one payroll-vs-bank check.

    Returns (verdict_code, verdict_text). Unlike the old "ties out" flag —
    which tested matched + unpaid == total, true by construction — this states
    what a reader actually needs: was the money found in the bank, and how
    closely.
    """
    pct = (100.0 * matched_n / staff_total) if staff_total else 0.0
    if bulk_off_by is not None and bulk_off_by == 0:
        return ("EXACT", "PAID — one bank transfer matches the payroll "
                         "total exactly")
    if bulk_off_by is not None:
        from .money import format_money
        return ("NEAR", f"POSSIBLE — closest matching bank transfer differs by "
                        f"{format_money(bulk_off_by)}; needs a human eye")
    if pct >= 90:
        return ("INDIVIDUAL", f"PAID INDIVIDUALLY — {pct:.0f}% of staff "
                              f"matched to their own bank transfers")
    return ("NOT_FOUND", "NOT FOUND — no matching bank payment in this "
                         "period; was this payroll paid from another account?")


def salary_section(bundle) -> list[dict]:
    """Full salary batch results for the FINAL report (not just the dry-run).

    For each adhoc month and each candidate source, returns the tie-out proof
    (does the total match a single bulk transfer, and by how much) plus the
    named worklist of staff whose transfer wasn't found ("these weren't paid").
    Code does every total; matched + failed == support total by construction.
    """
    from .parsers.adhoc import AdhocTable  # noqa: F401 (type clarity)

    import re
    _months_map = {m: f"{i:02d}" for i, m in enumerate(
        ["january", "february", "march", "april", "may", "june", "july",
         "august", "september", "october", "november", "december"], 1)}
    _months_map.update({"sept": "09", "jan": "01", "feb": "02", "aug": "08",
                        "oct": "10", "nov": "11", "dec": "12"})

    def _adhoc_period(filename):
        from pathlib import Path
        name = Path(filename).name.lower()
        y = re.search(r"(20\d{2})", name)
        mo = next((num for w, num in sorted(_months_map.items(), key=lambda kv: -len(kv[0]))
                   if w in name), None)
        return f"{y.group(1)}-{mo}" if (y and mo) else None

    periods: dict[str, list] = defaultdict(list)
    for t in bundle.adhoc_tables:
        per = _adhoc_period(t.file)
        if per:
            periods[per].append(t)

    out = []
    for per in sorted(periods):
        window = _bank_window(bundle.statement_lines, per,
                              settings.match.outstanding_window_days)
        options = []
        for t in periods[per]:
            res = reconcile_batch(f"{t.shape}/{t.sheet}", t.entries, window)
            bulk = find_bulk_payment(res.support_total, window)
            bulk_off_by = Decimal(bulk[0]["off_by"]) if bulk else None
            code, text = _verdict(bulk_off_by, len(res.matched), len(t.entries))
            options.append({
                "source": res.source,
                "support_total": res.support_total,
                "bulk_amount": (Decimal(bulk[0]["amount"]) if bulk else None),
                "bulk_off_by": bulk_off_by,
                "matched_n": len(res.matched),
                "failed_n": len(res.failures),
                "staff_total": len(t.entries),
                "pct_matched": (round(100.0 * len(res.matched) / len(t.entries), 1)
                                if t.entries else 0.0),
                "verdict_code": code,
                "verdict": text,
                "failures": [(e.name, abs(e.amount)) for e in res.failures],
            })
        out.append({
            "period": per,
            "options": options,
            "question": ("Which figure is authoritative for this month's salary, "
                         "and should unmatched staff be treated as "
                         "failed/returned transfers?"),
        })
    return out

"""Matching engine — pair bank lines to cashbook rows.

Built in layers (this file = Tier 1 exact; grouped + carry-forward follow):

  Tier 1 EXACT  — same canonical amount, dates within a short window. Handles
                  the clean one-to-one payments (e.g. a single "Publication in
                  Tribune" -557,280 on both sides).

Units:
  * Bank side = a BankLine (one statement row).
  * Cashbook side = a CASHBOOK ROW (all category cells of one event, whose
    signed sum is the row TOTAL). We match on the row total, not per-category,
    because a multi-category event is still one real payment.

Invariant (enforced + tested): every bank line and every cashbook row ends up in
exactly one match OR in the unmatched list — never both, never neither. Grouping
does not break this: a row can belong to exactly one (possibly grouped) match.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Optional

from .config import settings
from .models import BankLine, CashbookEntry

_ZERO = Decimal("0")


@dataclass
class CashbookRow:
    """One cashbook event = its category cells collapsed back to a single row."""
    row_index: int
    date: Optional[date]
    description: str
    total: Decimal


@dataclass
class Match:
    method: str                       # EXACT | FUZZY | SEMANTIC
    cardinality: str                  # 1:1 | 1:N | N:1 | N:M
    score: Decimal
    amount: Decimal
    bank_indexes: list = field(default_factory=list)
    cashbook_row_indexes: list = field(default_factory=list)
    origin_date: Optional[date] = None      # From the cashbook
    clearing_date: Optional[date] = None    # From the bank statement

    @property
    def origin_period(self) -> Optional[str]:
        from .dates import period_key
        return period_key(self.origin_date) if self.origin_date else None
        
    @property
    def clearing_period(self) -> Optional[str]:
        from .dates import period_key
        return period_key(self.clearing_date) if self.clearing_date else None


@dataclass
class MatchResult:
    matches: list = field(default_factory=list)
    unmatched_bank: list = field(default_factory=list)        # BankLine.row_index
    unmatched_cashbook: list = field(default_factory=list)    # CashbookRow.row_index

    def summary(self) -> dict:
        return {
            "matches": len(self.matches),
            "unmatched_bank": len(self.unmatched_bank),
            "unmatched_cashbook": len(self.unmatched_cashbook),
        }


def cashbook_rows(entries: list[CashbookEntry]) -> list[CashbookRow]:
    """Collapse unpivoted category entries back into one row per event.

    Uses the stored row_total when present (authoritative), else the signed sum
    of the category cells.
    """
    by_row: dict[int, list[CashbookEntry]] = defaultdict(list)
    for e in entries:
        by_row[e.row_index].append(e)
    rows = []
    for row_index, group in by_row.items():
        total = group[0].row_total
        if total is None:
            total = sum((g.amount for g in group), Decimal("0"))
        rows.append(CashbookRow(
            row_index=row_index, date=group[0].date,
            description=group[0].description, total=total,
        ))
    rows.sort(key=lambda r: r.row_index)
    return rows


def _within_window(bank_d: date, cb_d: date, window: int) -> Optional[int]:
    """Return a sortable 'distance' if the dates are within window, else None.
    Prefers the bank clearing on/after the cashbook date (the natural order)."""
    diff = (bank_d - cb_d).days
    if 0 <= diff <= window:
        return diff                       # bank on/after book: best
    if -window <= diff < 0:
        return abs(diff) + window          # book after bank: allowed, ranked worse
    return None


def match_exact(
    bank_lines: list[BankLine],
    cb_rows: list[CashbookRow],
    window: Optional[int] = None,
    prior: Optional[MatchResult] = None,
) -> MatchResult:
    """Tier 1: exact-amount, date-window 1:1 matching with amount blocking.

    If `prior` is given, only the items it left unmatched are considered, and the
    new matches are appended — so passes can be chained (tight window, then a
    wider carry-forward window)."""
    window = window if window is not None else settings.match.exact_date_window_days

    if prior is not None:
        open_bank_ids = set(prior.unmatched_bank)
        open_cb_ids = set(prior.unmatched_cashbook)
        bank_pool = [l for l in bank_lines if l.row_index in open_bank_ids]
        cb_pool = [r for r in cb_rows if r.row_index in open_cb_ids]
        matches: list[Match] = list(prior.matches)
    else:
        bank_pool, cb_pool = bank_lines, cb_rows
        matches = []

    # Block cashbook rows by exact amount for cheap lookup.
    blocks: dict[Decimal, list[CashbookRow]] = defaultdict(list)
    for r in cb_pool:
        if r.date is not None and r.total != 0:
            blocks[r.total].append(r)

    used_cb: set[int] = set()
    matched_bank: set[int] = set()

    for ln in bank_pool:
        if ln.amount == 0:
            continue
        candidates = [
            r for r in blocks.get(ln.amount, [])
            if r.row_index not in used_cb
            and _within_window(ln.date, r.date, window) is not None
        ]
        if not candidates:
            continue
        best = min(candidates, key=lambda r: _within_window(ln.date, r.date, window))
        used_cb.add(best.row_index)
        matched_bank.add(ln.row_index)
        matches.append(Match(
            method="EXACT", cardinality="1:1", score=Decimal("1.0000"),
            amount=ln.amount, bank_indexes=[ln.row_index],
            cashbook_row_indexes=[best.row_index],
            origin_date=best.date, clearing_date=ln.date,
        ))

    unmatched_bank = [ln.row_index for ln in bank_pool if ln.row_index not in matched_bank]
    unmatched_cb = [r.row_index for r in cb_pool if r.row_index not in used_cb]
    return MatchResult(matches=matches, unmatched_bank=unmatched_bank,
                       unmatched_cashbook=unmatched_cb)


def _subset_summing_to(items: list, target: Decimal, cap: int) -> Optional[list]:
    """Smallest subset (size 2..cap) of items whose amounts sum to target.

    `items` is a list of (key, amount, date). Returns the chosen items or None.
    Bounded by `cap` so the search is cheap; callers also cap candidate count.
    """
    from itertools import combinations
    for size in range(2, cap + 1):
        for combo in combinations(items, size):
            if sum((c[1] for c in combo), Decimal("0")) == target:
                return list(combo)
    return None


def match_grouped(
    bank_lines: list[BankLine],
    cb_rows: list[CashbookRow],
    prior: MatchResult,
    window: Optional[int] = None,
    cap: Optional[int] = None,
    max_candidates: int = 18,
) -> MatchResult:
    """Tier 2: group a SET on one side to a single line on the other (N:1 / 1:N).

    Only touches what Tier 1 left unmatched. Skips any anchor with more than
    `max_candidates` in-window partners, so it never tries to brute-force the
    hundreds-strong adhoc batches (those are handled by support-driven matching).
    """
    window = window if window is not None else settings.match.outstanding_window_days
    cap = cap if cap is not None else settings.match.max_group_size

    bank_by_idx = {l.row_index: l for l in bank_lines}
    cb_by_idx = {r.row_index: r for r in cb_rows}
    open_bank = [bank_by_idx[i] for i in prior.unmatched_bank if i in bank_by_idx]
    open_cb = [cb_by_idx[i] for i in prior.unmatched_cashbook if i in cb_by_idx]

    used_bank: set[int] = set()
    used_cb: set[int] = set()
    matches = list(prior.matches)

    # --- N cashbook rows -> 1 bank line ---
    for ln in open_bank:
        if ln.amount == 0 or ln.row_index in used_bank:
            continue
        cands = [(r.row_index, r.total, r.date) for r in open_cb
                 if r.row_index not in used_cb and r.date
                 and _within_window(ln.date, r.date, window) is not None]
        if not (2 <= len(cands) <= max_candidates):
            continue
        found = _subset_summing_to(cands, ln.amount, cap)
        if found:
            ids = [c[0] for c in found]
            used_bank.add(ln.row_index)
            used_cb.update(ids)
            origin_d = min(c[2] for c in found if c[2]) if any(c[2] for c in found) else None
            matches.append(Match(
                method="EXACT", cardinality="N:1", score=Decimal("1.0000"),
                amount=ln.amount, bank_indexes=[ln.row_index],
                cashbook_row_indexes=ids,
                origin_date=origin_d, clearing_date=ln.date))

    # --- 1 cashbook row -> N bank lines ---
    for r in open_cb:
        if r.row_index in used_cb or r.total == 0 or r.date is None:
            continue
        cands = [(l.row_index, l.amount, l.date) for l in open_bank
                 if l.row_index not in used_bank and l.amount != 0
                 and _within_window(l.date, r.date, window) is not None]
        if not (2 <= len(cands) <= max_candidates):
            continue
        found = _subset_summing_to(cands, r.total, cap)
        if found:
            ids = [c[0] for c in found]
            used_cb.add(r.row_index)
            used_bank.update(ids)
            clearing_d = max(c[2] for c in found if c[2]) if any(c[2] for c in found) else None
            matches.append(Match(
                method="EXACT", cardinality="1:N", score=Decimal("1.0000"),
                amount=r.total, bank_indexes=ids,
                cashbook_row_indexes=[r.row_index],
                origin_date=r.date, clearing_date=clearing_d))

    unmatched_bank = [i for i in prior.unmatched_bank if i not in used_bank]
    unmatched_cb = [i for i in prior.unmatched_cashbook if i not in used_cb]
    return MatchResult(matches=matches, unmatched_bank=unmatched_bank,
                       unmatched_cashbook=unmatched_cb)

# NOTE: match_anchored / match_batch (and their subset-search helpers) lived
# here until the variance-first engine replaced them. They were the two most
# complex functions in the codebase and, once the orchestrator was deleted,
# had no callers at all. Explaining the gap is variance.py's job now; this
# module only supports anomaly detection and the Excel matches sheet.

def match_fuzzy(
    bank_lines: list[BankLine],
    cb_rows: list[CashbookRow],
    prior: MatchResult,
    window: Optional[int] = None,
    threshold: Optional[int] = None,
) -> MatchResult:
    """Fuzzy match on narration using rapidfuzz."""
    from rapidfuzz import fuzz
    window = window if window is not None else settings.match.outstanding_window_days
    threshold = threshold if threshold is not None else settings.match.fuzzy_desc_threshold

    bank_by_idx = {l.row_index: l for l in bank_lines}
    cb_by_idx = {r.row_index: r for r in cb_rows}
    open_bank = [bank_by_idx[i] for i in prior.unmatched_bank if i in bank_by_idx]
    open_cb = [cb_by_idx[i] for i in prior.unmatched_cashbook if i in cb_by_idx]

    used_bank: set[int] = set()
    used_cb: set[int] = set()
    matches = list(prior.matches)

    for ln in open_bank:
        if ln.amount == 0 or ln.row_index in used_bank:
            continue
        cands = [r for r in open_cb
                 if r.row_index not in used_cb and r.date and r.total == ln.amount
                 and _within_window(ln.date, r.date, window) is not None]
        if not cands:
            continue

        best_score = -1
        best_cand = None
        for r in cands:
            score = fuzz.token_set_ratio(ln.narration.lower(), (r.description or "").lower())
            if score >= threshold and score > best_score:
                best_score = score
                best_cand = r

        if best_cand:
            used_bank.add(ln.row_index)
            used_cb.add(best_cand.row_index)
            matches.append(Match(
                method="FUZZY", cardinality="1:1", score=Decimal(str(round(best_score/100, 4))),
                amount=ln.amount, bank_indexes=[ln.row_index],
                cashbook_row_indexes=[best_cand.row_index],
                origin_date=best_cand.date, clearing_date=ln.date
            ))

    unmatched_bank = [i for i in prior.unmatched_bank if i not in used_bank]
    unmatched_cb = [i for i in prior.unmatched_cashbook if i not in used_cb]
    return MatchResult(matches=matches, unmatched_bank=unmatched_bank,
                       unmatched_cashbook=unmatched_cb)


def reconcile(bank_lines: list[BankLine], cb_rows: list[CashbookRow]) -> MatchResult:
    """Full tiered reconcile across the whole dataset:
      1. tight exact (same-period, ~3 days)
      2. wide exact  (carry-forward: a cheque/transfer clearing weeks later)
      3. grouped     (N:1 / 1:N within the outstanding window)
    Carry-forward is handled by the widening windows rather than period walls —
    an item simply stays unmatched until a later line clears it.
    """
    r1 = match_exact(bank_lines, cb_rows,
                     window=settings.match.exact_date_window_days)
    r2 = match_exact(bank_lines, cb_rows,
                     window=settings.match.outstanding_window_days, prior=r1)
    r3 = match_fuzzy(bank_lines, cb_rows, prior=r2,
                     window=settings.match.outstanding_window_days)
    r4 = match_grouped(bank_lines, cb_rows, prior=r3,
                       window=settings.match.outstanding_window_days)
    # This flat matcher now only supports anomaly detection and the Excel matches
    # sheet. Explaining the variance is the variance-first engine's job, so the
    # granularity-mismatch (aggregate) step lives there, not here.
    return r4


def stale_outstanding(result: MatchResult, bank_lines, cb_rows, as_of: date) -> dict:
    """Unmatched items older than the staleness window — likely never to clear.
    Returned for the anomaly layer to raise as STALE_OUTSTANDING exceptions."""
    limit = settings.match.stale_outstanding_days
    bank_by = {l.row_index: l for l in bank_lines}
    cb_by = {r.row_index: r for r in cb_rows}
    stale_bank = [i for i in result.unmatched_bank
                  if i in bank_by and (as_of - bank_by[i].date).days > limit]
    stale_cb = [i for i in result.unmatched_cashbook
                if i in cb_by and cb_by[i].date and (as_of - cb_by[i].date).days > limit]
    return {"bank": stale_bank, "cashbook": stale_cb}


def check_partition(result: MatchResult, bank_lines, cb_rows) -> bool:
    """Every bank line and every cashbook row appears in exactly one place
    (a match OR the unmatched list), never both, never neither."""
    bank_in_match = [i for m in result.matches for i in m.bank_indexes]
    cb_in_match = [i for m in result.matches for i in m.cashbook_row_indexes]

    # no double counting within matches
    if len(bank_in_match) != len(set(bank_in_match)):
        return False
    if len(cb_in_match) != len(set(cb_in_match)):
        return False

    all_bank = {ln.row_index for ln in bank_lines}
    all_cb = {r.row_index for r in cb_rows}
    covered_bank = set(bank_in_match) | set(result.unmatched_bank)
    covered_cb = set(cb_in_match) | set(result.unmatched_cashbook)

    # exact cover, and matched/unmatched are disjoint
    return (covered_bank == all_bank and covered_cb == all_cb
            and not (set(bank_in_match) & set(result.unmatched_bank))
            and not (set(cb_in_match) & set(result.unmatched_cashbook)))

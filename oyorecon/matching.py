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

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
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
    method: str                       # EXACT | FUZZY | SEMANTIC | GROUPED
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


def _group_span_ok(dates: list, window: int) -> bool:
    """True when the whole group's date span fits inside the window.

    Each leg is already checked individually against the anchor; without a cap
    on the GROUP's span, a March bank line could absorb January and April
    rows (Jan + Apr legitimately each sit within 60 days of Mar, but Mar–Apr is
    90 days apart) — amount-sum coincidences across months, dressed as a match.
    """
    ds = [d for d in dates if d is not None]
    if not ds:
        return True
    return (max(ds) - min(ds)).days <= window


_GENERIC_TOKENS = {"THE", "AND", "FOR", "TRF", "TRANSFER", "PAYMENT", "PMT",
                   "NIP", "REF", "FROM", "INTO", "BANK", "LTD", "PLC", "VIA",
                   "WEB", "FT", "IFO", "DEBIT", "CREDIT", "ACCOUNT"}


def _distinctive_tokens(text: str) -> set:
    import re
    return {w for w in re.findall(r"[A-Z]{3,}", (text or "").upper())
            if w not in _GENERIC_TOKENS}


def _payee_overlap(narration: str, descriptions: list) -> bool:
    """A group must NAME the payee it claims: at least one leg's description
    must share a distinctive token with the anchor's narration. When the
    narration has no distinctive tokens at all (a bare "NIP TRANSFER"), we
    cannot judge and do not reject — the span check is what guards that case.
    """
    anchor = _distinctive_tokens(narration)
    if not anchor:
        return True
    return any(_distinctive_tokens(d) & anchor for d in descriptions)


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

    A group match is NEVER an EXACT match: the amounts only sum by coincidence
    of arithmetic. It is reported as GROUPED with a score below 1.0, and is
    gated by (a) the group's own date span staying inside the window, and
    (b) a payee check — at least one leg must name the anchor's payee. Without
    these, a March payment absorbed January+April rows of unrelated vendors and
    was labelled `method="EXACT", score=1.0000`, indistinguishable from a true
    match (audit A3.1).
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
        if not found:
            continue
        # Gates: the group must fit time together, and name the payee.
        if not _group_span_ok([c[2] for c in found], window):
            continue
        descs = []
        for c in found:
            row = cb_by_idx.get(c[0])
            if row is not None:
                descs.append(row.description)
        if not _payee_overlap(ln.narration or "", descs):
            continue
        ids = [c[0] for c in found]
        used_bank.add(ln.row_index)
        used_cb.update(ids)
        origin_d = min(c[2] for c in found if c[2]) if any(c[2] for c in found) else None
        # GROUPED is a coincidence of arithmetic, never an exact statement of
        # fact. Same-period groups are tighter evidence than cross-month ones.
        periods = {c[2].strftime("%Y-%m") for c in found if c[2]}
        score = Decimal("0.9500") if len(periods) == 1 else Decimal("0.8500")
        matches.append(Match(
            method="GROUPED", cardinality="N:1", score=score,
            amount=ln.amount, bank_indexes=[ln.row_index],
            cashbook_row_indexes=ids,
            origin_date=origin_d, clearing_date=ln.date))

    # --- 1 cashbook row -> N bank lines ---
    # Reversals and fees are never "the other half of a books row": a reversal
    # pairs with its own original, and a fee is bank-side only. Letting them
    # into a group is how two reversal credits + an unrelated vendor payment
    # cancelled out and swallowed a cashbook row (audit A3.1).
    for r in open_cb:
        if r.row_index in used_cb or r.total == 0 or r.date is None:
            continue
        cands = [(l.row_index, l.amount, l.date) for l in open_bank
                 if l.row_index not in used_bank and l.amount != 0
                 and not l.is_fee and not l.is_reversal
                 and _within_window(l.date, r.date, window) is not None]
        if not (2 <= len(cands) <= max_candidates):
            continue
        found = _subset_summing_to(cands, r.total, cap)
        if not found:
            continue
        if not _group_span_ok([c[2] for c in found], window):
            continue
        narrs = []
        for c in found:
            ln2 = bank_by_idx.get(c[0])
            if ln2 is not None:
                narrs.append(ln2.narration)
        if not _payee_overlap(r.description, narrs):
            continue
        ids = [c[0] for c in found]
        used_cb.add(r.row_index)
        used_bank.update(ids)
        clearing_d = max(c[2] for c in found if c[2]) if any(c[2] for c in found) else None
        periods = {c[2].strftime("%Y-%m") for c in found if c[2]}
        score = Decimal("0.9500") if len(periods) == 1 else Decimal("0.8500")
        matches.append(Match(
            method="GROUPED", cardinality="1:N", score=score,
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


# ---------------------------------------------------------------------------
# Candidate scoring for Jev — NOT a match tier. Nothing here produces a Match
# or touches a MatchResult; it only ranks what reconcile() left unmatched so
# the caller knows whether to send a bank line to evaluate_bank_only (no
# candidates), evaluate_pair (one candidate), or pick_best_candidate (several)
# — replacing an earlier ad-hoc "closest amount within a loose window" script
# that fed Jev mostly-coincidental pairs. Every weight/cutoff below is an
# unvalidated starting point, same posture as Jev's own 40%/10% confidence
# floors — not moved on a handful of anecdotal examples. score_candidate logs
# every score it computes (see CANDIDATE_SCORE_LOG_PATH) so these can be
# recalibrated once there's a real distribution to check them against.
# ---------------------------------------------------------------------------

CANDIDATE_SCORE_LOG_PATH = settings.output_dir / "candidate_score_log.jsonl"

_REFERENCE_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")

# Fixed fee amounts grounded in real data checked this session (625 real
# COMM lines in the actual OYO statement, every one exactly N25 or N50).
# The percentage rate is a placeholder pending a real fee-schedule figure —
# flagged, not asserted as fact.
_KNOWN_FIXED_FEES = (Decimal("25.00"), Decimal("50.00"), Decimal("1.88"), Decimal("3.75"))
_PERCENTAGE_FEE_RATE = Decimal("0.001")   # UNVERIFIED placeholder


def _extract_reference_tokens(text: str) -> set[str]:
    """Alphanumeric reference-code candidates (transaction refs, invoice
    numbers) — distinct from _distinctive_tokens' pure-word extraction, which
    exists for payee-name overlap and only matches [A-Z]{3,} runs (it would
    never catch something like 'S76901694'). Length-bounded: shorter is too
    generic to mean anything, longer tends to be a full numeric transaction
    ID that rarely appears verbatim on the cashbook's side anyway.

    Requires at least one digit — real data caught a bug where the plain
    English word "TRANSFER" (8 letters, no digits) was extracted as a
    "reference token" and paired an EMTL fee against an unrelated cashbook
    row purely because both narrations happened to say "transfer" somewhere.
    A real reference code is a letter/digit mixture, never a dictionary word.
    """
    lo, hi = settings.match.reference_token_min_len, settings.match.reference_token_max_len
    return {t.upper() for t in _REFERENCE_TOKEN_RE.findall(text or "")
            if lo <= len(t) <= hi and any(c.isdigit() for c in t)}


def known_fee_label(delta: Decimal, base_amount: Decimal) -> Optional[str]:
    """Does a bank-vs-cashbook difference look like a standard fee rather
    than a genuine mismatch? A recognized fee EXPLAINS a gap; treated as
    exact for scoring purposes, not as an approximation to decay against.

    Requires a non-zero base — real data caught a ₦50 EMTL fee scoring a
    "perfect" match against a cashbook row totaling ₦0.00: a fee can't
    meaningfully "explain" a gap from nothing, that's not what this exists
    to catch, and treating it as one lets a fee-sized bank line glom onto
    any zero-total row in the pool.
    """
    if base_amount == 0:
        return None
    d = abs(delta)
    if d in _KNOWN_FIXED_FEES:
        return f"fixed_fee_{d}"
    if base_amount != 0 and d <= abs(base_amount) * _PERCENTAGE_FEE_RATE:
        return "percentage_fee"
    return None


def _text_score(bank_narration: str, cb_description: str) -> Decimal:
    """1.0 on a shared reference token (decisive evidence); otherwise a
    rapidfuzz ratio (0-1), same algorithm match_fuzzy already relies on."""
    from rapidfuzz import fuzz
    if _extract_reference_tokens(bank_narration) & _extract_reference_tokens(cb_description):
        return Decimal("1.0")
    ratio = fuzz.token_set_ratio((bank_narration or "").lower(), (cb_description or "").lower())
    return Decimal(str(round(ratio / 100, 4)))


def score_candidate(bank_line: BankLine, cb_row: CashbookRow) -> Decimal:
    """Composite 0-1 score for how worth-scoring a candidate is — a ranking
    signal for what to send Jev, never a match decision by itself."""
    w = settings.match
    delta = bank_line.amount - cb_row.total
    if known_fee_label(delta, cb_row.total) is not None:
        amount_score = Decimal("1.0")
    elif cb_row.total != 0:
        rel = abs(delta) / abs(cb_row.total)
        tol = w.candidate_amount_tolerance_pct
        amount_score = max(Decimal("0"), Decimal("1") - (rel / tol)) if tol > 0 else Decimal("0")
    else:
        amount_score = Decimal("0")

    text_score = _text_score(bank_line.narration, cb_row.description)

    date_score = Decimal("0")
    if bank_line.date and cb_row.date:
        days = abs((bank_line.date - cb_row.date).days)
        window = w.candidate_date_window_days
        if window > 0:
            date_score = max(Decimal("0"), Decimal("1") - (Decimal(days) / Decimal(window)))

    score = (amount_score * w.candidate_score_weight_amount +
            text_score * w.candidate_score_weight_text +
            date_score * w.candidate_score_weight_date)
    _log_candidate_score(bank_line, cb_row, score)
    return score.quantize(Decimal("0.0001"))


def _log_candidate_score(bank_line: BankLine, cb_row: CashbookRow, score: Decimal) -> None:
    try:
        CANDIDATE_SCORE_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(CANDIDATE_SCORE_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "ts": datetime.now(timezone.utc).isoformat(),
                "bank_row": bank_line.row_index, "cb_row": cb_row.row_index,
                "score": str(score),
            }) + "\n")
    except Exception:  # noqa: BLE001 — logging is best-effort, never load-bearing
        pass


@dataclass
class JevCandidateSet:
    """One unmatched bank line, with whatever cashbook candidates cleared
    the cutoff score, sorted best-first. Tells the caller which Jev function
    fits: 0 candidates -> evaluate_bank_only, 1 -> evaluate_pair,
    2+ -> pick_best_candidate. Stays Jev-agnostic on purpose — this module
    has no AI dependency, and that boundary shouldn't move for this."""
    bank_line: BankLine
    candidates: list  # list[tuple[CashbookRow, Decimal]], best-first


def find_jev_candidates(
    bank_lines: list[BankLine],
    cb_rows: list[CashbookRow],
    result: MatchResult,
) -> list[JevCandidateSet]:
    """Score candidates for everything reconcile() left unmatched. Doesn't
    touch `result` or produce a Match — purely a ranking pass over the
    residual pile, feeding the Jev functions rather than replacing them."""
    bank_by_idx = {l.row_index: l for l in bank_lines}
    cb_by_idx = {r.row_index: r for r in cb_rows}
    open_bank = [bank_by_idx[i] for i in result.unmatched_bank if i in bank_by_idx]
    open_cb = [cb_by_idx[i] for i in result.unmatched_cashbook if i in cb_by_idx]

    # Reference-token index avoids a full O(bank x cashbook) token comparison;
    # the amount/date tolerance check below is still a linear scan per bank
    # line, which is fine at the real data volumes this has been tested on.
    cb_by_token: dict[str, list[CashbookRow]] = defaultdict(list)
    for r in open_cb:
        for tok in _extract_reference_tokens(r.description):
            cb_by_token[tok].append(r)

    cutoff = settings.match.candidate_score_cutoff
    out: list[JevCandidateSet] = []
    for ln in open_bank:
        if ln.amount == 0:
            continue
        # Candidate net: amount+date proximity, OR a shared reference token
        # (regardless of date gap — a real reference number is strong enough
        # evidence on its own), OR a known-fee delta. Any one earns a scoring
        # attempt; the composite score is what actually decides inclusion.
        net: dict[int, CashbookRow] = {}
        for tok in _extract_reference_tokens(ln.narration):
            for r in cb_by_token.get(tok, []):
                net[r.row_index] = r
        for r in open_cb:
            if r.row_index in net or r.total == 0 or not (ln.date and r.date):
                continue
            delta = ln.amount - r.total
            within_amount = abs(delta) / abs(r.total) <= settings.match.candidate_amount_tolerance_pct
            within_fee = known_fee_label(delta, r.total) is not None
            within_date = abs((ln.date - r.date).days) <= settings.match.candidate_date_window_days
            if (within_amount or within_fee) and within_date:
                net[r.row_index] = r

        scored = [(r, score_candidate(ln, r)) for r in net.values()]
        qualified = sorted((p for p in scored if p[1] >= cutoff), key=lambda p: -p[1])
        out.append(JevCandidateSet(bank_line=ln, candidates=qualified))
    return out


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

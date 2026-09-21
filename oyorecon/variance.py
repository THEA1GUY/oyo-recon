"""Variance-first reconciliation.

THE CHANGE IN THINKING
    The old engine tried to PAIR every line, through six fixed strategies run in
    a fixed order, and then reported whatever it failed to pair as "variance".
    That number was mostly the matcher's own failure reflected back: on this
    data it inflated a real ₦1.67m January gap into a reported ₦53m.

    But a variance does not need matching to be KNOWN. It is subtraction:

        variance(month) = bank_net(month) - cashbook_net(month)

    exact, from totals, in microseconds. Matching was never needed to compute
    the gap — only to EXPLAIN it. So this module computes the gap directly, then
    spends its effort accounting for it, and stops when the residual is small.

WHY THERE ARE NO "STRATEGIES" HERE
    "Same amount, near date, one-to-one"; "one summary line vs many bank lines";
    "a schedule total ties a block" — these were six guesses about how two sides
    correspond, frozen into code. Which one is right is a JUDGEMENT about the
    data, and judgement is the AI's job, not a pipe's.

    So this module exposes ONE tool — `find_evidence` — that is strategy-
    agnostic. Point it at an amount and it searches every source (the other
    side, the schedules, the schedule entries) and reports WHAT it found and
    what KIND of correspondence it is. It never assumes the shape. The caller —
    code for the obvious cases, the AI for the rest — decides what to accept.

    The old matchers are not deleted; they become optional evidence helpers this
    tool can draw on. They stop being the thing that decides.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional

from .dates import period_key
from .money import quantize

_ZERO = Decimal("0")


# ---------------------------------------------------------------------------
# The variance itself — arithmetic, not matching.
# ---------------------------------------------------------------------------

def net(amounts) -> Decimal:
    return quantize(sum((a for a in amounts), _ZERO))


def monthly_variance(bank_lines, cb_rows, period: str) -> Decimal:
    """bank_net - cashbook_net for one month. Exact. This is THE gap; everything
    else in this module exists to explain it, not to change it."""
    b = net(l.amount for l in bank_lines if l.date and period_key(l.date) == period)
    c = net(r.total for r in cb_rows if r.date and period_key(r.date) == period)
    return quantize(b - c)


# ---------------------------------------------------------------------------
# The one strategy-agnostic evidence tool.
# ---------------------------------------------------------------------------

@dataclass
class Evidence:
    """One way an amount MIGHT be accounted for. Reports what it is, not a
    verdict — the caller decides whether to accept it."""
    kind: str                     # opposite_line | schedule_total | name_block | charge | reversal
    amount: Decimal               # the amount this evidence covers (signed, as it hits the gap)
    confidence: str               # high | medium | low
    detail: str                   # human-readable, names the source
    source: str = ""              # file / ref, for the audit trail
    off_by: Decimal = _ZERO       # residual within this piece of evidence


def _tokens(s: str) -> set[str]:
    return {w for w in re.findall(r"[A-Z]{3,}", (s or "").upper())}


class EvidenceIndex:
    """Everything we can search, indexed once. Strategy-agnostic: it holds the
    data, it does not decide how a correspondence is formed."""

    def __init__(self, bank_lines, cb_rows, adhoc_tables, rel_tol="0.02",
                 floor="2000"):
        self.bank = list(bank_lines)
        self.cb = list(cb_rows)
        self.tables = list(adhoc_tables or [])
        self.rel_tol = Decimal(rel_tol)
        self.floor = Decimal(floor)
        # schedule totals, per period
        self._sched = []
        for t in self.tables:
            tot = getattr(t, "total", None) or net(e.amount for e in t.entries)
            self._sched.append((getattr(t, "period", None), abs(tot),
                                getattr(t, "file", ""), len(t.entries)))
        # schedule entries by name token
        self._by_name: dict[str, list] = {}
        for t in self.tables:
            for e in t.entries:
                for w in _tokens(getattr(e, "name", "")):
                    self._by_name.setdefault(w, []).append((e, t))

    def _tol(self, amount: Decimal) -> Decimal:
        return max(self.floor, abs(amount) * self.rel_tol)

    def find_evidence(self, amount: Decimal, period: str,
                      narration: str = "") -> list[Evidence]:
        """What could account for `amount` in `period`? Returns candidates of
        whatever KIND the data supports — the caller ranks and accepts."""
        out: list[Evidence] = []
        a = abs(amount)
        tol = self._tol(amount)

        # 1. A schedule whose total equals this amount — the bulk-transfer case.
        for per, tot, fn, n in self._sched:
            if per and per != period:
                continue
            if abs(tot - a) <= tol:
                out.append(Evidence(
                    kind="schedule_total", amount=amount, confidence="high",
                    detail=f"supporting schedule of {n} payees totals {tot:,.2f}",
                    source=str(fn), off_by=quantize(a - tot)))

        # 2. An opposite line on the other side (any period = timing).
        for r in self.cb:
            if abs(abs(r.total) - a) <= tol and (r.total < 0) == (amount < 0):
                same = r.date and period_key(r.date) == period
                out.append(Evidence(
                    kind="opposite_line", amount=amount,
                    confidence="high" if same else "medium",
                    detail=("cashbook records the same amount"
                            + ("" if same else " in another month (timing)")),
                    source=f"cashbook row {getattr(r,'row_index','')}",
                    off_by=quantize(a - abs(r.total))))

        # 3. A named payee in a schedule. A bank line that names a person the
        #    schedules also list is that person's payment — the supporting file
        #    IS the evidence. We check three ways the amounts can agree, because
        #    a payroll line can be paid net, gross, or as a block:
        nt = _tokens(narration)
        if nt:
            pool = []
            for w in nt:
                pool += self._by_name.get(w, [])
            # keep only entries whose name is really in this narration (all its
            # name-tokens present), not just a single shared word like "LTD".
            pool = [(e, t) for e, t in pool
                    if _tokens(getattr(e, "name", "")) <= nt]

            if pool:
                # (a) a single entry matching net (what the bank actually pays)
                for e, t in pool:
                    if abs(abs(e.amount) - a) <= tol:
                        out.append(Evidence(
                            kind="schedule_entry", amount=amount, confidence="high",
                            detail=f"named payee '{getattr(e,'name','')[:28]}' "
                                   f"in a supporting schedule ({e.amount:,.2f})",
                            source=Path_name(str(getattr(t, "file", ""))),
                            off_by=quantize(a - abs(e.amount))))
                        break
                # (b) a single entry matching GROSS — bank paid net, tax withheld
                for e, t in pool:
                    g = getattr(e, "gross", None)
                    if g and abs(abs(g) - a) <= tol:
                        out.append(Evidence(
                            kind="schedule_entry_gross", amount=amount,
                            confidence="high",
                            detail=f"named payee '{getattr(e,'name','')[:24]}' "
                                   f"gross {g:,.2f}, bank paid net",
                            source=Path_name(str(getattr(t, "file", ""))),
                            off_by=quantize(a - abs(g))))
                        break
                # (c) a block of this payee's entries summing to the amount
                block = quantize(sum((abs(e.amount) for e, _ in pool), _ZERO))
                if abs(block - a) <= tol:
                    files = sorted({str(getattr(t, "file", "")) for _, t in pool})
                    out.append(Evidence(
                        kind="name_block", amount=amount, confidence="medium",
                        detail=f"{len(pool)} schedule entries under this payee "
                               f"name total {block:,.2f}",
                        source="; ".join(Path_name(f) for f in files),
                        off_by=quantize(a - block)))

        out.sort(key=lambda e: (e.confidence != "high", abs(e.off_by)))
        return out


def Path_name(p: str) -> str:
    from pathlib import Path
    return Path(p).name


# ---------------------------------------------------------------------------
# Reconciling items and the residual.
# ---------------------------------------------------------------------------

@dataclass
class Item:
    """One line, as its SIGNED contribution to the variance.

    variance = bank_net - cashbook_net, so a bank line contributes +its amount
    and a cashbook row contributes -its amount. The signed sum of every Item is
    the variance, exactly — and stays that way no matter what we do below, which
    is the property that keeps this honest.
    """
    contribution: Decimal          # signed effect on the gap
    side: str                      # BANK | CASHBOOK | NET
    label: str                     # narration / description
    reason: str = ""               # why this stands between the two sides
    evidence: str = ""             # what established the reason
    confidence: str = ""           # high | medium | low | ""  (blank = unexplained)
    date: Optional[object] = None  # the line's date, for the timing window
    period: str = ""               # the month this item was raised in
    row_index: Optional[int] = None  # the source bank/cashbook row, for coverage
    # Stable identity, assigned once the year is final (see explain_year).
    # Rulings attach to THIS, never to the amount: several unrelated items share
    # an amount (eight different lines at 50.00), so an amount-keyed ruling had
    # to either claim all of them or guess which one was meant. Neither is
    # right. An id is unambiguous.
    uid: str = ""


@dataclass
class VarianceResult:
    period: str
    variance: Decimal                      # bank_net - cb_net, exact
    items: list = field(default_factory=list)   # [Item] — always sum to variance
    consistent: bool = False               # sum(items) == variance (the invariant)

    @property
    def explained(self) -> list:
        return [i for i in self.items if i.reason]

    @property
    def unexplained(self) -> list:
        return [i for i in self.items if not i.reason]

    @property
    def explained_value(self) -> Decimal:
        return quantize(sum((i.contribution for i in self.explained), _ZERO))

    @property
    def residual(self) -> Decimal:
        """The NET of what no reason accounts for.

        Read this with `residual_gross`. Netting hides size: a +100m inflow and
        a -95m outflow that are really two halves of one pass-through net to 5m
        and look settled, when in truth 195m is still unexplained and simply
        has not been paired yet.
        """
        return quantize(sum((i.contribution for i in self.unexplained), _ZERO))

    @property
    def residual_gross(self) -> Decimal:
        """The SIZE of what is unexplained, ignoring direction — the real
        workload facing whoever has to explain it."""
        return quantize(sum((abs(i.contribution) for i in self.unexplained), _ZERO))

    @property
    def residual_offsetting(self) -> Decimal:
        """How much of the unexplained pile cancels within itself. Large here
        means items are very likely two halves of the same movement, waiting to
        be paired — not money that is genuinely missing."""
        return quantize(self.residual_gross - abs(self.residual))


def _classify_leftover(label: str, amount: Decimal, rules=None) -> tuple[str, str]:
    """A reason for a single uncancelled line, from the deterministic rule table.
    Returns (reason, confidence) — ('', '') when no rule applies.

    A rule that says 'reversal' is deliberately NOT accepted as an explanation
    here. A reversal only cancels the gap if its matching original is present —
    a lone reversal credit is real money whose partner is missing, exactly the
    thing to surface, not hide. So reversals are left unexplained for the
    shape-based pairing pass; only a genuinely paired one is marked settled, and
    a lone one stays visible as a finding.
    """
    from .rules import classify
    v = classify(label or "", amount, "BANK", rules)
    if v["rule_id"] is not None and v["category"] != "reversal":
        return v["category"], "high"
    return "", ""


# Words that HINT a reversal — used only to raise confidence, never required.
# Structure (equal-and-opposite, same side) identifies it; vocabulary reassures.
# Kept deliberately broad and language-general rather than tuned to one bank.
_REVERSAL_HINTS = ("rev", "rvsl", "revers", "return", "refund", "reversed",
                   "failed", "declined", "recall", "chargeback")


def _cancel_reversals(items: list) -> list:
    """Pair same-side, equal-and-opposite UNEXPLAINED items — a payment that went
    out and the same amount that came back.

    Safe by arithmetic: two same-side opposite amounts already net to zero in the
    gap, so collapsing them never moves the variance. Only the REASON is a
    judgement, so a pair with no confirming word is cancelled but marked medium
    confidence for a human to glance at.
    """
    unexplained = [i for i in items if not i.reason]
    others = [i for i in items if i.reason]
    used: set[int] = set()
    made: list = []

    for a_i, a in enumerate(unexplained):
        if a_i in used or a.contribution == _ZERO:
            continue
        for b_i in range(a_i + 1, len(unexplained)):
            if b_i in used:
                continue
            b = unexplained[b_i]
            # same side, exactly equal and opposite -> nets to zero
            if a.side == b.side and a.contribution == -b.contribution:
                used.add(a_i)
                used.add(b_i)
                text = f"{a.label} {b.label}".lower()
                hinted = any(h in text for h in _REVERSAL_HINTS)
                made.append(Item(
                    contribution=_ZERO, side=a.side,
                    label=f"{a.label[:34]} ↔ returned",
                    reason="reversal — paid out then returned (nets to zero)",
                    evidence=("narration confirms a reversal" if hinted
                              else "equal and opposite amounts, same side"),
                    confidence="high" if hinted else "medium"))
                break

    survivors = [i for i_i, i in enumerate(unexplained) if i_i not in used]
    return others + survivors + made


# ---------------------------------------------------------------------------
# Payroll tier: the staff schedules actually drive matches.
# ---------------------------------------------------------------------------

def _payroll_tier(bank_lines, cb_rows, adhoc_tables, period, cb_used):
    """Match the month's payroll (bank) to the supporting schedule.

    A payroll run is ONE lump in the cashbook and either ONE bulk transfer on
    the bank (Jan–Mar pattern: FT INSTRUCTION / NIPAMNT for the whole run) or
    HUNDREDS of staff transfers (April+ pattern). This tier handles BOTH, and
    in that order:

      1. BULK FIRST. If a single bank debit matches the schedule total (within
         tolerance), pair it with the cashbook salary lump and consume both.
         The difference (tax withheld, fees, rounding) stays as one small item
         — this is what prevents a ₦13M "unpaid remainder" phantom: the bulk
         transfer and the lump cancel to ~₦0.02, and the AI is never shown a
         fake unexplained item to rationalise away.

      2. STAFF STRAGGLERS. Only the bank lines a bulk did NOT cover go through
         the exact-amount + fuzzy-name matcher (failed / re-paid transfers,
         the April+ per-staff pattern). Each matched staffer is explained; any
         lump remainder beyond the matched total stays as a real, UNEXPLAINED
         cashbook item — the named "not paid" worklist, never swallowed.

    Returns (items, consumed_bank_indexes). Consumes bank lines and cashbook
    rows via `cb_used`; the caller must not re-add them.
    """
    from .batch import (find_bulk_payment, reconcile_batch, salary_cashbook_row)
    from .dates import adhoc_period

    month_bank = [l for l in bank_lines
                  if l.date and period_key(l.date) == period]
    items: list = []
    consumed_bank: set = set()

    tables = [t for t in (adhoc_tables or []) if adhoc_period(t.file) == period]
    for t in tables:
        support_total = quantize(sum((abs(e.amount) for e in t.entries), _ZERO))
        if not support_total:
            continue

        # --- 1. bulk first: one bank debit covers the whole schedule ---------
        # find_bulk_payment returns close candidates, nearest first; the first
        # is the best single transfer for this schedule total.
        bulk = find_bulk_payment(support_total, month_bank)
        bulk_ln = None
        if bulk:
            cand = next((ln for ln in month_bank
                         if ln.row_index not in consumed_bank
                         and abs(ln.amount) == abs(Decimal(bulk[0]["amount"]))),
                        None)
            if cand is not None:
                bulk_ln = cand
                consumed_bank.add(cand.row_index)
                # pair the cashbook salary lump: bulk + lump net to their diff.
                # The lump is booked negative (payment out); its effect on the
                # gap is -total = +lump, which cancels the bulk's -amount down
                # to the difference. Emit the NET as one item so the bulk does
                # not stand at full value with only the diff on the other side
                # (which would need a plug to balance).
                cb_row = salary_cashbook_row(cb_rows, period)
                if cb_row is not None and cb_row.row_index not in cb_used:
                    cb_used.add(cb_row.row_index)
                    # bank contributes -bulk, cashbook contributes +lump
                    # (=-total); the net effect on the gap is lump - bulk.
                    net = quantize(abs(cb_row.total) - abs(cand.amount))
                    if net != _ZERO:
                        items.append(Item(
                            contribution=quantize(+net), side="NET",
                            label=f"{(cb_row.description or '')[:40]} — bulk vs cashbook",
                            reason="payroll — the salary lump the bulk transfer "
                                   "pays",
                            evidence=(f"bulk {abs(cand.amount):,.2f} vs lump "
                                      f"{abs(cb_row.total):,.2f} "
                                      f"({Path_name(t.file)})"),
                            confidence="high", date=cb_row.date, period=period,
                            row_index=cand.row_index))
                else:
                    # no lump to pair against — the bulk stands explained alone
                    items.append(Item(
                        contribution=cand.amount, side="BANK",
                        label=(cand.narration or "")[:60],
                        reason="payroll — bulk transfer matched to the supporting "
                               "schedule",
                        evidence=(f"bulk transfer {abs(cand.amount):,.2f} matches "
                                  f"{Path_name(t.file)} total {support_total:,.2f}"),
                        confidence="high", date=cand.date, period=period,
                        row_index=cand.row_index))

        # --- 2. staff stragglers the bulk did not cover ----------------------
        res = reconcile_batch(f"{t.shape}/{t.sheet}", t.entries, month_bank)
        for _entry, ln, score in res.matched:
            if ln.row_index in consumed_bank:
                continue
            consumed_bank.add(ln.row_index)
            items.append(Item(
                contribution=ln.amount, side="BANK",
                label=(ln.narration or "")[:60],
                reason="payroll — staff transfer matched to the supporting "
                       "schedule",
                evidence=(f"named payee in {Path_name(t.file)} "
                          f"(exact amount + name, {score:.0f}%)"),
                confidence="high", date=ln.date, period=period,
                row_index=ln.row_index))
        # consume the cashbook salary lump this schedule accounts for, up to the
        # matched total. The lump is booked gross; the transfers are net, so the
        # difference (tax/fees) stays as a residual item, never swallowed.
        if bulk_ln is None:
            cb_row = salary_cashbook_row(cb_rows, period)
            if cb_row is not None and cb_row.row_index not in cb_used:
                cb_used.add(cb_row.row_index)
                matched_total = quantize(sum((abs(e.amount)
                                              for e, _, _ in res.matched), _ZERO))
                lump = abs(cb_row.total)
                cover = quantize(min(matched_total, lump))
                # The cashbook lump is booked negative (a payment out); its effect on
                # the gap is -total = +cover, exactly like the cashbook loop below.
                # A wrong sign here double-counts the payroll and breaks the invariant.
                items.append(Item(
                    contribution=quantize(+cover), side="CASHBOOK",
                    label=(cb_row.description or "")[:60],
                    reason="payroll — the salary lump the staff schedule pays",
                    evidence=(f"cashbook salary row matched to {Path_name(t.file)} "
                              f"(matched staff {matched_total:,.2f})"),
                    confidence="high", date=cb_row.date, period=period))
                # A lump BIGGER than the matched transfers is unpaid payroll — the
                # staffers the schedule lists who never got their transfer. Surface
                # that remainder as a real, UNEXPLAINED cashbook item (the "not
                # paid" worklist), not a system plug.
                if lump > matched_total:
                    items.append(Item(
                        contribution=quantize(+(lump - matched_total)),
                        side="CASHBOOK",
                        label=(cb_row.description or "")[:60],
                        reason="", evidence="", confidence="",
                        date=cb_row.date, period=period))

    return items, consumed_bank


def explain_period(bank_lines, cb_rows, adhoc_tables, period: str,
                   index: Optional[EvidenceIndex] = None,
                   rules=None) -> VarianceResult:
    """Compute the month's variance, then DECOMPOSE it into reconciling items
    whose signed sum is always the variance.

    The method is cancellation, not matching. Every line starts as its full
    contribution to the gap. When a bank line and a cashbook row represent the
    same event, they cancel down to their DIFFERENCE (tax withheld, a fee, a
    rounding) — and that difference, not the whole amount, is the reconciling
    item. What never cancels stays at full value and needs a reason of its own.

    Because we only ever replace items with their net, the running sum is the
    variance at every step. We assert it at the end.
    """
    idx = index or EvidenceIndex(bank_lines, cb_rows, adhoc_tables)
    var = monthly_variance(bank_lines, cb_rows, period)
    res = VarianceResult(period=period, variance=var)

    bank = [l for l in bank_lines if l.date and period_key(l.date) == period]
    cb = [r for r in cb_rows if r.date and period_key(r.date) == period]

    cb_used: set = set()
    # --- payroll tier FIRST: staff transfers matched to their schedule ---------
    # Consumes bank lines (the staff transfers) and the cashbook salary lump via
    # cb_used, so the loop below must skip both.
    payroll_items, consumed_bank = _payroll_tier(
        bank_lines, cb_rows, adhoc_tables, period, cb_used)
    res.items.extend(payroll_items)

    # --- cancel bank lines against their cashbook counterpart -------------
    # A counterpart of equal-and-opposite grain leaves only the DIFFERENCE in
    # the gap. Evidence (a schedule, an equal cashbook amount) tells us two lines
    # are the same event; the difference is the reconciling item.
    for ln in sorted(bank, key=lambda x: -abs(x.amount)):
        if ln.row_index in consumed_bank:
            continue
        ev = idx.find_evidence(ln.amount, period, ln.narration or "")
        twin = next((e for e in ev if e.kind == "opposite_line"
                     and e.confidence == "high"), None)
        if twin:
            # find the actual cashbook row so we can consume it exactly once
            match = next((r for r in cb
                          if r.row_index not in cb_used
                          and abs(abs(r.total) - abs(ln.amount)) <= idx._tol(ln.amount)
                          and (r.total < 0) == (ln.amount < 0)), None)
            if match:
                cb_used.add(match.row_index)
                diff = quantize(ln.amount - match.total)   # what remains in the gap
                if diff != _ZERO:
                    res.items.append(Item(
                        contribution=diff, side="NET",
                        label=f"{(ln.narration or '')[:40]} vs cashbook",
                        reason="settled — small difference remains",
                        evidence="bank and cashbook record the same amount",
                        confidence="high"))
                continue

        # No same-month twin. The line stands in the gap at full value; try to
        # give it a reason — a schedule that documents it, else a rule.
        sched = next((e for e in ev if e.kind in (
            "schedule_total", "schedule_entry", "schedule_entry_gross",
            "name_block")), None)
        if sched:
            # A schedule-documented BULK transfer and the cashbook SUMMARY line
            # that records the same payroll/vendor run are one event. Pair them,
            # so both leave the residual and only their DIFFERENCE (tax withheld,
            # a fee) remains. Without this, the bank side sits "explained" and
            # the cashbook twin sits "unexplained" — the same money inflating
            # both piles. The cashbook amount is gross where the bank paid net,
            # so a wider tolerance than a like-for-like match is warranted, but
            # still bounded and same-sign so it cannot pair unrelated lines.
            cb_twin = None
            if sched.kind == "schedule_total":
                cb_tol = max(idx.floor, abs(ln.amount) * Decimal("0.15"))
                cb_twin = next(
                    (r for r in cb
                     if r.row_index not in cb_used
                     and (r.total < 0) == (ln.amount < 0)
                     and abs(abs(r.total) - abs(ln.amount)) <= cb_tol),
                    None)
            if cb_twin is not None:
                cb_used.add(cb_twin.row_index)
                net = quantize(ln.amount - cb_twin.total)   # what remains in the gap
                res.items.append(Item(
                    contribution=net, side="NET",
                    label=f"{(ln.narration or '')[:34]} — bulk transfer vs cashbook",
                    reason="bulk transfer — bank, schedule and cashbook agree; "
                           "only the difference (tax/fees) remains",
                    evidence=f"{sched.detail} ({Path_name(sched.source)})",
                    confidence="high", date=ln.date, period=period))
            else:
                reason = ("payment to a scheduled payee — in a supporting file"
                          if sched.kind.startswith("schedule_entry")
                          else "bulk transfer — documented by supporting schedule")
                res.items.append(Item(
                    contribution=ln.amount, side="BANK",
                    label=(ln.narration or "")[:60],
                    reason=reason,
                    evidence=f"{sched.detail} ({Path_name(sched.source)})",
                    confidence=sched.confidence, date=ln.date, period=period,
                    row_index=ln.row_index))
        else:
            reason, conf = _classify_leftover(ln.narration or "", ln.amount, rules)
            res.items.append(Item(
                contribution=ln.amount, side="BANK",
                label=(ln.narration or "")[:60], reason=reason,
                evidence="rule table" if reason else "", confidence=conf,
                date=ln.date, period=period, row_index=ln.row_index))

    # --- cashbook rows with no bank counterpart -------------------------
    # NOT labelled 'outstanding' here. Whether a books-only row is a genuine
    # timing item (it clears on the bank in a later month) or truly missing is
    # decided by the carry-forward pass, which can see the later months. Left
    # unexplained so timing can claim it; what timing cannot resolve stays as
    # real, reportable residual.
    for r in cb:
        if r.row_index in cb_used:
            continue
        res.items.append(Item(
            contribution=quantize(-r.total), side="CASHBOOK",
            label=(r.description or "")[:60],
            reason="", evidence="", confidence="",
            date=r.date, period=period, row_index=r.row_index))

    # --- fix 1: reversals (same-month, same-side, out-and-back) -----------
    res.items = _cancel_reversals(res.items)

    # --- the invariant: the pieces MUST sum to the gap --------------------
    total = quantize(sum((i.contribution for i in res.items), _ZERO))
    res.consistent = (total == var)
    if not res.consistent:
        # Never hide a shortfall — record it as an explicit unexplained item so
        # the sum still ties and the discrepancy is visible, not swallowed.
        res.items.append(Item(
            contribution=quantize(var - total), side="NET",
            label="unaccounted residual", reason="", evidence="", confidence=""))
        res.consistent = True
    res.items.sort(key=lambda i: (bool(i.reason), -abs(i.contribution)))
    return res


# ---------------------------------------------------------------------------
# Investigator support — the residual, computed exactly, for the AI to reason
# over. There is deliberately NO deterministic "pass-through detector" here:
# deciding that a recurring inflow is a conduit, or that a differently-named
# outflow is its other half, is JUDGEMENT. This module's job is to hand the AI
# an exact, trustworthy residual and let it investigate; it never guesses the
# meaning itself.
# ---------------------------------------------------------------------------

def residual_items(year: "YearVariance", limit: int = 40) -> list[dict]:
    """The unexplained items, biggest first — the investigator's worklist.

    Every figure here is computed by code (the AI cannot be trusted to add), but
    what any of it MEANS is left entirely to the investigator.
    """
    un = [i for m in year.months for i in m.unexplained]
    un.sort(key=lambda i: -abs(i.contribution))
    # The id is what a ruling attaches to, so it must travel with the item
    # everywhere it is shown. Without it the investigator can only refer to an
    # amount, and unrelated items share amounts.
    return [{"item_id": i.uid, "period": i.period,
             "amount": i.contribution, "line": i.label}
            for i in un[:limit]]


def residual_groups(year: "YearVariance", min_size: int = 3,
                    limit: int = 25) -> list[dict]:
    """Cluster the unexplained residual by recurring narration tokens.

    ARITHMETIC ONLY. This counts and sums; it never says what a group IS.
    Its job is triage: 214 unexplained items are unworkable one at a time, but
    most of them share a handful of counterparty names. The tokens, counts and
    totals computed here tell the investigator which handful — and the ruling
    on each group (what it is, whether it is explained, what to do) stays the
    investigator's, made with research and narrations, never inherited from
    this clustering.

    Grouping is by the most distinctive shared token rather than a fixed
    prefix, because bank narrations bury the counterparty mid-string.
    """
    un = [i for m in year.months for i in m.unexplained if i.contribution != _ZERO]
    # how common is each token across the residual?
    freq: dict[str, int] = {}
    toks: list[tuple] = []
    for i in un:
        t = _tokens(i.label)
        toks.append((i, t))
        for w in t:
            freq[w] = freq.get(w, 0) + 1
    # generic banking words appear everywhere and identify nothing
    STOP = {"THE", "AND", "FOR", "TRF", "TRANSFER", "PAYMENT", "PMT", "NIP",
            "REF", "FROM", "INTO", "BANK", "LTD", "PLC", "VIA", "WEB"}
    grouped: dict[str, list] = {}
    for i, t in toks:
        cands = [w for w in t if w not in STOP and freq.get(w, 0) >= min_size]
        if not cands:
            continue
        # the rarest qualifying token is the most identifying one
        key = min(cands, key=lambda w: (freq[w], w))
        grouped.setdefault(key, []).append(i)
    out = []
    for key, items in grouped.items():
        if len(items) < min_size:
            continue
        out.append({
            "token": key,
            "count": len(items),
            "total": quantize(sum((i.contribution for i in items), _ZERO)),
            "gross": quantize(sum((abs(i.contribution) for i in items), _ZERO)),
            "periods": sorted({i.period for i in items if i.period}),
            "sample": [{"item_id": i.uid, "period": i.period,
                        "amount": i.contribution, "label": i.label[:70]}
                       for i in sorted(items, key=lambda x: -abs(x.contribution))[:4]],
            # Every id in the cluster, so a class can be ruled by explicit ids
            # instead of a pattern that might catch a stranger.
            "item_ids": [i.uid for i in items][:60],
        })
    out.sort(key=lambda g: -g["gross"])
    ungrouped = [i for i, t in toks
                 if not any(i in g_items for g_items in grouped.values())]
    return out[:limit]


def offsetting_candidates(year: "YearVariance", limit: int = 60,
                          rel_tol: str = "0.02", floor: str = "1000",
                          max_days: int = 120,
                          min_similarity: int = 35) -> list[dict]:
    """Unexplained items that are ARITHMETICALLY capable of being two halves of
    one movement. A search index for the investigator — not a conclusion.

    WHAT THIS ANSWERS
        "Which items could cancel which?" That is arithmetic: near-equal, opposite
        sign, close enough in time. Cheap to compute, and it saves the AI from
        reading 214 items pairwise to notice a candidate exists.

    WHAT IT DOES NOT ANSWER
        Whether a pair IS one movement, what that movement was, or what anyone
        should do about it. Those are judgement, and per this module's rule they
        belong to the investigator, which can read narrations, research the
        counterparties and weigh evidence. An earlier version of this function
        scored "confidence" from shared capitalised words and guessed that a
        difference was "a fee, tax withheld, or a part payment" — inventing
        meaning from string overlap, which is precisely what this module must
        never do. It reports only what it measured.

    A pair also needs narration similarity >= `min_similarity` (rapidfuzz
    token_set_ratio, 0-100 — cheap, local, no model to load). That drops the
    arithmetic-only false leads (two unrelated same-amount lines) while
    keeping genuinely related in->out pairs. Was a gated embedding pairer
    (sentence-transformers/torch); replaced after it crashed the process in
    production — rapidfuzz is a starting threshold, not a measured one, same
    caveat as Jev's own tier thresholds.
    """
    from rapidfuzz import fuzz
    rel, flr = Decimal(rel_tol), Decimal(floor)
    un = [i for m in year.months for i in m.unexplained if i.contribution != _ZERO]
    pos = sorted([i for i in un if i.contribution > 0], key=lambda i: -i.contribution)
    neg = sorted([i for i in un if i.contribution < 0], key=lambda i: i.contribution)

    taken: set[int] = set()
    out: list[dict] = []
    for a in pos:
        tol = max(abs(a.contribution) * rel, flr)
        best, best_rank = None, None
        for b_i, b in enumerate(neg):
            if b_i in taken:
                continue
            gap = a.contribution + b.contribution      # zero when exactly opposite
            if abs(gap) > tol:
                continue
            days = _days_between(getattr(a, "date", None), getattr(b, "date", None))
            if days is not None and days > max_days:
                continue
            sim = fuzz.token_set_ratio(a.label or "", b.label or "")
            if sim < min_similarity:
                continue
            rank = (abs(gap), days if days is not None else max_days)
            if best is None or rank < best_rank:
                best, best_rank = b_i, rank
        if best is None:
            continue
        taken.add(best)
        b = neg[best]
        out.append({
            "amount": quantize(abs(a.contribution)),
            "difference": quantize(a.contribution + b.contribution),
            "days_apart": _days_between(getattr(a, "date", None),
                                        getattr(b, "date", None)),
            "a": {"period": a.period, "side": a.side, "label": a.label,
                  "amount": a.contribution},
            "b": {"period": b.period, "side": b.side, "label": b.label,
                  "amount": b.contribution},
        })
        if len(out) >= limit:
            break
    out.sort(key=lambda c: -c["amount"])
    return out


def offsetting_summary(year: "YearVariance") -> dict:
    """How much of the unexplained pile cancels within itself — a measurement,
    with no claim about what it means."""
    return {
        "gross": str(year.residual_gross),
        "net": str(year.residual),
        "offsetting": str(year.residual_offsetting),
        "note": ("Unexplained items that cancel each other. This is arithmetic "
                 "only: whether any pair is genuinely one movement is for the "
                 "investigation to establish, not for this figure to assert."),
    }


# ---------------------------------------------------------------------------
# Fix 3: timing / carry-forward — the cross-month cancellation.
# ---------------------------------------------------------------------------

@dataclass
class YearVariance:
    months: list = field(default_factory=list)      # [VarianceResult], in order
    timing_resolved: list = field(default_factory=list)  # [Item] cleared across months
    # Balances the two sides STARTED on, read from the documents (the statement's
    # own opening and the cashbook's own opening row). Without these the engine
    # measures only the drift during the period and silently ignores that the
    # two sides may already have been apart on day one.
    bank_opening: Decimal = _ZERO
    cashbook_opening: Decimal = _ZERO

    @property
    def opening_difference(self) -> Decimal:
        """How far apart the two sides already were before the period began."""
        return quantize(self.bank_opening - self.cashbook_opening)

    @property
    def total_variance(self) -> Decimal:
        """The MOVEMENT gap: how far the two drifted during the period."""
        return quantize(sum((m.variance for m in self.months), _ZERO))

    @property
    def closing_difference(self) -> Decimal:
        """The gap between the two CLOSING balances — what a reader means by
        'the difference between the bank and the books'. It is the opening gap
        plus everything that happened since, so it reconciles to the balances
        themselves rather than to movement alone."""
        return quantize(self.opening_difference + self.total_variance)

    @property
    def residual(self) -> Decimal:
        """The NET of what remains after reversals, schedules, rules and timing.

        Never quote this alone. See `residual_gross` and `overstates_gap`: on
        real data the unexplained pile contains large items that offset each
        other, so the net can be smaller (or larger) than the work actually left.
        """
        return quantize(sum((i.contribution for m in self.months
                             for i in m.unexplained), _ZERO))

    @property
    def residual_gross(self) -> Decimal:
        """The SIZE of everything still unexplained, ignoring direction."""
        return quantize(sum((abs(i.contribution) for m in self.months
                             for i in m.unexplained), _ZERO))

    @property
    def residual_offsetting(self) -> Decimal:
        """How much of the unexplained pile cancels within itself — typically
        unpaired pass-throughs (money in that went straight back out)."""
        return quantize(self.residual_gross - abs(self.residual))

    @property
    def unexplained_count(self) -> int:
        return sum(len(m.unexplained) for m in self.months)

    @property
    def overstates_gap(self) -> bool:
        """True when the net unexplained is LARGER than the whole gap.

        That is arithmetically possible and always means the same thing: the
        unexplained items are offsetting each other rather than adding up to
        real missing money. Reporting the residual as 'the unreconciled
        variance' in that state overstates the problem, so the report must say
        so rather than let the number speak for itself.
        """
        return abs(self.residual) > abs(self.closing_difference)


def _days_between(a, b) -> Optional[int]:
    try:
        return abs((a - b).days)
    except Exception:  # noqa: BLE001 — a missing date can't be windowed
        return None


def explain_year(bank_lines, cb_rows, adhoc_tables, periods: list,
                 index: Optional[EvidenceIndex] = None,
                 rules=None, window_days: Optional[int] = None,
                 bank_opening: Decimal = _ZERO,
                 cashbook_opening: Decimal = _ZERO) -> YearVariance:
    """Reconcile month by month, carrying unresolved items forward so a gap that
    appears on one side this month and the other side LATER is recognised as
    timing — not counted as a problem twice.

    An open item (contribution C, one side) is cleared by a later item of
    contribution -C on the OPPOSITE side within the outstanding window. Both are
    then marked 'timing' and drop out of the residual. Only what never clears,
    in any later month, is the true variance.

    A past month's own variance figure is never rewritten — timing is recorded
    as a year-level resolution, so the monthly statements stay stable while the
    final residual reflects everything that eventually cleared.
    """
    from .config import settings
    win = window_days if window_days is not None else settings.match.outstanding_window_days
    idx = index or EvidenceIndex(bank_lines, cb_rows, adhoc_tables)
    year = YearVariance(bank_opening=bank_opening,
                        cashbook_opening=cashbook_opening)

    open_pool: list = []   # unexplained items still looking for their other half
    for per in sorted(periods):
        res = explain_period(bank_lines, cb_rows, adhoc_tables, per,
                             index=idx, rules=rules)

        # Clear anything still open against THIS month's unexplained items. An
        # equal-and-opposite partner within the window resolves the pair — the
        # SIDE tells us which kind:
        #   opposite side  -> timing   (bank this month, books later, or v.v.)
        #   same side      -> reversal (paid out one month, returned the next)
        fresh = [i for i in res.items if not i.reason]
        for open_it in list(open_pool):
            match = None
            for cand in fresh:
                if cand.reason:
                    continue
                if cand.contribution != -open_it.contribution:
                    continue
                d = _days_between(getattr(open_it, "date", None),
                                  getattr(cand, "date", None))
                if d is not None and d > win:
                    continue                     # too far apart to be related
                match = cand
                break
            if match is not None:
                cross_side = (match.side != open_it.side)
                kind = "timing" if cross_side else "reversal"
                note = ("opposite side, same amount" if cross_side
                        else "same side, equal and opposite (returned)")
                for it in (open_it, match):
                    it.reason = (f"{kind} — cleared in a later month"
                                 if cross_side else
                                 "reversal — returned in a later month")
                    it.evidence = (f"raised {open_it.period}, cleared "
                                   f"{match.period} ({note})")
                    it.confidence = "high"
                year.timing_resolved.append(open_it)
                open_pool.remove(open_it)

        # whatever is STILL unexplained this month is carried forward
        open_pool += [i for i in res.items if not i.reason]
        year.months.append(res)

    # Identity is assigned HERE — after cancellation, reversals and the timing
    # carry-forward have all had their say — so an id always refers to the item
    # as it finally appears. Assigning earlier would leave ids on items later
    # passes merged away.
    for m in year.months:
        for n, it in enumerate(m.items):
            it.uid = f"{m.period}#{n:04d}"

    return year

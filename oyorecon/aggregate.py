"""Aggregate matching — pairing GROUPS when individual lines will never pair.

THE PROBLEM THIS SOLVES
    Line-by-line matching assumes both sides record the same event the same way.
    Real books do not work like that. An office writes one cashbook line for a
    day's payroll; the bank shows two hundred individual transfers. Neither side
    is wrong, and no amount of line-level cleverness will pair them — the events
    genuinely exist at different granularities.

    Those unpairable lines then pile up on BOTH sides and inflate the
    unreconciled variance with offsetting mountains that are not really
    unreconciled at all. That is the single largest source of overstatement in
    this system's output.

WHAT THIS DOES
    Within one period, it groups what is left over on each side into families,
    and pairs a bank family with a cashbook family when their totals agree.

WHY IT IS DANGEROUS, AND WHAT RESTRAINS IT
    Aggregate matching is the one place where the system could make the books
    look reconciled without evidence: given enough freedom, some combination of
    groups will always sum close enough to something. Three restraints:

      1. UNAMBIGUOUS ONLY. If a bank family's total is within tolerance of TWO
         different cashbook families, nothing is matched. A coin-flip that lands
         right half the time is worse than an honest unmatched item.
      2. NEVER SILENT. Aggregate matches carry method="AGGREGATE" and are
         reported as their own class of evidence. A reviewer can always see what
         was matched as a group rather than line for line, and reverse it.
      3. TOLERANCE IS FOR ROUNDING, NOT FOR HOPE. The tolerance closes cent-level
         gaps. It is never wide enough to swallow a real difference — and any
         residual within a matched pair is recorded, not discarded.

    The rule this module lives by: it may only REMOVE variance that was an
    artefact of granularity. It must never remove variance that is real.
"""
from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal
from typing import Optional

from .config import settings
from .dates import period_key
from .matching import Match, MatchResult, _amount_tol

_ZERO = Decimal("0")

# A family needs to be more than one line to be worth grouping — a single line
# is line-level matching's job, and it already had its turn.
_MIN_FAMILY = 2


def family_signature(text: str) -> str:
    """The stable part of a narration — what makes two lines "the same kind".

    Reference numbers, dates and amounts are what make otherwise identical
    narrations look unique, so they are stripped. What remains is the wording
    the payer actually chose, which is what identifies the family.

    Derived from the text itself, so it works for any client's phrasing rather
    than a list of patterns someone remembered to maintain.
    """
    t = (text or "").upper()
    t = re.sub(r"\d[\d,./-]*", " ", t)        # numbers, refs, dates
    t = re.sub(r"[^A-Z\s]", " ", t)           # punctuation
    tokens = [w for w in t.split() if len(w) > 2]
    # The leading tokens carry the kind ("SALARY TRANSFER TO ..."); the tail is
    # usually the individual payee, which is exactly what we want to collapse.
    return " ".join(tokens[:3])


def _families(items, key_text, key_amount, key_index) -> dict:
    """Group items by signature, keeping totals and membership."""
    out: dict[str, dict] = defaultdict(
        lambda: {"total": _ZERO, "indexes": [], "n": 0})
    for it in items:
        sig = family_signature(key_text(it))
        if not sig:
            continue
        f = out[sig]
        f["total"] += key_amount(it)
        f["indexes"].append(key_index(it))
        f["n"] += 1
    return out


def match_aggregate(bank_lines, cb_rows, prior: MatchResult,
                    tolerance: Optional[Decimal] = None) -> MatchResult:
    """Pair leftover bank families with leftover cashbook families, per period.

    Operates only on what `prior` left unmatched: aggregate matching is a last
    resort, never a shortcut past line-level evidence.
    """
    bank_by = {ln.row_index: ln for ln in bank_lines}
    cb_by = {r.row_index: r for r in cb_rows}

    unmatched_bank = [bank_by[i] for i in prior.unmatched_bank if i in bank_by]
    unmatched_cb = [cb_by[i] for i in prior.unmatched_cashbook if i in cb_by]

    # Period walls matter here. Grouping across months would let a January
    # payroll "explain" a March one — the totals might agree, but the claim
    # would be false.
    bank_periods = defaultdict(list)
    cb_periods = defaultdict(list)
    for ln in unmatched_bank:
        if ln.date:
            bank_periods[period_key(ln.date)].append(ln)
    for r in unmatched_cb:
        if r.date:
            cb_periods[period_key(r.date)].append(r)

    matches: list[Match] = []
    used_bank: set = set()
    used_cb: set = set()

    for period in sorted(set(bank_periods) & set(cb_periods)):
        bf = _families(bank_periods[period], lambda x: x.narration,
                       lambda x: x.amount, lambda x: x.row_index)
        cf = _families(cb_periods[period], lambda x: x.description,
                       lambda x: x.total, lambda x: x.row_index)

        for b_sig, b in sorted(bf.items(), key=lambda kv: -abs(kv[1]["total"])):
            if b["n"] < _MIN_FAMILY or any(i in used_bank for i in b["indexes"]):
                continue

            tol = tolerance if tolerance is not None else _amount_tol(
                b["total"], Decimal(settings.match.aggregate_rel_tolerance),
                Decimal(settings.match.aggregate_tolerance_floor))

            # A bank inflow is matched by a cashbook receipt of the same sign:
            # both sides record the same event, so the totals should agree
            # directly, not offset.
            candidates = [
                (sig, c) for sig, c in cf.items()
                if not any(i in used_cb for i in c["indexes"])
                and abs(c["total"] - b["total"]) <= tol
            ]
            # Restraint 1: ambiguity means no match, not a guess.
            if len(candidates) != 1:
                continue

            c_sig, c = candidates[0]
            residual = c["total"] - b["total"]
            matches.append(Match(
                method="AGGREGATE",
                cardinality=f"{b['n']}:{c['n']}",
                score=Decimal("0.60"),      # group evidence, deliberately below
                                            # any line-level match
                amount=b["total"],
                bank_indexes=list(b["indexes"]),
                cashbook_row_indexes=list(c["indexes"]),
                origin_date=min((r.date for r in cb_periods[period]
                                 if r.row_index in c["indexes"] and r.date),
                                default=None),
                clearing_date=max((l.date for l in bank_periods[period]
                                   if l.row_index in b["indexes"] and l.date),
                                  default=None),
            ))
            # Restraint 3: a residual inside a matched pair is recorded on the
            # match, never quietly dropped.
            if residual != _ZERO:
                matches[-1].residual = residual  # type: ignore[attr-defined]
            matches[-1].bank_signature = b_sig   # type: ignore[attr-defined]
            matches[-1].cashbook_signature = c_sig  # type: ignore[attr-defined]

            used_bank.update(b["indexes"])
            used_cb.update(c["indexes"])

    return MatchResult(
        matches=list(prior.matches) + matches,
        unmatched_bank=[i for i in prior.unmatched_bank if i not in used_bank],
        unmatched_cashbook=[i for i in prior.unmatched_cashbook
                            if i not in used_cb],
    )


def aggregate_report(result: MatchResult) -> dict:
    """What was matched as a GROUP rather than line by line.

    Surfaced separately on purpose. An aggregate match is a weaker claim than a
    line-level one, and a reviewer signing the statement is entitled to see
    exactly which part of the reconciliation rests on it.
    """
    agg = [m for m in result.matches if m.method == "AGGREGATE"]
    return {
        "count": len(agg),
        "bank_lines_absorbed": sum(len(m.bank_indexes) for m in agg),
        "cashbook_rows_absorbed": sum(len(m.cashbook_row_indexes) for m in agg),
        "value": sum((m.amount for m in agg), _ZERO),
        "residual": sum((getattr(m, "residual", _ZERO) for m in agg), _ZERO),
        "pairs": [
            {"period": m.clearing_period,
             "bank": getattr(m, "bank_signature", ""),
             "cashbook": getattr(m, "cashbook_signature", ""),
             "cardinality": m.cardinality,
             "amount": m.amount,
             "residual": getattr(m, "residual", _ZERO)}
            for m in agg
        ],
    }

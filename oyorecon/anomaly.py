"""Anomaly / fraud-signal layer — turns suspicious patterns into exceptions.

Rules-first, explainable. Every finding carries a 0-100 risk score, a plain
reason, and an attribution (SYSTEM = our bug, RECORD = the data is wrong,
UNKNOWN = needs a human). These are *signals to review*, never accusations and
never auto-corrections.

Detectors (all proven against the real OYO data in spikes):
  * duplicate / double payments   (e.g. CIPAN RETREAT paid twice)
  * reversals & multi-reversals   (e.g. LEO-IMPERIAL ₦6.698M reversed 3x)
  * cashbook balance breaks       (checksum + running-balance mismatches)
  * stale outstanding items       (unmatched far too long to still be "timing")
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date
from decimal import Decimal

from .money import format_naira
from .dates import period_key
from .models import BankLine, ExceptionRecord


def _risk_from_amount(amount: Decimal) -> int:
    """Bigger money = higher base risk. Rough, explainable bands."""
    a = abs(amount)
    if a >= Decimal("5000000"):
        return 80
    if a >= Decimal("1000000"):
        return 60
    if a >= Decimal("100000"):
        return 40
    if a >= Decimal("10000"):
        return 25
    return 10


def _norm_payee(narration: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^A-Z ]", "", narration.upper())).strip()


def detect_duplicate_payments(
    bank_lines: list[BankLine], min_amount: Decimal = Decimal("100000")
) -> list[ExceptionRecord]:
    """Same day + same amount + same payee, more than once = likely double pay."""
    groups: dict[tuple, list[BankLine]] = defaultdict(list)
    for ln in bank_lines:
        if ln.amount < 0 and abs(ln.amount) >= min_amount and not ln.is_fee:
            groups[(ln.date, ln.amount, _norm_payee(ln.narration)[:30])].append(ln)
    out = []
    for (d, amt, payee), members in groups.items():
        if len(members) < 2:
            continue
        risk = min(100, _risk_from_amount(amt) + 10 * (len(members) - 1))
        out.append(ExceptionRecord(
            kind="DUPLICATE", risk_score=risk,
            reason_code=f"{len(members)} identical payments same day",
            detail=f"{format_naira(amt)} x{len(members)} on {d} to '{payee}'",
            attribution="RECORD", period=period_key(d)))
    return out


def detect_reversals(bank_lines: list[BankLine]) -> list[ExceptionRecord]:
    """Reversals are normal (a bounce comes back). But a reversal with no matching
    original, or the SAME thing reversed multiple times, is suspicious."""
    revs = [ln for ln in bank_lines if ln.is_reversal and not ln.is_fee]
    debits = [ln for ln in bank_lines if ln.amount < 0 and not ln.is_fee]
    debit_amounts = defaultdict(list)
    for ln in debits:
        debit_amounts[abs(ln.amount)].append(ln)

    # group reversals by (amount, payee) to catch repeats like LEO-IMPERIAL x3
    by_key: dict[tuple, list[BankLine]] = defaultdict(list)
    for ln in revs:
        by_key[(abs(ln.amount), _norm_payee(ln.narration)[:24])].append(ln)

    # Thresholds keep fee-level noise out: tiny amounts reversed many times is
    # ordinary bank churn, not a fraud signal.
    multi_min = Decimal("1000")
    no_orig_min = Decimal("100000")
    out = []
    for (amt, payee), members in by_key.items():
        n_orig = len(debit_amounts.get(amt, []))
        if len(members) > 1 and amt >= multi_min:
            # multiplicity bonus, but never let a small amount reach the top band
            risk = min(_risk_from_amount(amt) + 15 * (len(members) - 1),
                       _risk_from_amount(amt) + 20)
            out.append(ExceptionRecord(
                kind="ANOMALY", risk_score=min(100, risk),
                reason_code=f"same value reversed {len(members)}x",
                detail=f"{format_naira(amt)} reversed {len(members)} times "
                       f"(payee '{payee}'); {n_orig} original debit(s) of this value",
                attribution="UNKNOWN", period=period_key(members[0].date)))
        elif len(members) == 1 and n_orig == 0 and amt >= no_orig_min:
            out.append(ExceptionRecord(
                kind="ANOMALY", risk_score=_risk_from_amount(amt),
                reason_code="reversal with no matching original debit",
                detail=f"{format_naira(amt)} reversed on {members[0].date} "
                       f"but no debit of this value found",
                attribution="UNKNOWN", period=period_key(members[0].date)))
    return out


def detect_cashbook_breaks(cashbook_result) -> list[ExceptionRecord]:
    """The cashbook's own internal maths failing = a RECORD problem to fix."""
    from .parsers.cashbook import verify_running_balance
    out = []
    for (d, desc, rowsum, total) in cashbook_result.checksum_fails:
        out.append(ExceptionRecord(
            kind="ANOMALY", risk_score=50,
            reason_code="cashbook row cells don't sum to its TOTAL",
            detail=f"{desc} ({d}): cells={rowsum} but TOTAL={total}",
            attribution="RECORD", period=period_key(d) if d else None))
    tie = verify_running_balance(cashbook_result)
    for (checkpoint, computed, stated, drift) in tie.mismatches:
        out.append(ExceptionRecord(
            kind="ANOMALY", risk_score=65,
            reason_code="cashbook running balance break",
            detail=f"checkpoint #{checkpoint}: computed {computed} vs stated {stated} "
                   f"(drift {drift})",
            attribution="RECORD"))
    return out


def detect_stale_outstanding(stale: dict, bank_lines, cb_rows, as_of: date,
                             bank_min: Decimal = Decimal("1000000")) -> list[ExceptionRecord]:
    """Items unmatched far longer than a timing difference would explain.

    The cashbook is aggregated, so most bank lines never match at line level —
    that's expected, NOT an exception. So bank-side staleness is only raised for
    LARGE, non-fee, non-reversal debits (a big payment the cashbook never shows).
    Cashbook-side unmatched items are all reported — they're the real worklist.
    """
    bank_by = {l.row_index: l for l in bank_lines}
    cb_by = {r.row_index: r for r in cb_rows}
    out = []
    for i in stale.get("bank", []):
        ln = bank_by.get(i)
        if (ln and ln.amount < 0 and abs(ln.amount) >= bank_min
                and not ln.is_fee and not ln.is_reversal):
            out.append(ExceptionRecord(
                kind="STALE_OUTSTANDING", risk_score=_risk_from_amount(ln.amount),
                reason_code="large bank payment not found in cashbook (>90 days)",
                detail=f"{format_naira(ln.amount)} on {ln.date}: {ln.narration[:40]}",
                attribution="UNKNOWN", period=period_key(ln.date)))
    for i in stale.get("cashbook", []):
        r = cb_by.get(i)
        if r and r.date:
            out.append(ExceptionRecord(
                kind="STALE_OUTSTANDING", risk_score=_risk_from_amount(r.total),
                reason_code="cashbook entry unmatched > 90 days",
                detail=f"{format_naira(r.total)} on {r.date}: {r.description[:40]}",
                attribution="UNKNOWN", period=period_key(r.date)))
    return out


def run_all(bundle, match_result, cb_rows, as_of: date) -> list[ExceptionRecord]:
    """Run every detector and return all exceptions, highest risk first."""
    from .matching import stale_outstanding
    exceptions: list[ExceptionRecord] = []
    exceptions += detect_duplicate_payments(bundle.statement_lines)
    exceptions += detect_reversals(bundle.statement_lines)
    if bundle.cashbook:
        exceptions += detect_cashbook_breaks(bundle.cashbook)
    stale = stale_outstanding(match_result, bundle.statement_lines, cb_rows, as_of)
    exceptions += detect_stale_outstanding(stale, bundle.statement_lines, cb_rows, as_of)
    exceptions.sort(key=lambda e: e.risk_score, reverse=True)
    return exceptions

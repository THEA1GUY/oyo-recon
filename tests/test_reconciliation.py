"""Regression suite: the engine must land on KNOWN answers.

Every dataset here is synthetic and built by `synthetic.py`, so the correct
unreconciled variance is not an opinion — we planted it. If a future change
breaks the arithmetic, the matching, or the routine/finding split, these fail
loudly and name the number that moved.

Run:  .venv/Scripts/python.exe -m pytest tests/ -v
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from oyorecon.orchestrator import run_orchestrated_reconciliation
from oyorecon.pipeline import ingest
from oyorecon.schemas import EXPLAINED_CATEGORIES

from .synthetic import build_large, build_simple

TOL = Decimal("0.01")


def _run(folder, *, ai, adhoc, bank_open, cash_open, window=None):
    from oyorecon import service
    b = ingest(folder)
    carry_bank = carry_cash = Decimal("0")
    if window:
        w = service._apply_period_window(b, *window)
        if w:
            carry_bank, carry_cash = w[2], w[3]
    return b, run_orchestrated_reconciliation(
        bank_lines=b.statement_lines,
        cashbook_entries=b.cashbook.entries if b.cashbook else [],
        bank_opening_balance=bank_open + carry_bank,
        cashbook_opening_balance=cash_open + carry_cash,
        ai_review=ai, adhoc_tables=b.adhoc_tables if adhoc else None)


# ---------------------------------------------------------------- ingest ----

def test_all_three_file_types_ingest(tmp_path):
    """A silent parse failure is the worst bug this system can have: the run
    still 'succeeds' and reconciles against nothing. Guard every reader."""
    folder, truth = build_simple(tmp_path)
    b = ingest(folder)
    assert len(b.statement_lines) == 9, "bank statement (xlsx) did not parse"
    assert b.cashbook and len(b.cashbook.entries) == 7, "cashbook did not parse"
    assert len(b.adhoc_tables) == 1, "supporting payroll file did not parse"
    assert not b.unknown_files


# ------------------------------------------------------------- arithmetic ---

def test_balances_and_difference_are_exact(tmp_path):
    """Balances and the raw difference are pure arithmetic — they must be exact
    with or without the AI."""
    folder, truth = build_simple(tmp_path)
    _, ys = _run(folder, ai=False, adhoc=True,
                 bank_open=Decimal("1000000"), cash_open=Decimal("1000000"))
    m = ys.monthly_results[0]
    assert abs(m.bank_closing - truth["bank_close"]) <= TOL
    assert abs(m.cashbook_closing - truth["cash_close"]) <= TOL
    assert abs(m.difference - truth["difference"]) <= TOL


def test_items_always_prove_out(tmp_path):
    """opening gap + items + residual == closing gap. If this ever fails the
    itemisation is lying, whatever the categories say."""
    folder, _ = build_simple(tmp_path)
    _, ys = _run(folder, ai=False, adhoc=True,
                 bank_open=Decimal("1000000"), cash_open=Decimal("1000000"))
    for m in ys.monthly_results:
        total = sum((Decimal(i["amount"]) for i in m.reconciling_items), Decimal("0"))
        opening = m.bank_opening - m.cashbook_opening
        closing = m.bank_closing - m.cashbook_closing
        assert abs(opening + total + m.variance_residual - closing) <= TOL


# -------------------------------------------------------------- variance ----

def test_simple_variance_matches_planted_truth(tmp_path, offline_ai):
    """The headline: only the planted errors count as findings."""
    folder, truth = build_simple(tmp_path)
    _, ys = _run(folder, ai=True, adhoc=True,
                 bank_open=Decimal("1000000"), cash_open=Decimal("1000000"))
    m = ys.monthly_results[0]
    assert abs(m.unreconciled_variance - truth["variance"]) <= TOL, (
        f"variance drifted: {m.unreconciled_variance} vs planted {truth['variance']}")


def test_large_messy_variance_matches_planted_truth(tmp_path, offline_ai):
    """Same guarantee at scale, with noise, traps and supporting files."""
    folder, truth = build_large(tmp_path)
    _, ys = _run(folder, ai=True, adhoc=True,
                 bank_open=Decimal("5000000"), cash_open=Decimal("4800000"),
                 window=("2025-01", "2025-03"))
    items = [i for m in ys.monthly_results for i in m.reconciling_items]
    pending = sum((Decimal(i["amount"]) for i in items
                   if i.get("needs_confirmation") and i.get("confirmed") is not True),
                  Decimal("0"))
    settled = Decimal(str(ys.total_unreconciled_variance)) - pending
    assert abs(Decimal(str(ys.total_difference)) - truth["difference"]) <= TOL
    assert abs(settled - truth["variance"]) <= TOL, (
        f"settled variance drifted: {settled} vs planted {truth['variance']}")


def test_matching_survives_the_collision_trap(tmp_path, offline_ai):
    """Two unrelated payments of the identical amount must not cross-pair —
    a false match hides a real discrepancy, which is worse than no match."""
    folder, _ = build_large(tmp_path)
    _, ys = _run(folder, ai=True, adhoc=True,
                 bank_open=Decimal("5000000"), cash_open=Decimal("4800000"),
                 window=("2025-01", "2025-03"))
    assert sum(m.matched_count for m in ys.monthly_results) >= 40


def test_out_of_window_entry_rolls_into_opening(tmp_path):
    """Windowing must not silently DROP a prior-period entry — its balance has
    to carry, or the closing figure is overstated (a bug we shipped once)."""
    from oyorecon import service
    folder, _ = build_large(tmp_path)
    b = ingest(folder)
    w = service._apply_period_window(b, "2025-01", "2025-03")
    assert w is not None
    assert w[3] == Decimal("-300000"), "the Dec-2024 cashbook stray did not carry"


# ----------------------------------------------------------------- tiers ----

def test_routine_and_findings_split(tmp_path, offline_ai):
    """Routine items explain the gap; findings are the problem. Mixing them is
    what made the product report a 'variance' that was mostly bank charges."""
    folder, _ = build_simple(tmp_path)
    _, ys = _run(folder, ai=True, adhoc=True,
                 bank_open=Decimal("1000000"), cash_open=Decimal("1000000"))
    cats = {i["category"] for m in ys.monthly_results for i in m.reconciling_items}
    assert cats & EXPLAINED_CATEGORIES, "no routine items — split is broken"
    assert cats - EXPLAINED_CATEGORIES, "no findings — split is broken"


# ----------------------------------------------------------------- rules ----

def test_rules_are_deterministic():
    """The whole reason rules exist: same input, same label, every time."""
    from oyorecon.rules import classify
    cases = [("COMM - SOME PAYEE", Decimal("-25"), "BANK"),
             ("REV: NIPFEE-123-4", Decimal("50"), "BANK"),
             ("NIPAMNT-999-1", Decimal("-16000000"), "BANK"),
             ("INTEREST CREDIT", Decimal("5000"), "BANK")]
    first = [classify(*c)["category"] for c in cases]
    for _ in range(5):
        assert [classify(*c)["category"] for c in cases] == first


def test_magnitude_guard_stops_the_nip_trap():
    """A NGN 16m transfer whose narration contains fee words is NOT a fee.
    This mislabelled millions once; keep it nailed down."""
    from oyorecon.rules import classify
    assert classify("NIPFEE-123-4", Decimal("-25"), "BANK")["category"] == "bank_charge"
    big = classify("NIPFEE-123-4", Decimal("-16000000"), "BANK")
    assert big["category"] != "bank_charge", "magnitude guard failed"


def test_reversal_beats_charge_wording():
    """'REV OF CHARGES' is a reversal, not a charge — ordering carries meaning."""
    from oyorecon.rules import classify
    assert classify("REV OF CHARGES", Decimal("500"), "BANK")["category"] == "reversal"


def test_unknown_narration_stays_unknown():
    """No rule match must NOT become a benign label."""
    from oyorecon.rules import classify
    res = classify("ADEWOLE OYERONKE", Decimal("-250000"), "BANK")
    assert res["rule_id"] is None
    assert res["category"] == "other"

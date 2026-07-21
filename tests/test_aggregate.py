"""Aggregate matching must reduce granularity noise and NOTHING else.

These tests are written as the safety case for the one component that could
make the books look reconciled without evidence. Each names the specific lie it
prevents. If one of these ever goes red, the reconciliation is overstating how
much it has explained — treat it as a correctness bug, not a flaky test.
"""
from datetime import date
from decimal import Decimal as D

import pytest

from oyorecon import aggregate
from oyorecon.matching import CashbookRow, MatchResult


class _BankLine:
    def __init__(self, i, d, narration, amount):
        self.row_index, self.date, self.narration, self.amount = i, d, narration, amount


def _payroll_bank(n=5, when=date(2025, 1, 10), each=D("-1000000")):
    return [_BankLine(i, when, f"SALARY TRANSFER TO STAFF {i} REF{900 + i}", each)
            for i in range(1, n + 1)]


def _prior(bank, cb):
    return MatchResult(matches=[],
                       unmatched_bank=[b.row_index for b in bank],
                       unmatched_cashbook=[r.row_index for r in cb])


def _agg(result):
    return [m for m in result.matches if m.method == "AGGREGATE"]


def test_pairs_one_cashbook_line_against_many_bank_transfers():
    """The case this module exists for: same event, different granularity."""
    bank = _payroll_bank()
    cb = [CashbookRow(1, date(2025, 1, 10), "SALARY PAYMENT JANUARY", D("-5000000"))]

    r = aggregate.match_aggregate(bank, cb, _prior(bank, cb))

    assert len(_agg(r)) == 1
    assert _agg(r)[0].cardinality == "5:1"
    assert r.unmatched_bank == [] and r.unmatched_cashbook == []


def test_refuses_when_two_cashbook_families_both_fit():
    """A coin flip that lands right half the time is worse than an honest
    unmatched item. Ambiguity must produce NO match."""
    bank = _payroll_bank()
    cb = [CashbookRow(1, date(2025, 1, 10), "SALARY PAYMENT JANUARY", D("-5000000")),
          CashbookRow(2, date(2025, 1, 11), "CONTRACTOR PAYMENT BATCH", D("-5000000"))]

    r = aggregate.match_aggregate(bank, cb, _prior(bank, cb))

    assert _agg(r) == []
    assert len(r.unmatched_bank) == 5


def test_does_not_absorb_a_genuine_difference():
    """The failure that would matter most: a real 800k gap quietly explained
    away. Tolerance covers rounding, never a difference someone must answer for."""
    bank = _payroll_bank()                       # totals -5,000,000
    cb = [CashbookRow(1, date(2025, 1, 10), "SALARY PAYMENT JANUARY", D("-4200000"))]

    r = aggregate.match_aggregate(bank, cb, _prior(bank, cb))

    assert _agg(r) == []
    assert len(r.unmatched_bank) == 5


def test_does_not_match_across_periods():
    """January's books must never be squared off against March's bank, however
    neatly the totals agree."""
    bank = _payroll_bank(when=date(2025, 3, 10))
    cb = [CashbookRow(1, date(2025, 1, 10), "SALARY PAYMENT JANUARY", D("-5000000"))]

    r = aggregate.match_aggregate(bank, cb, _prior(bank, cb))

    assert _agg(r) == []


def test_rounding_matches_but_the_residual_is_recorded():
    """Cent-level gaps are real and must be carried, not discarded — otherwise
    the arithmetic proof stops balancing."""
    bank = _payroll_bank()
    cb = [CashbookRow(1, date(2025, 1, 10), "SALARY PAYMENT JANUARY", D("-5000000.02"))]

    r = aggregate.match_aggregate(bank, cb, _prior(bank, cb))

    assert len(_agg(r)) == 1
    assert getattr(_agg(r)[0], "residual") == D("-0.02")
    assert aggregate.aggregate_report(r)["residual"] == D("-0.02")


def test_single_line_families_are_left_to_line_level_matching():
    """A lone line is not a 'group'. Grouping one-to-one here would bypass the
    stronger line-level evidence that already declined to match it."""
    bank = [_BankLine(1, date(2025, 1, 10), "SOME PAYMENT REF1", D("-5000000"))]
    cb = [CashbookRow(1, date(2025, 1, 10), "SOME PAYMENT", D("-5000000"))]

    r = aggregate.match_aggregate(bank, cb, _prior(bank, cb))

    assert _agg(r) == []


def test_never_reuses_a_line_in_two_matches():
    """Double-counting one bank line would fabricate value out of nothing."""
    bank = _payroll_bank(n=6)
    cb = [CashbookRow(1, date(2025, 1, 10), "SALARY PAYMENT JANUARY", D("-6000000")),
          CashbookRow(2, date(2025, 1, 12), "WAGES TOP UP", D("-6000000"))]

    r = aggregate.match_aggregate(bank, cb, _prior(bank, cb))

    used = [i for m in _agg(r) for i in m.bank_indexes]
    assert len(used) == len(set(used))


def test_report_exposes_what_rested_on_group_evidence():
    """A reviewer signing the statement must be able to see which part of the
    reconciliation is group evidence rather than line-level proof."""
    bank = _payroll_bank()
    cb = [CashbookRow(1, date(2025, 1, 10), "SALARY PAYMENT JANUARY", D("-5000000"))]

    rep = aggregate.aggregate_report(
        aggregate.match_aggregate(bank, cb, _prior(bank, cb)))

    assert rep["count"] == 1
    assert rep["bank_lines_absorbed"] == 5
    assert rep["value"] == D("-5000000")
    assert rep["pairs"][0]["cardinality"] == "5:1"


@pytest.mark.parametrize("text,expected_same", [
    ("SALARY TRANSFER TO STAFF 1 REF901", True),
    ("SALARY TRANSFER TO STAFF 288 REF9999", True),
    ("CONTRACTOR PAYMENT TO ACME", False),
])
def test_family_signature_ignores_references_but_not_wording(text, expected_same):
    """Signatures must collapse per-payee noise while keeping the kind of
    payment distinct — derived from the text, not a maintained pattern list."""
    base = aggregate.family_signature("SALARY TRANSFER TO STAFF 5 REF905")
    assert (aggregate.family_signature(text) == base) is expected_same

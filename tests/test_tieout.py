"""Tie-out (reconciliation statement) tests — synthetic, precise.

The contract: every naira of the books-vs-bank gap is accounted for, i.e.
    opening difference + sum(monthly movement differences) == closing difference
and each month is correctly labelled TIES / REVIEW / NO_BANK / NO_CASHBOOK.
"""
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from oyorecon.tieout import build_tieout


@dataclass
class _Bank:
    date: object
    amount: Decimal


@dataclass
class _Entry:
    date: object
    amount: Decimal


@dataclass
class _Cash:
    opening: Decimal
    entries: list = field(default_factory=list)


@dataclass
class _Bundle:
    statement_lines: list = field(default_factory=list)
    cashbook: object = None
    statement_header: dict = field(default_factory=dict)


def test_identity_holds_and_statuses():
    # Jan: bank +100 / books +100 -> TIES.  Feb: bank -50 / books -30 -> REVIEW (gap -20)
    bundle = _Bundle(
        statement_lines=[
            _Bank(date(2025, 1, 5), Decimal("100.00")),
            _Bank(date(2025, 2, 5), Decimal("-50.00")),
        ],
        cashbook=_Cash(opening=Decimal("10.00"), entries=[
            _Entry(date(2025, 1, 7), Decimal("100.00")),
            _Entry(date(2025, 2, 7), Decimal("-30.00")),
        ]),
        statement_header={"opening": Decimal("12.00"), "closing": Decimal("62.00")},
    )
    rep = build_tieout(bundle)
    by = {m.period: m for m in rep.months}
    assert by["2025-01"].status == "TIES"
    assert by["2025-02"].status == "REVIEW"
    assert by["2025-02"].difference == Decimal("-20.00")
    # opening gap (12 - 10 = 2) + total movement gap (0 + -20 = -20) == closing gap
    assert rep.opening_difference == Decimal("2.00")
    assert rep.total_difference == Decimal("-20.00")
    assert rep.closing_difference == Decimal("-18.00")
    assert rep.consistent is True            # 2 + (-20) == -18
    assert rep.cashbook_closing == Decimal("80.00")   # 10 + 100 - 30


def test_missing_side_is_flagged_not_an_error():
    bundle = _Bundle(
        statement_lines=[_Bank(date(2025, 3, 1), Decimal("5.00"))],
        cashbook=_Cash(opening=Decimal("0.00"), entries=[
            _Entry(date(2024, 8, 1), Decimal("-7.00"))]),   # books-only month
        statement_header={"opening": Decimal("0.00"), "closing": Decimal("5.00")},
    )
    rep = build_tieout(bundle)
    by = {m.period: m for m in rep.months}
    assert by["2024-08"].status == "NO_BANK"
    assert by["2025-03"].status == "NO_CASHBOOK"
    # the gap is still fully accounted for
    assert rep.consistent is True


def test_year_typo_is_redated_to_its_bank_twin():
    """The audit's real case: a cashbook row dated 2024-08-12 whose identical
    amount sits in the bank on 2025-08-12. It must be counted in 2025-08 (no
    phantom 2024-08 month), and the correction must be disclosed."""
    bundle = _Bundle(
        statement_lines=[
            _Bank(date(2025, 1, 5), Decimal("100.00")),
            _Bank(date(2025, 8, 12), Decimal("-6144900.00")),
            _Bank(date(2025, 12, 20), Decimal("50.00")),
        ],
        cashbook=_Cash(opening=Decimal("0.00"), entries=[
            _Entry(date(2025, 1, 5), Decimal("100.00")),
            _Entry(date(2024, 8, 12), Decimal("-6144900.00")),   # year typo
        ]),
        statement_header={"opening": Decimal("0.00"),
                          "closing": Decimal("-6144750.00")},
    )
    rep = build_tieout(bundle)
    periods = [m.period for m in rep.months]
    assert "2024-08" not in periods                    # no phantom month
    by = {m.period: m for m in rep.months}
    assert by["2025-08"].cashbook_net == Decimal("-6144900.00")
    assert by["2025-08"].status == "TIES"              # books now meet the bank
    assert rep.consistent is True
    assert len(rep.redated) == 1                       # and it's disclosed
    assert "2024-08-12" in rep.redated[0]


def test_out_of_period_entry_without_twin_is_left_alone():
    # no identical bank amount on that day+month -> too risky to move; the
    # phantom month stays visible (and the anomaly layer flags it)
    bundle = _Bundle(
        statement_lines=[_Bank(date(2025, 3, 1), Decimal("5.00"))],
        cashbook=_Cash(opening=Decimal("0.00"), entries=[
            _Entry(date(2024, 8, 1), Decimal("-7.00"))]),
        statement_header={"opening": Decimal("0.00"), "closing": Decimal("5.00")},
    )
    rep = build_tieout(bundle)
    assert "2024-08" in [m.period for m in rep.months]
    assert rep.redated == []


def test_undated_rows_do_not_crash():
    bundle = _Bundle(
        statement_lines=[_Bank(None, Decimal("9.00")),
                         _Bank(date(2025, 1, 1), Decimal("1.00"))],
        cashbook=_Cash(opening=Decimal("0.00"),
                       entries=[_Entry(None, Decimal("3.00"))]),
        statement_header={"opening": Decimal("0.00"), "closing": Decimal("1.00")},
    )
    rep = build_tieout(bundle)
    assert [m.period for m in rep.months] == ["2025-01"]   # undated dropped

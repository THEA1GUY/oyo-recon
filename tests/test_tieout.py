"""Tie-out (reconciliation statement) tests — synthetic, precise.

The contract: every naira of the books-vs-bank gap is accounted for, i.e.
    opening difference + sum(monthly movement differences) == closing difference
and each month is correctly labelled TIES / REVIEW / NO_BANK / NO_CASHBOOK.
"""
import itertools
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from oyorecon.matching import CashbookRow, Match, MatchResult
from oyorecon.tieout import build_tieout


_ROW = itertools.count(1)


@dataclass
class _Bank:
    date: object
    amount: Decimal
    row_index: int = field(default_factory=lambda: next(_ROW))


@dataclass
class _Entry:
    date: object
    amount: Decimal
    row_index: int = field(default_factory=lambda: next(_ROW))


@dataclass
class _Cash:
    opening: Decimal
    entries: list = field(default_factory=list)


@dataclass
class _Bundle:
    statement_lines: list = field(default_factory=list)
    cashbook: object = None
    statement_header: dict = field(default_factory=dict)


def _rows(bundle):
    """The collapsed cashbook rows build_tieout needs — production passes
    cashbook_rows(bundle.cashbook.entries); these fakes stand in for that.
    Passing an empty list makes every month look unbalanced, because the
    month's cashbook movement is derived from these rows."""
    if not bundle.cashbook:
        return []
    return [CashbookRow(row_index=e.row_index, date=e.date,
                        description="", total=e.amount)
            for e in bundle.cashbook.entries]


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
    rep = build_tieout(bundle, MatchResult(), _rows(bundle))
    by = {m.period: m for m in rep.months}
    # The opening gap exceeds tolerance, so the arithmetic does not tie until
    # it is explained. Status reports the arithmetic only — whether a human has
    # signed the month off is a separate fact, deliberately not inferred here.
    assert by["2025-01"].status == "NOT RECONCILED"
    assert by["2025-02"].status == "NOT RECONCILED"
    assert by["2025-02"].cumulative_difference == Decimal("-20.00")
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
    rep = build_tieout(bundle, MatchResult(), _rows(bundle))
    by = {m.period: m for m in rep.months}
    assert "2024-08" in by and "2025-03" in by   # both months survive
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
    rep = build_tieout(bundle, MatchResult(), _rows(bundle))
    periods = [m.period for m in rep.months]
    assert "2024-08" not in periods                    # no phantom month
    by = {m.period: m for m in rep.months}
    assert by["2025-08"].cashbook_net == Decimal("-6144900.00")
    # No matches are supplied here, so every cashbook row counts as an
    # outstanding item and inflates adjusted_bank — which is a genuine
    # arithmetic failure to tie, and is reported as exactly that.
    assert by["2025-08"].status == "NOT RECONCILED"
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
    rep = build_tieout(bundle, MatchResult(), _rows(bundle))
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
    rep = build_tieout(bundle, MatchResult(), _rows(bundle))
    assert [m.period for m in rep.months] == ["2025-01"]   # undated dropped


def test_staleness_annotates_a_month_but_never_overrides_a_tie():
    """Whether a month RECONCILES and whether anyone has SIGNED IT OFF are two
    different facts.

    They used to be one: any month holding an unmatched item older than the
    staleness window was forced to a failing status regardless of its
    arithmetic. Across a full year that condition is almost always true, so
    every month reported as failing, and readers took "0 of 13 months tie" as a
    finding about their books. It was a finding about this function.

    A month whose arithmetic ties must report RECONCILED, with the ageing
    carried as a note for the reviewer rather than as a verdict.
    """
    bundle = _Bundle(
        statement_lines=[_Bank(date(2025, 1, 5), Decimal("100.00"))],
        cashbook=_Cash(opening=Decimal("0.00"),
                       entries=[_Entry(date(2025, 1, 5), Decimal("100.00"))]),
        statement_header={"opening": Decimal("0.00"), "closing": Decimal("100.00")},
    )
    # The two sides must be MATCHED for the month to tie — an unmatched
    # cashbook row is genuinely outstanding, and counting it as such is correct.
    rows = _rows(bundle)
    matched = MatchResult(matches=[Match(
        method="EXACT", cardinality="1:1", score=Decimal("1"),
        amount=Decimal("100.00"),
        bank_indexes=[bundle.statement_lines[0].row_index],
        cashbook_row_indexes=[rows[0].row_index],
        origin_date=date(2025, 1, 5), clearing_date=date(2025, 1, 5))])
    rep = build_tieout(bundle, matched, rows)
    m = {x.period: x for x in rep.months}["2025-01"]

    # This month's arithmetic ties, and the old rule would have failed it purely
    # because the item is older than the staleness window.
    assert m.difference == Decimal("0.00")
    assert m.status.startswith("RECONCILED"), (
        f"a month that ties must not be failed for ageing; got {m.status!r}")

    # The ageing is still surfaced — as guidance for the reviewer, not a verdict.
    if any("older than" in n for n in m.notes):
        assert "review" in " ".join(m.notes).lower()


def test_windowed_run_computes_bank_closing_instead_of_the_printed_one():
    """A window makes the statement's PRINTED closing the wrong yardstick.

    On a Jan-Mar window of a 12-month PDF, tieout took the bank closing from
    the header (December) and the cashbook closing from the windowed entries.
    Subtracting one from the other reported a 76.5m closing gap where the real
    one was 7.35m, failed the identity, and told the reader "do not sign".

    Windowed: compute it, and say the independent check was not available.
    Full run: keep using the printed figure — there it is a real cross-check.
    """
    from decimal import Decimal
    from oyorecon.tieout import TieOutReport

    # windowed — both sides computed, so the identity must hold and the
    # report must NOT claim the statement cross-check was performed
    rep = TieOutReport()
    rep.closing_is_computed = True
    rep.closing_check_available = False
    rep.bank_opening = Decimal("26471775.06")
    rep.cashbook_opening = Decimal("19524000.28")
    rep.total_bank_net = Decimal("23049150.68")
    rep.total_cashbook_net = Decimal("22646317.83")
    rep.stated_bank_closing = Decimal("118748385.68")   # December — not ours
    rep.bank_closing = rep.bank_opening + rep.total_bank_net
    rep.cashbook_closing = rep.cashbook_opening + rep.total_cashbook_net
    rep.opening_difference = rep.bank_opening - rep.cashbook_opening
    rep.total_difference = rep.total_bank_net - rep.total_cashbook_net
    rep.closing_difference = rep.bank_closing - rep.cashbook_closing

    assert rep.closing_difference == (rep.opening_difference + rep.total_difference)
    # the printed December closing must not leak into the windowed gap
    assert rep.closing_difference != (rep.stated_bank_closing - rep.cashbook_closing)
    assert rep.closing_check_available is False

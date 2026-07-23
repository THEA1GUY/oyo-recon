"""Rulings on records outside the chosen reporting period.

The calendar range is a statement of intent: reconcile THIS period. Money dated
before it still set the balance the period opens on, so by default it is counted
into the opening — never dropped silently. A human may rule a record a data
error instead, but that changes the reported figures, so it demands a reason and
is recorded against a person.
"""
import datetime as dt
from decimal import Decimal as D

import pytest

from oyorecon import service, storage


@pytest.fixture(autouse=True)
def _clean_rulings():
    """Each test starts with no rulings in force, and leaves none behind."""
    conn = storage.connect()
    conn.execute("DELETE FROM window_decision")
    conn.commit()
    yield
    conn = storage.connect()
    conn.execute("DELETE FROM window_decision")
    conn.commit()


class _Line:
    def __init__(self, d, amount):
        self.date, self.amount = d, D(amount)
        self.narration, self.row_index = "x", 1


class _Cash:
    def __init__(self, entries, opening="100"):
        self.entries, self.opening = entries, D(opening)


class _Bundle:
    def __init__(self, bank, cash, opening="50"):
        self.statement_lines, self.cashbook = bank, cash
        self.statement_header = {"opening": D(opening)}


def _bundle_with_stray():
    """A cashbook carrying one entry dated before the window."""
    return _Bundle(bank=[_Line(dt.date(2025, 3, 1), "-100")],
                   cash=_Cash([_Line(dt.date(2024, 8, 1), "-6144900"),
                               _Line(dt.date(2025, 3, 1), "-100")]))


def test_default_counts_stray_into_the_opening():
    """No ruling = the safe, arithmetically correct default: the money still
    happened, so it sets the balance the period starts from."""
    b = _bundle_with_stray()
    before_opening = b.cashbook.opening
    service._apply_period_window(b, "2025-01", "2025-12")

    assert b.cashbook.opening == before_opening + D("-6144900")
    notice = service._window_notice(b, ("2025-01", "2025-12", D("0"), D("0")))
    assert notice["rolled_into_opening"] == "-6144900.00"
    assert notice["dropped_by_ruling"] == "0"


def test_a_drop_ruling_excludes_it_and_leaves_the_opening_alone():
    """Ruled a data error: excluded entirely, and the opening stays exactly as
    the file states it."""
    service.decide_out_of_window("cashbook", "2024-08", "drop", "misdated row")
    b = _bundle_with_stray()
    before_opening = b.cashbook.opening
    service._apply_period_window(b, "2025-01", "2025-12")

    assert b.cashbook.opening == before_opening        # untouched
    notice = service._window_notice(b, ("2025-01", "2025-12", D("0"), D("0")))
    assert notice["dropped_by_ruling"] == "-6144900.00"
    assert notice["rolled_into_opening"] == "0"


def test_dropping_requires_a_reason():
    """Excluding money changes the reported figures — it may not be a bare
    click. A reason is what makes it auditable."""
    out = service.decide_out_of_window("cashbook", "2024-08", "drop", "   ")
    assert out["ok"] is False and "say why" in out["error"]


def test_only_count_or_drop_are_valid():
    assert service.decide_out_of_window("cashbook", "2024-08", "maybe", "x")["ok"] is False


def test_the_ruling_records_who_and_when():
    """The audit trail: a figure that moved because a human said so must be
    traceable to that person."""
    service.decide_out_of_window("bank", "2023-05", "drop", "belongs to another client",
                                 decided_by="auditor-1")
    got = service.list_out_of_window_decisions()["decisions"]

    assert len(got) == 1
    assert got[0]["decided_by"] == "auditor-1"
    assert got[0]["reason"] == "belongs to another client"
    assert got[0]["created_at"]


def test_rulings_are_generic_not_tied_to_any_date_or_client():
    """Nothing about this is specific to one client's stray month — an invented
    period on the other side of the window behaves identically."""
    service.decide_out_of_window("cashbook", "2019-11", "drop", "prior system")
    b = _Bundle(bank=[_Line(dt.date(2025, 3, 1), "-100")],
                cash=_Cash([_Line(dt.date(2019, 11, 1), "-777")]))
    opening = b.cashbook.opening
    service._apply_period_window(b, "2025-01", "2025-12")

    assert b.cashbook.opening == opening               # dropped, not rolled


def test_records_after_the_window_are_never_rolled_in():
    """A later period cannot affect the balance this period starts from."""
    b = _Bundle(bank=[_Line(dt.date(2027, 9, 1), "-42")], cash=_Cash([]))
    service._apply_period_window(b, "2025-01", "2025-12")

    assert b.statement_header["opening"] == D("50")    # untouched
    notice = service._window_notice(b, ("2025-01", "2025-12", D("0"), D("0")))
    assert notice["excluded_after"] == "-42.00"


def test_no_notice_when_everything_is_inside_the_window():
    """Clean files must produce no banner at all — no noise."""
    b = _Bundle(bank=[_Line(dt.date(2025, 5, 1), "-1")],
                cash=_Cash([_Line(dt.date(2025, 6, 1), "-2")]))
    w = service._apply_period_window(b, "2025-01", "2025-12")

    assert service._window_notice(b, w) is None

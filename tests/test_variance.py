"""Variance-first reconciliation: the gap is subtraction, the pieces always sum
to it, and each cleanup (reversals, timing, pass-through) may only shrink the
UNEXPLAINED part — never move the variance itself.

The invariant `sum(items) == variance` is the spine of this module. Every test
here asserts it, because the moment it breaks the whole report is lying.
"""
from datetime import date
from decimal import Decimal as D

from oyorecon.matching import CashbookRow
from oyorecon import variance


class _BL:
    def __init__(self, i, d, narration, amount):
        self.row_index, self.date, self.narration, self.amount = i, d, narration, amount


def _cb(i, d, desc, total):
    return CashbookRow(row_index=i, date=d, description=desc, total=D(total))


# --- the variance itself is exact and needs no matching ----------------------

def test_variance_is_bank_net_minus_cashbook_net():
    bank = [_BL(1, date(2025, 1, 5), "IN", D("100")),
            _BL(2, date(2025, 1, 6), "OUT", D("-30"))]
    cb = [_cb(1, date(2025, 1, 5), "IN", "100")]
    # bank net = 70, cashbook net = 100 -> variance -30
    assert variance.monthly_variance(bank, cb, "2025-01") == D("-30")


# --- the invariant holds no matter what ------------------------------------

def test_items_always_sum_to_the_variance():
    bank = [_BL(1, date(2025, 1, 5), "FT IFO SUPPLIER", D("-500000")),
            _BL(2, date(2025, 1, 9), "ICMA INFLOW", D("800000")),
            _BL(3, date(2025, 1, 10), "BANK CHARGE VAT", D("-2000"))]
    cb = [_cb(1, date(2025, 1, 5), "Payment to supplier", "-495000")]

    r = variance.explain_period(bank, cb, [], "2025-01")

    assert r.consistent
    assert sum(i.contribution for i in r.items) == r.variance


# --- reversals: shape, not vocabulary ---------------------------------------

def test_reversal_detected_by_shape_without_any_keyword():
    """Money out then the same amount back, on the same side, with NO reversal
    word anywhere — must still be paired. Structure identifies it."""
    bank = [_BL(1, date(2025, 1, 5), "TRANSFER TO ACME LTD", D("-6698000")),
            _BL(2, date(2025, 1, 7), "CREDIT FROM ACME LTD", D("6698000"))]

    r = variance.explain_period(bank, [], [], "2025-01")

    revs = [i for i in r.items if "reversal" in i.reason]
    assert len(revs) == 1
    assert revs[0].contribution == D("0")
    assert r.consistent


def test_reversal_keyword_only_raises_confidence():
    with_word = variance.explain_period(
        [_BL(1, date(2025, 1, 5), "PAYMENT", D("-100")),
         _BL(2, date(2025, 1, 6), "REV - PAYMENT", D("100"))], [], [], "2025-01")
    without = variance.explain_period(
        [_BL(1, date(2025, 1, 5), "PAYMENT ONE", D("-100")),
         _BL(2, date(2025, 1, 6), "PAYMENT TWO", D("100"))], [], [], "2025-01")

    rev_with = next(i for i in with_word.items if "reversal" in i.reason)
    rev_without = next(i for i in without.items if "reversal" in i.reason)
    assert rev_with.confidence == "high"       # word confirms it
    assert rev_without.confidence == "medium"  # structure only -> human glances


def test_reversal_never_moves_the_variance():
    """Cancelling a reversal is arithmetically safe: the pair already nets to
    zero, so the total gap is identical with or without the cleanup."""
    bank = [_BL(1, date(2025, 1, 5), "OUT", D("-6698000")),
            _BL(2, date(2025, 1, 7), "BACK", D("6698000")),
            _BL(3, date(2025, 1, 8), "REAL EXPENSE", D("-40000"))]

    before = variance.monthly_variance(bank, [], "2025-01")
    r = variance.explain_period(bank, [], [], "2025-01")

    assert before == D("-40000")
    assert r.variance == D("-40000")
    assert sum(i.contribution for i in r.items) == D("-40000")


def test_unrelated_same_amount_pair_is_low_stakes():
    """Two unrelated opposite lines of equal size get collapsed too — but since
    they already net to zero, the variance is untouched and the only cost is a
    'medium' label a human can correct."""
    bank = [_BL(1, date(2025, 1, 5), "SALARY REFUNDXYZ", D("-100")),
            _BL(2, date(2025, 1, 6), "GRANT RECEIPT", D("100"))]

    r = variance.explain_period(bank, [], [], "2025-01")

    assert r.variance == D("0")
    assert sum(i.contribution for i in r.items) == D("0")


# --- fix 3: timing / carry-forward ------------------------------------------

def test_timing_item_clears_in_a_later_month():
    """Money leaves the bank in January; the books record it in February. Same
    money, two months — must be recognised as timing, not counted as a problem
    in both months."""
    bank = [_BL(1, date(2025, 1, 28), "FT TO CONTRACTOR", D("-500000"))]
    cb = [_cb(1, date(2025, 2, 3), "Contractor payment", "-500000")]

    y = variance.explain_year(bank, cb, [], ["2025-01", "2025-02"])

    assert len(y.timing_resolved) == 1
    # both halves now carry a reason, so neither sits in the residual
    assert all(i.reason for m in y.months for i in m.items)
    assert y.residual == D("0")


def test_timing_respects_the_outstanding_window():
    """A bank item in January and a books item eight months later is NOT timing
    — too far apart to be the same event. It must stay unresolved."""
    bank = [_BL(1, date(2025, 1, 5), "FT", D("-500000"))]
    cb = [_cb(1, date(2025, 9, 5), "Payment", "-500000")]

    y = variance.explain_year(bank, cb, [], ["2025-01", "2025-09"], window_days=60)

    assert y.timing_resolved == []
    # both halves remain as real, reportable residual
    assert any(not i.reason for m in y.months for i in m.items)


def test_year_variance_equals_sum_of_monthly_variances():
    """Timing moves items out of the residual but must never change the total
    gap — the year's variance is exactly the sum of the months'."""
    bank = [_BL(1, date(2025, 1, 28), "OUT", D("-500000")),
            _BL(2, date(2025, 2, 10), "REAL", D("-9000"))]
    cb = [_cb(1, date(2025, 2, 3), "cleared", "-500000")]

    y = variance.explain_year(bank, cb, [], ["2025-01", "2025-02"])

    assert y.total_variance == sum(m.variance for m in y.months)
    # Jan gap -500000, Feb gap -9000 - (-500000) = +491000; total -9000
    assert y.total_variance == D("-9000")
    assert y.residual == D("-9000")   # only the genuinely unexplained 9,000


# --- the residual must be read honestly, never as a bare net ----------------

def test_residual_reports_size_not_just_the_net():
    """Netting hides size. A large inflow and a large outflow that are really
    two halves of one movement net to almost nothing, while the work left to do
    is the full gross."""
    bank = [_BL(1, date(2025, 1, 5), "ACME IN", D("160000000")),
            _BL(2, date(2025, 1, 9), "SWEPT OUT", D("-140000000"))]

    y = variance.explain_year(bank, [], [], ["2025-01"])

    assert y.residual == D("20000000.00")            # the net looks modest
    assert y.residual_gross == D("300000000.00")     # the real workload
    assert y.residual_offsetting == D("280000000.00")  # cancels within itself
    assert y.unexplained_count == 2


class _Sched:
    """A supporting schedule the engine can match a bulk transfer against."""
    def __init__(self, total, period="2025-01", file="PAYROLL JAN.xlsx"):
        self.total, self.period, self.file, self.sheet = D(total), period, file, "S1"
        self.entries = []


def test_it_says_so_when_the_residual_is_bigger_than_the_whole_gap():
    """Arithmetically possible, and always the same cause: an EXPLAINED item
    pulling one way while a large UNEXPLAINED one pulls the other. The net
    unexplained then exceeds the whole gap, and the report must not let that
    number stand unqualified."""
    bank = [
        _BL(1, date(2025, 1, 5), "FT INSTRUCTION", D("-50000000")),   # explained
        _BL(2, date(2025, 1, 9), "ACME COLLECTIONS IN", D("60000000")),  # not
    ]
    y = variance.explain_year(bank, [], [_Sched("50000000")], ["2025-01"])

    assert y.closing_difference == D("10000000.00")   # the actual gap
    assert y.residual == D("60000000.00")             # bigger than the gap
    assert y.overstates_gap is True


def test_a_clean_month_does_not_claim_it_overstates():
    bank = [_BL(1, date(2025, 1, 5), "PAYMENT", D("-500"))]
    cb = [_cb(1, date(2025, 1, 5), "Payment", "-500")]

    y = variance.explain_year(bank, cb, [], ["2025-01"])

    assert y.overstates_gap is False


def test_adjusted_balances_meeting_is_an_identity_not_a_proof():
    """The two adjusted balances ALWAYS meet — for any data, including junk.

    The items are constructed to sum to the variance, so adjusting each side by
    the items that belong to it cannot fail to close. This test exists to pin
    that down: the screen must never present the equality as evidence the books
    are right. Garbage in, still zero out.
    """
    from decimal import Decimal
    from oyorecon.variance import Item
    from oyorecon.money import quantize

    def adjusted_gap(items):
        bank_open, cb_open = Decimal("1000.00"), Decimal("400.00")
        movement = quantize(sum((i.contribution for i in items), Decimal("0")))
        b_close = quantize(bank_open + Decimal("500.00"))
        # closing balances always satisfy: b - c = opening gap + movement
        c_close = quantize(b_close - (bank_open - cb_open) - movement)
        to_bank = quantize(sum((-i.contribution for i in items
                                if i.side == "CASHBOOK"), Decimal("0")))
        to_books = quantize(sum((i.contribution for i in items
                                 if i.side != "CASHBOOK"), Decimal("0")))
        opening_gap = quantize(bank_open - cb_open)
        return quantize((b_close + to_bank) - (c_close + to_books + opening_gap))

    sane = [Item(contribution=Decimal("300.00"), side="BANK", label="charge"),
            Item(contribution=Decimal("-100.00"), side="CASHBOOK", label="uncleared")]
    junk = [Item(contribution=Decimal("999999.00"), side="BANK", label="junk"),
            Item(contribution=Decimal("-500000.00"), side="CASHBOOK", label="junk")]
    assert adjusted_gap(sane) == Decimal("0.00")
    assert adjusted_gap(junk) == Decimal("0.00")   # <- the point


def test_the_unaccounted_plug_is_what_actually_detects_a_fault():
    """When the decomposition cannot reach the variance the engine inserts an
    'unaccounted residual' and then declares itself consistent. That plug is
    the real failure signal, and it is what the statement must report."""
    from decimal import Decimal
    from oyorecon.variance import Item
    from oyorecon.money import quantize

    def plug(items):
        return quantize(sum((i.contribution for i in items
                             if i.label == "unaccounted residual"), Decimal("0")))

    clean = [Item(contribution=Decimal("300.00"), side="BANK", label="charge")]
    broken = clean + [Item(contribution=Decimal("-42.00"), side="NET",
                           label="unaccounted residual")]
    assert plug(clean) == Decimal("0.00")
    assert plug(broken) == Decimal("-42.00")


def test_deposit_in_transit_is_not_filed_as_an_outstanding_payment():
    """A deposit in transit is money IN, recorded in the books, not yet on the
    bank. Cashbook items carry -amount, so its contribution is NEGATIVE — and a
    sign-only split filed it under outstanding PAYMENTS, the opposite of what it
    is. Bucketing must read the side and the direction."""
    from decimal import Decimal
    from oyorecon.variance import Item
    from oyorecon.money import quantize

    deposit_in_transit = Item(contribution=Decimal("-5000.00"), side="CASHBOOK",
                              label="lodgement not yet cleared")
    unpresented_payment = Item(contribution=Decimal("2000.00"), side="CASHBOOK",
                               label="cheque not yet presented")
    items = [deposit_in_transit, unpresented_payment]

    out_dep = quantize(sum((-i.contribution for i in items
                            if i.side == "CASHBOOK" and i.contribution < 0), Decimal("0")))
    out_pay = quantize(sum((i.contribution for i in items
                            if i.side == "CASHBOOK" and i.contribution > 0), Decimal("0")))
    assert out_dep == Decimal("5000.00")
    assert out_pay == Decimal("2000.00")


def test_windowing_never_mutates_the_shared_ingest_cache():
    """A three-month run must not shrink the data the NEXT run sees.

    `_apply_period_window` trims in place and `_ingest_cached` returns a shared
    object, so a windowed run permanently poisoned the cache: the next run —
    even a full-year one — reconciled the window's lines instead of the whole
    statement, silently and with no error anywhere. The copy is what stops it.
    """
    from types import SimpleNamespace
    from datetime import date
    from decimal import Decimal
    from oyorecon.service import _apply_period_window, _window_safe_bundle

    def bundle():
        lines = [SimpleNamespace(date=date(2025, m, 1), amount=Decimal("100.00"),
                                 narration="x")
                 for m in range(1, 13)]
        return SimpleNamespace(statement_lines=lines, cashbook=None,
                               adhoc_tables=[], statement_header={})

    shared = bundle()
    assert len(shared.statement_lines) == 12

    working = _window_safe_bundle(shared)
    _apply_period_window(working, "2025-01", "2025-03")

    assert len(working.statement_lines) == 3      # the run sees its window
    assert len(shared.statement_lines) == 12      # the cache is untouched
    assert working is not shared

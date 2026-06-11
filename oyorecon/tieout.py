"""Tie-out engine — the actual bank reconciliation statement.

This is the core of a reconciliation: prove whether the BOOKS (cashbook) and the
BANK (statement) agree, and where they don't, quantify the gap month by month so
a human can explain each piece.

It does NOT pretend they tie. On real OYO data the cashbook and the bank account
move differently (timing differences, and the cashbook may track only part of the
account). So the honest output is a *reconciliation statement*:

    opening difference  +  sum of monthly movement differences  =  closing difference

If that identity holds to the kobo, the arithmetic is sound and every naira of the
gap is localised to a month — which is exactly what an accountant needs to chase
it down. The tool surfaces the differences; the human explains them.

Sign convention: both bank lines and cashbook entries use +money-in / -money-out,
so a period's "net" is just the sum of its amounts.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from .dates import period_key
from .money import quantize

_ZERO = Decimal("0")


@dataclass
class MonthTie:
    period: str
    bank_in: Decimal
    bank_out: Decimal
    bank_net: Decimal
    cashbook_in: Decimal
    cashbook_out: Decimal
    cashbook_net: Decimal
    difference: Decimal              # bank_net - cashbook_net
    cumulative_difference: Decimal   # running total of difference
    status: str                      # TIES | REVIEW | NO_BANK | NO_CASHBOOK


@dataclass
class TieOutReport:
    months: list[MonthTie] = field(default_factory=list)
    bank_opening: Decimal = _ZERO
    bank_closing: Decimal = _ZERO
    cashbook_opening: Decimal = _ZERO
    cashbook_closing: Decimal = _ZERO       # opening + sum(cashbook_net)
    opening_difference: Decimal = _ZERO     # bank_opening - cashbook_opening
    closing_difference: Decimal = _ZERO     # bank_closing - cashbook_closing
    total_bank_net: Decimal = _ZERO
    total_cashbook_net: Decimal = _ZERO
    total_difference: Decimal = _ZERO       # total_bank_net - total_cashbook_net
    consistent: bool = False                # opening_diff + sum(diffs) == closing_diff
    redated: list = field(default_factory=list)  # disclosed date-typo corrections

    @property
    def months_to_review(self) -> int:
        return sum(1 for m in self.months if m.status == "REVIEW")


def _split(amounts) -> tuple[Decimal, Decimal, Decimal]:
    """Return (money_in, money_out, net) for a list of signed amounts."""
    money_in = sum((a for a in amounts if a > 0), _ZERO)
    money_out = sum((a for a in amounts if a < 0), _ZERO)
    return quantize(money_in), quantize(money_out), quantize(money_in + money_out)


def build_tieout(bundle, tolerance: Decimal = Decimal("1.00")) -> TieOutReport:
    """Build the reconciliation statement from a parsed bundle.

    tolerance: a month whose |bank_net - cashbook_net| is within this is marked
    TIES (default ₦1.00 — kobo-level rounding only). Everything else is REVIEW.
    """
    from .anomaly import cross_year_typos

    rep = TieOutReport()

    # Cashbook dates outside the statement period with exactly ONE identical-
    # amount bank line on the same day+month of another year are treated as
    # year typos: counted in the twin's month (else they fabricate a phantom
    # month and misstate the real month's gap). Every correction is disclosed
    # in rep.redated and raised as a RECORD exception — never silent.
    redate = {}
    for t in cross_year_typos(bundle):
        if t["corrected_date"] is not None:
            e = t["entry"]
            redate[id(e)] = t["corrected_date"]
            rep.redated.append(
                f"{getattr(e, 'description', '')[:30]} {e.amount} dated {e.date} "
                f"counted as {period_key(t['corrected_date'])} (bank shows the "
                f"identical amount on {t['corrected_date']})")

    # ---- gather per-month amounts (skip undated rows; they can't be placed) ----
    bank: dict[str, list[Decimal]] = {}
    cash: dict[str, list[Decimal]] = {}
    for ln in bundle.statement_lines:
        if ln.date is not None:
            bank.setdefault(period_key(ln.date), []).append(ln.amount)
    if bundle.cashbook:
        for e in bundle.cashbook.entries:
            d = redate.get(id(e), e.date)
            if d is not None:
                cash.setdefault(period_key(d), []).append(e.amount)

    # ---- balances / opening positions ----
    rep.bank_opening = bundle.statement_header.get("opening", _ZERO) or _ZERO
    rep.bank_closing = bundle.statement_header.get("closing", _ZERO) or _ZERO
    rep.cashbook_opening = (bundle.cashbook.opening if bundle.cashbook
                            and bundle.cashbook.opening is not None else _ZERO)

    # ---- per-month tie rows ----
    running = _ZERO
    for per in sorted(set(bank) | set(cash)):
        b_in, b_out, b_net = _split(bank.get(per, []))
        c_in, c_out, c_net = _split(cash.get(per, []))
        diff = quantize(b_net - c_net)
        running = quantize(running + diff)
        if per not in bank:
            status = "NO_BANK"
        elif per not in cash:
            status = "NO_CASHBOOK"
        elif abs(diff) <= tolerance:
            status = "TIES"
        else:
            status = "REVIEW"
        rep.months.append(MonthTie(per, b_in, b_out, b_net, c_in, c_out, c_net,
                                   diff, running, status))

    # ---- totals + the reconciliation identity ----
    rep.total_bank_net = quantize(sum((m.bank_net for m in rep.months), _ZERO))
    rep.total_cashbook_net = quantize(sum((m.cashbook_net for m in rep.months), _ZERO))
    rep.total_difference = quantize(rep.total_bank_net - rep.total_cashbook_net)
    rep.cashbook_closing = quantize(rep.cashbook_opening + rep.total_cashbook_net)
    rep.opening_difference = quantize(rep.bank_opening - rep.cashbook_opening)
    rep.closing_difference = quantize(rep.bank_closing - rep.cashbook_closing)

    # the proof: opening gap + every month's movement gap == closing gap.
    # if this holds, no naira is lost — the whole difference is accounted for.
    rep.consistent = (
        quantize(rep.opening_difference + rep.total_difference)
        == rep.closing_difference)
    return rep


def render_tieout_text(rep: TieOutReport) -> str:
    L = ["=" * 72,
         "RECONCILIATION STATEMENT  (books vs bank — where they agree & differ)",
         "=" * 72, "",
         f"  Opening   bank {rep.bank_opening:>16}   books {rep.cashbook_opening:>16}"
         f"   diff {rep.opening_difference:>15}",
         f"  Closing   bank {rep.bank_closing:>16}   books {rep.cashbook_closing:>16}"
         f"   diff {rep.closing_difference:>15}",
         "",
         f"  {'month':9}{'bank net':>16}{'books net':>16}{'difference':>16}{'running':>16}  status"]
    for m in rep.months:
        L.append(f"  {m.period:9}{m.bank_net:>16}{m.cashbook_net:>16}"
                 f"{m.difference:>16}{m.cumulative_difference:>16}  {m.status}")
    L += ["",
          f"  TOTAL movement   bank {rep.total_bank_net}   books {rep.total_cashbook_net}"
          f"   diff {rep.total_difference}",
          f"  Arithmetic consistent (opening diff + movements = closing diff): "
          f"{rep.consistent}",
          f"  Months needing review: {rep.months_to_review}"]
    for note in rep.redated:
        L.append(f"  DATE CORRECTED: {note}")
    L.append("=" * 72)
    return "\n".join(L)

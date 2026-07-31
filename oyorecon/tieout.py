"""Tie-out engine — the actual bank reconciliation statement.

This is the core of a reconciliation: prove whether the BOOKS (cashbook) and the
BANK (statement) agree, and where they don't, quantify the gap month by month so
a human can explain each piece.

It does NOT pretend they tie. On real data the cashbook and the bank account
move differently (timing differences, and the cashbook may track only part of the
account). So the honest output is a *reconciliation statement*:

    Adjusted Bank = Bank Balance + Outstanding Cashbook items - Outstanding Bank items
    Adjusted Cashbook = Cashbook Balance
    Difference = Adjusted Bank - Adjusted Cashbook

Sign convention: both bank lines and cashbook entries use +money-in / -money-out,
so a period's "net" is just the sum of its amounts.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from .dates import period_key
from .money import quantize
from .matching import MatchResult, CashbookRow
from .models import BankLine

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
    bank_closing: Decimal
    cashbook_closing: Decimal
    outstanding_cashbook: Decimal
    outstanding_bank: Decimal
    adjusted_bank: Decimal
    difference: Decimal              # adjusted_bank - cashbook_closing
    cumulative_difference: Decimal   # legacy support: running total of bank_net - cashbook_net
    status: str                      # RECONCILED | RECONCILED WITH PRIOR CLEARANCES | NOT RECONCILED
    prior_clearances: int            # Count of items that cleared in this month but originated prior
    notes: list[str] = field(default_factory=list)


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
    stated_bank_closing: Decimal | None = None  # what the STATEMENT prints
    closing_is_computed: bool = False       # True when a window forced us to compute it
    closing_check_available: bool = True     # False = statement closing covers another period
    gap_breakdown: list = field(default_factory=list)  # [GapBreakdownItem]
    redated: list = field(default_factory=list)  # disclosed date-typo corrections

    @property
    def months_to_review(self) -> int:
        return sum(1 for m in self.months if m.status == "NOT RECONCILED")


def _split(amounts) -> tuple[Decimal, Decimal, Decimal]:
    """Return (money_in, money_out, net) for a list of signed amounts."""
    money_in = sum((a for a in amounts if a > 0), _ZERO)
    money_out = sum((a for a in amounts if a < 0), _ZERO)
    return quantize(money_in), quantize(money_out), quantize(money_in + money_out)


def build_tieout(bundle, match_result: MatchResult, cb_rows: list[CashbookRow],
                 tolerance: Decimal = Decimal("1.00")) -> TieOutReport:
    """Build the reconciliation statement from a parsed bundle,
    match results, and collapsed cashbook rows.

    tolerance: a month whose |difference| is within this is considered tied
    (default ₦1.00 — kobo-level rounding only).
    """
    from .anomaly import cross_year_typos
    from .config import settings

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

    # ---- gather per-month amounts ----
    bank_by_period: dict[str, list[BankLine]] = {}
    for ln in bundle.statement_lines:
        if ln.date is not None:
            bank_by_period.setdefault(period_key(ln.date), []).append(ln)

    cb_by_period: dict[str, list[CashbookRow]] = {}
    cb_redated = {}
    if bundle.cashbook:
        for e in bundle.cashbook.entries:
            if id(e) in redate:
                cb_redated[e.row_index] = redate[id(e)]
                
    for r in cb_rows:
        d = cb_redated.get(r.row_index, r.date)
        if d is not None:
            cb_by_period.setdefault(period_key(d), []).append(r)

    # Establish mapping from row index to its matched match object (if any)
    cb_matches = {}
    bank_matches = {}
    for m in match_result.matches:
        for idx in m.cashbook_row_indexes:
            cb_matches[idx] = m
        for idx in m.bank_indexes:
            bank_matches[idx] = m

    # ---- balances / opening positions ----
    rep.bank_opening = bundle.statement_header.get("opening", _ZERO) or _ZERO
    # The statement's PRINTED closing describes the WHOLE document. On a windowed
    # run (Jan-Mar of a 12-month PDF) it belongs to a different period, and
    # subtracting the window's computed cashbook closing from it produced a
    # closing gap of 76.5m where the real one was 7.35m — which then failed the
    # identity below and told the reader "do not sign".
    #
    # So: use the printed figure only when the whole statement is in scope,
    # where it is a genuine INDEPENDENT check that our parsed movement
    # reproduces what the bank says. When windowed, compute it and record that
    # the independent check was not available — never silently claim a proof we
    # did not perform.
    rep.stated_bank_closing = bundle.statement_header.get("closing") or None
    _windowed = bool(getattr(bundle, "window_excluded", None))
    rep.closing_check_available = not _windowed
    rep.closing_is_computed = _windowed
    rep.bank_closing = _ZERO if _windowed else (rep.stated_bank_closing or _ZERO)
    rep.cashbook_opening = (bundle.cashbook.opening if bundle.cashbook
                            and bundle.cashbook.opening is not None else _ZERO)

    # ---- per-month tie rows ----
    all_periods = sorted(set(bank_by_period) | set(cb_by_period))
    cumulative_bank = rep.bank_opening
    cumulative_cb = rep.cashbook_opening
    running = _ZERO

    for per in all_periods:
        b_amounts = [ln.amount for ln in bank_by_period.get(per, [])]
        c_amounts = [r.total for r in cb_by_period.get(per, [])]
        b_in, b_out, b_net = _split(b_amounts)
        c_in, c_out, c_net = _split(c_amounts)
        
        cumulative_bank = quantize(cumulative_bank + b_net)
        cumulative_cb = quantize(cumulative_cb + c_net)
        
        # Outstanding items calculation using match data
        out_cb = _ZERO   # cashbook items not yet on bank
        out_bank = _ZERO  # bank items not yet in cashbook
        notes = []
        prior_clearances = 0
        
        # We need to evaluate all items <= per
        for check_per in all_periods:
            if check_per > per:
                break
                
            # Cashbook items <= per
            for r in cb_by_period.get(check_per, []):
                match = cb_matches.get(r.row_index)
                if not match or not match.clearing_period or match.clearing_period > per:
                    out_cb += r.total
                elif match.clearing_period == per and match.origin_period and match.origin_period < per:
                    prior_clearances += 1
                    
            # Bank items <= per
            for ln in bank_by_period.get(check_per, []):
                match = bank_matches.get(ln.row_index)
                if not match or not match.origin_period or match.origin_period > per:
                    # Bank-only items: fees, charges etc. not matched to cashbook
                    if ln.row_index in match_result.unmatched_bank:
                        out_bank += ln.amount
        
        adj_bank = quantize(cumulative_bank + out_cb - out_bank)
        diff = quantize(adj_bank - cumulative_cb)
        
        # TEMPORARY RULE: Sign-off status is currently proxied by transaction aging/staleness.
        # Long term, sign-off status should be driven by an explicit human approval action in
        # the database rather than by the age of an item alone.
        # As a temporary rule, if a month contains any outstanding cashbook items that remain
        # unmatched at year-end and are older than settings.match.stale_outstanding_days (60 days),
        # the month status remains "NOT SIGNED OFF".
        has_stale_unmatched = False
        limit = settings.match.stale_outstanding_days
        
        # Determine reporting year-end dynamically based on available data
        all_dates = [r.date for r in cb_rows if r.date is not None]
        max_date = max(all_dates) if all_dates else date.today()
        as_of = date(max_date.year, 12, 31)
        
        for r in cb_by_period.get(per, []):
            if r.row_index in match_result.unmatched_cashbook:
                if r.date and (as_of - r.date).days > limit:
                    has_stale_unmatched = True
                    break

        # WHETHER A MONTH RECONCILES AND WHETHER ANYONE HAS SIGNED IT OFF ARE
        # TWO DIFFERENT FACTS, and conflating them made this report useless.
        #
        # Previously any month holding an unmatched cashbook item older than the
        # staleness window was forced to "NOT SIGNED OFF" — regardless of
        # whether its arithmetic tied. Over a full year, with items legitimately
        # outstanding at the December cut-off, that condition is true almost
        # everywhere, so EVERY month reported as not signed off. Readers took
        # "0 of 13 months tie" as a finding about their books. It was a finding
        # about this function.
        #
        # So: `status` now reports only what the arithmetic proves. Staleness is
        # real and still surfaced — as a note on the month, where a reviewer can
        # weigh it — but it no longer overrides a tie that genuinely holds.
        if abs(diff) > tolerance:
            status = "NOT RECONCILED"
        elif prior_clearances > 0:
            status = "RECONCILED WITH PRIOR CLEARANCES"
        else:
            status = "RECONCILED"

        if has_stale_unmatched:
            notes.append(
                "holds unmatched items older than "
                f"{limit} days — reconciles arithmetically, but the ageing "
                "should be reviewed before sign-off")

        legacy_diff = quantize(b_net - c_net)
        running = quantize(running + legacy_diff)

        rep.months.append(MonthTie(
            period=per,
            bank_in=b_in, bank_out=b_out, bank_net=b_net,
            cashbook_in=c_in, cashbook_out=c_out, cashbook_net=c_net,
            bank_closing=cumulative_bank, cashbook_closing=cumulative_cb,
            outstanding_cashbook=out_cb, outstanding_bank=out_bank,
            adjusted_bank=adj_bank,
            difference=diff, cumulative_difference=running,
            status=status, prior_clearances=prior_clearances,
            notes=notes,
        ))

    # ---- totals + the reconciliation identity ----
    rep.total_bank_net = quantize(sum((m.bank_net for m in rep.months), _ZERO))
    rep.total_cashbook_net = quantize(sum((m.cashbook_net for m in rep.months), _ZERO))
    rep.total_difference = quantize(rep.total_bank_net - rep.total_cashbook_net)
    rep.cashbook_closing = quantize(rep.cashbook_opening + rep.total_cashbook_net)
    if rep.closing_is_computed:
        rep.bank_closing = quantize(rep.bank_opening + rep.total_bank_net)
    rep.opening_difference = quantize(rep.bank_opening - rep.cashbook_opening)
    rep.closing_difference = quantize(rep.bank_closing - rep.cashbook_closing)

    # the proof: opening gap + every month's movement gap == closing gap.
    # if this holds, no naira is lost — the whole difference is accounted for.
    rep.consistent = (
        quantize(rep.opening_difference + rep.total_difference)
        == rep.closing_difference)

    # The gap breakdown (categorising the gap by judgement) has moved to the
    # variance-first engine, which explains the gap with evidence rather than
    # keyword categories. The tie-out keeps only the arithmetic balance proof.
    rep.gap_breakdown = []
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
        L.append(f"  --- {m.period} ---")
        L.append(f"  Bank Closing: {m.bank_closing}")
        if m.outstanding_cashbook:
            L.append(f"  + Outstanding Cashbook Items: {m.outstanding_cashbook}")
        if m.outstanding_bank:
            L.append(f"  - Outstanding Bank Items: {m.outstanding_bank}")
        L.append(f"  = Adjusted Bank: {m.adjusted_bank}")
        L.append(f"  Cashbook Closing: {m.cashbook_closing}")
        L.append(f"  Difference: {m.difference}")
        L.append(f"  Status: {m.status}")
        for note in m.notes:
            L.append(f"    * Note: {note}")
        L.append("")
        
    L += ["",
          f"  Arithmetic consistent (opening diff + movements = closing diff): "
          f"{rep.consistent}",
          f"  Months needing review (NOT RECONCILED): {rep.months_to_review}"]

    if rep.gap_breakdown:
        L += ["",
              "=" * 72,
              "YEAR-END GAP COMPOSITION BREAKDOWN (Auditor Traceability)",
              "Convention: Bank minus Cashbook (GAP_CONVENTION_BANK_MINUS_CASHBOOK)",
              "=" * 72]
        L.append(f"  {'Category / Explanation':52} {'Cnt':>5} {'Net Amount':>14} {'Gap Impact':>14}")
        L.append("-" * 90)
        tot_impact = Decimal("0")
        for item in rep.gap_breakdown:
            tot_impact += item.impact_on_gap
            L.append(f"  {item.category:52} {item.item_count:5d} {item.amount:14.2f} {item.impact_on_gap:14.2f}")
        L.append("-" * 90)
        L.append(f"  {'TOTAL EXPLAINED GAP':52} {'':>5} {'':>14} {tot_impact:14.2f}")
        L.append(f"  {'STATED CLOSING GAP (Bank - Books)':52} {'':>5} {'':>14} {rep.closing_difference:14.2f}")

    for note in rep.redated:
        L.append(f"  DATE CORRECTED: {note}")
    L.append("=" * 72)
    return "\n".join(L)

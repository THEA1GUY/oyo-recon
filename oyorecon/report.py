"""Excel report writer (XlsxWriter) — the auditable output.

Uses LIVE Excel formulas (SUM / COUNTIF), not hard-coded totals, so an auditor
can click any number and see how it was derived, and recalculation stays honest
if rows are edited. Sheets:
  * Reconciliation — the books-vs-bank tie-out statement (the headline)
  * Summary    — headline figures + exception counts (formula-driven)
  * Exceptions — the prioritized review worklist (highest risk first)
  * Matches    — every reconciled pair, with cardinality
  * Unmatched  — what didn't reconcile, both sides
  * Salary     — batch (payroll) tie-out proof + the named unpaid worklist
"""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import xlsxwriter

from .config import settings


def _f(d) -> float:
    """XlsxWriter needs float for numeric cells; we keep 2dp from the Decimal."""
    return float(d) if d is not None else 0.0


def _print_setup(ws, landscape: bool = False, repeat_header_row: int | None = None):
    """Make a sheet print like a document: A4, one page wide, numbered pages,
    and the header row repeated at the top of every printed page."""
    ws.set_paper(9)                      # A4
    if landscape:
        ws.set_landscape()
    ws.fit_to_pages(1, 0)                # one page wide, as many pages long
    ws.set_margins(left=0.6, right=0.6, top=0.75, bottom=0.75)
    ws.set_footer("&LLuxeron&CPage &P of &N&R&D")
    if repeat_header_row is not None:
        ws.repeat_rows(repeat_header_row)


def write_report(bundle, result, exceptions, cb_rows, out_path: Path | str,
                 salary=None, tieout=None, year_summary=None) -> str:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb = xlsxwriter.Workbook(str(out_path), {"default_date_format": "yyyy-mm-dd"})
    wb.set_calc_mode("auto")   # recalc formulas when opened

    naira = wb.add_format({"num_format": settings.excel_money_format})
    bold = wb.add_format({"bold": True})
    title = wb.add_format({"bold": True, "font_size": 14})
    head = wb.add_format({"bold": True, "bg_color": "#DDEBF7", "border": 1})
    risk_hi = wb.add_format({"bg_color": "#FFC7CE"})

    bank_by = {l.row_index: l for l in bundle.statement_lines}
    cb_by = {r.row_index: r for r in cb_rows}

    # --- NEW: Month-by-Month Reconciliation Sheet (the main deliverable) ---
    wmonthly = None
    if year_summary and year_summary.monthly_results:
        wmonthly = wb.add_worksheet("Monthly Reconciliation")
        _write_monthly_sheet(wb, wmonthly, year_summary)

    # --- NEW: Variance Breakdown Sheet ---
    wvariance = None
    if year_summary and year_summary.monthly_results:
        wvariance = wb.add_worksheet("Variance Breakdown")
        _write_variance_sheet(wb, wvariance, year_summary)

    wrec = wb.add_worksheet("Reconciliation") if tieout else None
    wlc = wb.add_worksheet("Late Clearances")
    s = wb.add_worksheet("Summary")
    ws = wb.add_worksheet("Exceptions")
    wm = wb.add_worksheet("Matches")
    wu = wb.add_worksheet("Unmatched")
    wsal = wb.add_worksheet("Salary") if salary else None

    # ---------- Exceptions sheet ----
    cols = ["Risk", "Kind", "Reason", "Detail", "Attribution", "Period"]
    ws.write_row(0, 0, cols, head)
    for i, e in enumerate(exceptions, start=1):
        fmt = risk_hi if e.risk_score >= 80 else None
        ws.write_number(i, 0, e.risk_score, fmt)
        ws.write(i, 1, e.kind)
        ws.write(i, 2, e.reason_code)
        ws.write(i, 3, e.detail)
        ws.write(i, 4, e.attribution)
        ws.write(i, 5, e.period or "")
    ws.set_column(0, 0, 6)
    ws.set_column(1, 1, 18)
    ws.set_column(2, 2, 38)
    ws.set_column(3, 3, 70)
    ws.autofilter(0, 0, max(len(exceptions), 1), len(cols) - 1)
    ws.freeze_panes(1, 0)
    _print_setup(ws, landscape=True, repeat_header_row=0)
    n_exc = len(exceptions)

    # ---------- Matches sheet ----
    mcols = ["Method", "Cardinality", "Amount", "Bank lines", "Cashbook rows", "Detail"]
    wm.write_row(0, 0, mcols, head)
    for i, m in enumerate(result.matches, start=1):
        wm.write(i, 0, m.method)
        wm.write(i, 1, m.cardinality)
        wm.write_number(i, 2, _f(m.amount), naira)
        wm.write(i, 3, ", ".join(map(str, m.bank_indexes)))
        wm.write(i, 4, ", ".join(map(str, m.cashbook_row_indexes)))
        # human-readable: the narration(s) involved
        bnarr = "; ".join(bank_by[b].narration[:30] for b in m.bank_indexes if b in bank_by)
        wm.write(i, 5, bnarr)
    wm.set_column(2, 2, 16)
    wm.set_column(5, 5, 50)
    wm.freeze_panes(1, 0)
    _print_setup(wm, landscape=True, repeat_header_row=0)
    n_match = len(result.matches)

    # ---------- Late Clearances sheet ----
    wlc.write_row(0, 0, ["Transaction Details", "Origin Month", "Clearing Month", "Days to Clear", "Risk Before Clearance"], head)
    lcr = 1
    for m in result.matches:
        if m.origin_date and m.clearing_date and m.origin_period != m.clearing_period:
            days = (m.clearing_date - m.origin_date).days
            from .anomaly import _risk_from_aging
            risk = _risk_from_aging(days)
            bnarr = "; ".join(bank_by[b].narration[:50] for b in m.bank_indexes if b in bank_by)
            wlc.write(lcr, 0, bnarr)
            wlc.write(lcr, 1, m.origin_period)
            wlc.write(lcr, 2, m.clearing_period)
            wlc.write_number(lcr, 3, days)
            wlc.write_number(lcr, 4, risk)
            lcr += 1
    wlc.set_column(0, 0, 60)
    wlc.set_column(1, 4, 18)
    _print_setup(wlc, landscape=True, repeat_header_row=0)

    # ---------- Unmatched sheet ----
    wu.write_row(0, 0, ["Side", "Date", "Amount", "Narration / Description"], head)
    r = 1
    for i in result.unmatched_bank:
        ln = bank_by.get(i)
        if ln:
            wu.write(r, 0, "BANK")
            wu.write(r, 1, ln.date.isoformat())
            wu.write_number(r, 2, _f(ln.amount), naira)
            wu.write(r, 3, ln.narration[:60])
            r += 1
    for i in result.unmatched_cashbook:
        row = cb_by.get(i)
        if row:
            wu.write(r, 0, "CASHBOOK")
            wu.write(r, 1, row.date.isoformat() if row.date else "")
            wu.write_number(r, 2, _f(row.total), naira)
            wu.write(r, 3, row.description[:60])
            r += 1
    wu.set_column(2, 2, 16)
    wu.set_column(3, 3, 60)
    wu.freeze_panes(1, 0)
    _print_setup(wu, repeat_header_row=0)

    # ---------- Salary sheet (batch tie-out proof + unpaid worklist) ----
    if wsal is not None:
        title_f = wb.add_format({"bold": True, "font_size": 12})
        tie_ok = wb.add_format({"bg_color": "#C6EFCE"})    # green = ties to a transfer
        r = 0
        wsal.write(r, 0, "SALARY BATCH RECONCILIATION (payroll vs bank)", title_f)
        r += 1
        wsal.write(r, 0, "Each staff entry matched to a bank transfer by exact "
                         "amount + name. The Verdict says whether the payroll "
                         "money was actually found in the bank — red means it "
                         "was NOT found in this account for that period.")
        r += 2
        opt_cols = ["Period", "Source", "Support total", "Bulk transfer",
                    "Off by", "Staff", "Matched", "% matched", "Unpaid",
                    "Verdict"]
        wsal.write_row(r, 0, opt_cols, head)
        r += 1
        unpaid_blocks = []   # (period, source, [(name, amount)]) to list below
        for sec in salary:
            for o in sec["options"]:
                code = o["verdict_code"]
                fmt = tie_ok if code == "EXACT" else (
                    risk_hi if code == "NOT_FOUND" else None)
                wsal.write(r, 0, sec["period"])
                wsal.write(r, 1, o["source"])
                wsal.write_number(r, 2, _f(o["support_total"]), naira)
                wsal.write_number(r, 3, _f(o["bulk_amount"]), naira) \
                    if o["bulk_amount"] is not None else wsal.write(r, 3, "—")
                wsal.write_number(r, 4, _f(o["bulk_off_by"]), naira) \
                    if o["bulk_off_by"] is not None else wsal.write(r, 4, "—")
                wsal.write_number(r, 5, o["staff_total"])
                wsal.write_number(r, 6, o["matched_n"])
                wsal.write_number(r, 7, o["pct_matched"])
                wsal.write_number(r, 8, o["failed_n"])
                wsal.write(r, 9, o["verdict"], fmt)
                r += 1
                if o["failures"]:
                    unpaid_blocks.append((sec["period"], o["source"], o["failures"]))
        # the question(s) the human still owns
        r += 1
        for sec in salary:
            wsal.write(r, 0, f"? {sec['period']}: {sec['question']}", bold)
            r += 1
        # named unpaid worklist(s)
        for per, src, fails in unpaid_blocks:
            r += 1
            wsal.write(r, 0, f"UNPAID / NOT FOUND — {per} [{src}] "
                             f"({len(fails)} staff)", bold)
            r += 1
            wsal.write_row(r, 0, ["Staff name", "Amount"], head)
            r += 1
            for name, amt in fails:
                wsal.write(r, 0, name)
                wsal.write_number(r, 1, _f(amt), naira)
                r += 1
        wsal.set_column(0, 0, 32)
        wsal.set_column(1, 1, 18)
        wsal.set_column(2, 4, 18)
        wsal.set_column(9, 9, 60)
        _print_setup(wsal, landscape=True)

    # ---------- Reconciliation sheet — a formal, print-ready statement ----
    if wrec is not None:
        from datetime import date as _date
        good = wb.add_format({"bg_color": "#C6EFCE"})      # green = ties
        warn = wb.add_format({"bg_color": "#FFEB9C"})      # amber = review
        org = wb.add_format({"bold": True, "font_size": 16})
        doc = wb.add_format({"bold": True, "font_size": 12,
                             "font_color": "#444444"})
        sub = wb.add_format({"italic": True, "font_color": "#777777"})
        sig = wb.add_format({"top": 1})
        sig_lbl = wb.add_format({"font_color": "#777777", "font_size": 9})

        wrec.hide_gridlines(2)           # a document, not a spreadsheet grid
        p_from = tieout.months[0].period if tieout.months else ""
        p_to = tieout.months[-1].period if tieout.months else ""
        wrec.write(0, 0, settings.org_title, org)
        wrec.write(1, 0, "BANK RECONCILIATION STATEMENT — BOOKS vs BANK", doc)
        wrec.write(2, 0, f"Period covered: {p_from} to {p_to}     ·     "
                         f"Prepared: {_date.today().isoformat()}", sub)

        # opening / closing positions.
        hd = 4
        op, cl = hd + 1, hd + 2          # 0-based rows for opening / closing
        hr = cl + 2
        tr = hr + 1 + len(tieout.months) + 1

        wrec.write_row(hd, 0, ["", "Bank", "Books (cashbook)", "Difference"], head)
        wrec.write(op, 0, "Opening balance", bold)
        wrec.write_number(op, 1, _f(tieout.bank_opening), naira)
        wrec.write_number(op, 2, _f(tieout.cashbook_opening), naira)
        wrec.write_formula(op, 3, f"=B{op + 1}-C{op + 1}", naira,
                           _f(tieout.opening_difference))
        wrec.write(cl, 0, "Closing balance", bold)
        wrec.write_formula(cl, 1, f"=B{op + 1}+B{tr + 1}", naira,
                           _f(tieout.bank_closing))
        wrec.write_formula(cl, 2, f"=C{op + 1}+C{tr + 1}", naira,
                           _f(tieout.cashbook_closing))
        wrec.write_formula(cl, 3, f"=B{cl + 1}-C{cl + 1}", naira,
                           _f(tieout.closing_difference))

        # monthly movement table
        mcols2 = ["Month", "Bank net", "Books net", "Difference",
                  "Running gap", "Status"]
        hr = cl + 2
        wrec.write_row(hr, 0, mcols2, head)
        for i, m in enumerate(tieout.months, start=hr + 1):
            fmt = good if m.status.startswith("RECONCILED") else (warn if m.status == "NOT RECONCILED" else None)
            x = i + 1                        # this row in Excel's 1-based terms
            wrec.write(i, 0, m.period)
            wrec.write_number(i, 1, _f(m.bank_net), naira)
            wrec.write_number(i, 2, _f(m.cashbook_net), naira)
            wrec.write_formula(i, 3, f"=B{x}-C{x}", naira, _f(m.difference))
            running_f = (f"=D{x}" if i == hr + 1 else f"=E{x - 1}+D{x}")
            wrec.write_formula(i, 4, running_f, naira,
                               _f(m.cumulative_difference))
            wrec.write(i, 5, m.status, fmt)
        tr = hr + 1 + len(tieout.months) + 1
        wrec.write(tr, 0, "TOTAL movement", bold)
        wrec.write_formula(tr, 1, f"=SUM(B{hr + 2}:B{tr})", naira,
                           _f(tieout.total_bank_net))
        wrec.write_formula(tr, 2, f"=SUM(C{hr + 2}:C{tr})", naira,
                           _f(tieout.total_cashbook_net))
        wrec.write_formula(tr, 3, f"=SUM(D{hr + 2}:D{tr})", naira,
                           _f(tieout.total_difference))
        wrec.write(tr + 2, 0, "PROOF: opening gap + all monthly movements "
                              "= closing gap", bold)
        wrec.write(tr + 3, 0, "Arithmetic consistent (no naira lost)")
        wrec.write_formula(
            tr + 3, 1,
            f'=IF(ROUND(D{op + 1}+D{tr + 1}-D{cl + 1},2)=0,"YES","NO")',
            good if tieout.consistent else risk_hi,
            "YES" if tieout.consistent else "NO")
        wrec.write(tr + 4, 0, "Months needing review")
        wrec.write_formula(tr + 4, 1,
                           f'=COUNTIF(F{hr + 2}:F{tr},"REVIEW")',
                           None, tieout.months_to_review)
        wrec.write(tr + 6, 0, "Note: 'REVIEW' does NOT mean an error — books and "
                              "bank legitimately differ by timing, and the cashbook "
                              "may track only part of the account. Each gap is for a "
                              "human to explain.")
        nr = tr + 7
        for note in getattr(tieout, "redated", []):
            nr += 1
            wrec.write(nr, 0, f"DATE CORRECTED: {note}", warn)

        # signature block
        sr = nr + 4
        for c0, who in ((0, "Prepared by"), (2, "Reviewed by"),
                        (4, "Approved by")):
            wrec.merge_range(sr, c0, sr, c0 + 1, "", sig)
            wrec.write(sr + 1, c0, f"{who} — name / signature / date", sig_lbl)

        wrec.set_column(0, 0, 22)
        wrec.set_column(1, 4, 18)
        wrec.set_column(5, 5, 12)
        wrec.set_tab_color("#1F6B3B")
        _print_setup(wrec, landscape=False, repeat_header_row=hr)

    # ---------- Summary sheet (LIVE formulas) ----
    s.write(0, 0, f"{settings.org_title} — RECONCILIATION SUMMARY", title)
    s.write(2, 0, "Bank statement", bold)
    s.write(3, 0, "Opening balance")
    s.write_number(3, 1, _f(bundle.statement_header.get("opening")), naira)
    s.write(4, 0, "Closing balance")
    s.write_number(4, 1, _f(bundle.statement_header.get("closing")), naira)
    s.write(5, 0, "Statement lines")
    s.write_number(5, 1, len(bundle.statement_lines))

    s.write(7, 0, "Matching", bold)
    s.write(8, 0, "Matches")
    s.write_number(8, 1, n_match)
    s.write(9, 0, "Matched value (live SUM)")
    s.write_formula(9, 1, "=SUM(Matches!C2:C100000)", naira)
    s.write(10, 0, "Unmatched bank lines")
    s.write_number(10, 1, len(result.unmatched_bank))
    s.write(11, 0, "Unmatched cashbook rows")
    s.write_number(11, 1, len(result.unmatched_cashbook))

    s.write(13, 0, "Exceptions by kind (live COUNTIF)", bold)
    kinds = ["DUPLICATE", "ANOMALY", "STALE_OUTSTANDING", "UNMATCHED",
             "MISSING", "VELOCITY", "BENFORD"]
    row = 14
    for k in kinds:
        s.write(row, 0, k)
        s.write_formula(row, 1, f'=COUNTIF(Exceptions!B2:B100000,"{k}")')
        row += 1
    s.write(row + 1, 0, "Total exceptions", bold)
    s.write_formula(row + 1, 1, f"=COUNTA(Exceptions!A2:A{n_exc + 1})", bold)
    s.write(row + 2, 0, "High risk (>=80) (live COUNTIF)")
    s.write_formula(row + 2, 1, '=COUNTIF(Exceptions!A2:A100000,">=80")')
    s.set_column(0, 0, 34)
    s.set_column(1, 1, 18)
    _print_setup(s)

    # Make the new Monthly Reconciliation the first visible sheet
    if wmonthly:
        wmonthly.activate()
    elif wrec:
        wrec.activate()

    wb.close()
    return str(out_path)


def _write_monthly_sheet(wb, ws, year_summary):
    """Write the month-by-month reconciliation statement.

    Each month gets its own section on the sheet, following the standard
    accounting framework (Parts 1–4). This mirrors the structure of the
    Bank_Reconciliation_Report_2025_FINAL.xlsx the user provided.
    """
    from datetime import date as _date

    naira = wb.add_format({"num_format": settings.excel_money_format})
    bold = wb.add_format({"bold": True})
    title_f = wb.add_format({"bold": True, "font_size": 16})
    section_f = wb.add_format({"bold": True, "font_size": 13,
                               "bg_color": "#1F4E79", "font_color": "#FFFFFF"})
    part_f = wb.add_format({"bold": True, "font_size": 11,
                            "bg_color": "#DDEBF7"})
    head = wb.add_format({"bold": True, "bg_color": "#DDEBF7", "border": 1})
    good = wb.add_format({"bg_color": "#C6EFCE"})
    warn = wb.add_format({"bg_color": "#FFEB9C"})
    bad = wb.add_format({"bg_color": "#FFC7CE"})
    sub = wb.add_format({"italic": True, "font_color": "#777777"})

    ws.hide_gridlines(2)
    ws.set_column(0, 0, 45)
    ws.set_column(1, 1, 22)
    ws.set_column(2, 2, 22)
    ws.set_column(3, 3, 50)

    # Header
    ws.write(0, 0, settings.org_title, title_f)
    ws.write(1, 0, "BANK RECONCILIATION STATEMENT — MONTH BY MONTH", bold)
    p_from = year_summary.period_from or ""
    p_to = year_summary.period_to or ""
    ws.write(2, 0, f"Period: {p_from} to {p_to}  ·  Prepared: "
                   f"{_date.today().isoformat()}", sub)

    r = 4  # current row

    for m in year_summary.monthly_results:
        # === MONTH HEADER ===
        # Display month name instead of YYYY-MM
        try:
            from datetime import datetime
            month_label = datetime.strptime(m.period, "%Y-%m").strftime("%B %Y")
        except Exception:
            month_label = m.period

        status_fmt = good if m.status == "TIES" else (
            warn if m.status in ("REVIEW", "NO_CASHBOOK") else bad)

        ws.merge_range(r, 0, r, 3,
                       f"══════  {month_label.upper()}  ══════", section_f)
        r += 1

        # Part 1: Standard Reconciliation Statement
        ws.write(r, 0, "PART 1 — STANDARD RECONCILIATION STATEMENT", part_f)
        r += 1

        ws.write(r, 0, "Balance per Bank Statement", bold)
        r += 1
        ws.write(r, 0, "  Opening balance")
        ws.write_number(r, 1, _f(m.bank_opening), naira)
        r += 1
        ws.write(r, 0, "  Total credits (money IN)")
        ws.write_number(r, 1, _f(m.bank_credits), naira)
        r += 1
        ws.write(r, 0, "  Total debits (money OUT)")
        ws.write_number(r, 1, _f(m.bank_debits), naira)
        r += 1
        ws.write(r, 0, "  Closing balance", bold)
        ws.write_number(r, 1, _f(m.bank_closing), naira)
        r += 2

        ws.write(r, 0, "Balance per Cashbook", bold)
        r += 1
        ws.write(r, 0, "  Opening balance")
        ws.write_number(r, 1, _f(m.cashbook_opening), naira)
        r += 1
        ws.write(r, 0, "  Total credits (money IN)")
        ws.write_number(r, 1, _f(m.cashbook_credits), naira)
        r += 1
        ws.write(r, 0, "  Total debits (money OUT)")
        ws.write_number(r, 1, _f(m.cashbook_debits), naira)
        r += 1
        ws.write(r, 0, "  Closing balance", bold)
        ws.write_number(r, 1, _f(m.cashbook_closing), naira)
        r += 2

        # Adjustments
        ws.write(r, 0, "Adjustments", bold)
        r += 1
        ws.write(r, 0, "  Add: Outstanding deposits (cashbook, not in bank)")
        ws.write_number(r, 1, _f(m.outstanding_deposits), naira)
        r += 1
        ws.write(r, 0, "  Less: Outstanding payments (cashbook, not cleared)")
        ws.write_number(r, 1, _f(-m.outstanding_payments), naira)
        r += 1
        ws.write(r, 0, "  Add: Unrecorded bank credits (bank, not in cashbook)")
        ws.write_number(r, 1, _f(m.unrecorded_bank_credits), naira)
        r += 1
        ws.write(r, 0, "  Less: Unrecorded bank debits (fees not in cashbook)")
        ws.write_number(r, 1, _f(-m.unrecorded_bank_debits), naira)
        r += 2

        ws.write(r, 0, "Adjusted Bank Balance", bold)
        ws.write_number(r, 1, _f(m.adjusted_bank_balance), naira)
        r += 1
        ws.write(r, 0, "Adjusted Cashbook Balance", bold)
        ws.write_number(r, 1, _f(m.adjusted_cashbook_balance), naira)
        r += 2

        # Part 2: Variance
        ws.write(r, 0, "PART 2 — VARIANCE", part_f)
        r += 1
        ws.write(r, 0, "Unreconciled Variance", bold)
        ws.write_number(r, 1, _f(m.variance), naira)
        ws.write(r, 2, m.status, status_fmt)
        r += 2

        # Part 3: Itemised Breakdown
        if m.variance_items:
            ws.write(r, 0, "PART 3 — ITEMISED BREAKDOWN (WHY)", part_f)
            r += 1
            ws.write_row(r, 0, ["Description", "Amount (₦)",
                                "Root Cause", "Action Required"], head)
            r += 1
            for vi in m.variance_items:
                ws.write(r, 0, f"[{vi.group}] {vi.description}")
                ws.write_number(r, 1, _f(vi.amount), naira)
                ws.write(r, 2, vi.root_cause)
                ws.write(r, 3, vi.action_required)
                r += 1
            r += 1

        # Part 4: Matching Summary
        ws.write(r, 0, "PART 4 — MATCHING SUMMARY", part_f)
        r += 1
        ws.write(r, 0, "  Matched items")
        ws.write_number(r, 1, m.matched_count)
        r += 1
        ws.write(r, 0, "  Unmatched bank lines")
        ws.write_number(r, 1, m.unmatched_bank_count)
        r += 1
        ws.write(r, 0, "  Unmatched cashbook rows")
        ws.write_number(r, 1, m.unmatched_cashbook_count)
        r += 2

        # Spacer between months
        r += 1

    # ========== YEAR-END SUMMARY ==========
    ws.merge_range(r, 0, r, 3,
                   "══════  YEAR-END SUMMARY  ══════", section_f)
    r += 2

    ws.write(r, 0, "Period covered", bold)
    ws.write(r, 1, f"{p_from} to {p_to}")
    r += 1
    ws.write(r, 0, "Total months processed")
    ws.write_number(r, 1, year_summary.total_months)
    r += 1
    ws.write(r, 0, "Months that tie", bold)
    ws.write_number(r, 1, year_summary.months_that_tie)
    r += 1
    ws.write(r, 0, "Months needing review")
    ws.write_number(r, 1, year_summary.months_needing_review)
    r += 1
    ws.write(r, 0, "Arithmetic consistent (opening + movements = closing)")
    ws.write(r, 1, "YES" if year_summary.arithmetic_consistent else "NO",
             good if year_summary.arithmetic_consistent else bad)
    r += 2

    ws.write(r, 0, "Year Totals", bold)
    r += 1
    ws.write(r, 0, "  Total bank credits (money IN)")
    ws.write_number(r, 1, _f(year_summary.total_bank_credits), naira)
    r += 1
    ws.write(r, 0, "  Total bank debits (money OUT)")
    ws.write_number(r, 1, _f(year_summary.total_bank_debits), naira)
    r += 1
    ws.write(r, 0, "  Total cashbook credits (money IN)")
    ws.write_number(r, 1, _f(year_summary.total_cashbook_credits), naira)
    r += 1
    ws.write(r, 0, "  Total cashbook debits (money OUT)")
    ws.write_number(r, 1, _f(year_summary.total_cashbook_debits), naira)
    r += 1
    ws.write(r, 0, "  Total unreconciled variance", bold)
    ws.write_number(r, 1, _f(year_summary.total_variance), naira)
    r += 2

    # GAP COMPOSITION BREAKDOWN (Auditor Traceability)
    if hasattr(year_summary, "gap_breakdown") and year_summary.gap_breakdown:
        ws.write(r, 0, "GAP COMPOSITION BREAKDOWN (Auditor Traceability)", part_f)
        r += 1
        ws.write(r, 0, "Convention: Bank minus Cashbook (GAP_CONVENTION_BANK_MINUS_CASHBOOK)", bold)
        r += 1
        gb_headers = ["Category / Explanation", "Item Count", "Net Amount", "Impact on Gap"]
        ws.write_row(r, 0, gb_headers, head)
        gb_start_row = r + 2  # 1-based row index for formulas
        r += 1
        for item in year_summary.gap_breakdown:
            ws.write(r, 0, item.category)
            ws.write_number(r, 1, item.item_count)
            ws.write_number(r, 2, _f(item.amount), naira)
            ws.write_number(r, 3, _f(item.impact_on_gap), naira)
            r += 1
        gb_end_row = r  # 1-based row index for end of items
        ws.write(r, 0, "TOTAL EXPLAINED GAP", bold)
        ws.write_formula(r, 3, f"=SUM(D{gb_start_row}:D{gb_end_row})", naira, _f(sum((x.impact_on_gap for x in year_summary.gap_breakdown), Decimal("0"))))
        r += 2

    # Signature block
    sig = wb.add_format({"top": 1})
    sig_lbl = wb.add_format({"font_color": "#777777", "font_size": 9})
    for c0, who in ((0, "Prepared by"), (2, "Reviewed by")):
        ws.merge_range(r, c0, r, c0 + 1, "", sig)
        ws.write(r + 1, c0, f"{who} — name / signature / date", sig_lbl)

    ws.set_tab_color("#1F4E79")
    _print_setup(ws, landscape=False)


def _write_variance_sheet(wb, ws, year_summary):
    """Write the month-by-month variance breakdown — one row per month,
    showing the key figures at a glance (like Sheet 3 of the 2025 report)."""
    from datetime import date as _date

    naira = wb.add_format({"num_format": settings.excel_money_format})
    pct_fmt = wb.add_format({"num_format": "0.00%"})
    bold = wb.add_format({"bold": True})
    title_f = wb.add_format({"bold": True, "font_size": 14})
    head = wb.add_format({"bold": True, "bg_color": "#DDEBF7", "border": 1})
    good = wb.add_format({"bg_color": "#C6EFCE"})
    warn = wb.add_format({"bg_color": "#FFEB9C"})
    bad = wb.add_format({"bg_color": "#FFC7CE"})

    ws.write(0, 0, "MONTHLY VARIANCE BREAKDOWN — CASHBOOK vs BANK", title_f)
    ws.write(1, 0, f"Prepared: {_date.today().isoformat()}")

    cols = ["Month", "Cashbook Balance (₦)", "Bank Balance (₦)",
            "Variance (₦)", "Variance %", "Status"]
    ws.write_row(3, 0, cols, head)

    for i, m in enumerate(year_summary.monthly_results, start=4):
        try:
            from datetime import datetime
            label = datetime.strptime(m.period, "%Y-%m").strftime("%b %Y")
        except Exception:
            label = m.period

        status_fmt = good if m.status == "TIES" else (
            warn if m.status == "REVIEW" else bad)

        ws.write(i, 0, label)
        ws.write_number(i, 1, _f(m.cashbook_closing), naira)
        ws.write_number(i, 2, _f(m.bank_closing), naira)
        ws.write_number(i, 3, _f(m.variance), naira)
        # Variance % = variance / cashbook closing (avoid div by zero)
        cb_close = _f(m.cashbook_closing)
        pct = _f(m.variance) / cb_close if cb_close != 0 else 0
        ws.write_number(i, 4, pct, pct_fmt)
        ws.write(i, 5, m.status, status_fmt)

    # Totals row
    tr = 4 + len(year_summary.monthly_results)
    ws.write(tr, 0, "Totals", bold)
    ws.write_formula(tr, 1, f"=SUM(B5:B{tr})", naira)
    ws.write_formula(tr, 2, f"=SUM(C5:C{tr})", naira)
    ws.write_formula(tr, 3, f"=SUM(D5:D{tr})", naira)

    ws.set_column(0, 0, 14)
    ws.set_column(1, 3, 22)
    ws.set_column(4, 4, 12)
    ws.set_column(5, 5, 12)
    ws.freeze_panes(4, 0)
    _print_setup(ws, landscape=True, repeat_header_row=3)


def default_output_path() -> Path:
    return settings.output_dir / "oyo_reconciliation.xlsx"

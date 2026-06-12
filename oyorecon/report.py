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
    ws.set_footer("&LOYO Recon&CPage &P of &N&R&D")
    if repeat_header_row is not None:
        ws.repeat_rows(repeat_header_row)


def write_report(bundle, result, exceptions, cb_rows, out_path: Path | str,
                 salary=None, tieout=None) -> str:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb = xlsxwriter.Workbook(str(out_path), {"default_date_format": "yyyy-mm-dd"})
    wb.set_calc_mode("auto")   # recalc formulas when opened

    naira = wb.add_format({"num_format": "[$₦-409]#,##0.00"})
    bold = wb.add_format({"bold": True})
    title = wb.add_format({"bold": True, "font_size": 14})
    head = wb.add_format({"bold": True, "bg_color": "#DDEBF7", "border": 1})
    risk_hi = wb.add_format({"bg_color": "#FFC7CE"})

    bank_by = {l.row_index: l for l in bundle.statement_lines}
    cb_by = {r.row_index: r for r in cb_rows}

    # Create sheets up front so they appear in this order. The Reconciliation
    # statement is the headline, so it's leftmost (opens first).
    wrec = wb.add_worksheet("Reconciliation") if tieout else None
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
        wrec.write(0, 0, "OYO STATE INTERNAL REVENUE SERVICE", org)
        wrec.write(1, 0, "BANK RECONCILIATION STATEMENT — BOOKS vs BANK", doc)
        wrec.write(2, 0, f"Period covered: {p_from} to {p_to}     ·     "
                         f"Prepared: {_date.today().isoformat()}", sub)

        # opening / closing positions.
        # Live formulas throughout (with cached values for viewers that don't
        # recalc): an auditor can click any difference / gap / proof cell and
        # see exactly which cells it is derived from.
        hd = 4
        op, cl = hd + 1, hd + 2          # 0-based rows for opening / closing
        wrec.write_row(hd, 0, ["", "Bank", "Books (cashbook)", "Difference"], head)
        wrec.write(op, 0, "Opening balance", bold)
        wrec.write_number(op, 1, _f(tieout.bank_opening), naira)
        wrec.write_number(op, 2, _f(tieout.cashbook_opening), naira)
        wrec.write_formula(op, 3, f"=B{op + 1}-C{op + 1}", naira,
                           _f(tieout.opening_difference))
        wrec.write(cl, 0, "Closing balance", bold)
        wrec.write_number(cl, 1, _f(tieout.bank_closing), naira)
        wrec.write_number(cl, 2, _f(tieout.cashbook_closing), naira)
        wrec.write_formula(cl, 3, f"=B{cl + 1}-C{cl + 1}", naira,
                           _f(tieout.closing_difference))

        # monthly movement table
        mcols2 = ["Month", "Bank net", "Books net", "Difference",
                  "Running gap", "Status"]
        hr = cl + 2
        wrec.write_row(hr, 0, mcols2, head)
        for i, m in enumerate(tieout.months, start=hr + 1):
            fmt = good if m.status == "TIES" else (warn if m.status == "REVIEW" else None)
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

        # signature block — the document is only finished when humans sign it
        sr = nr + 4
        for c0, who in ((0, "Prepared by"), (2, "Reviewed by"),
                        (4, "Approved by")):
            wrec.merge_range(sr, c0, sr, c0 + 1, "", sig)
            wrec.write(sr + 1, c0, f"{who} — name / signature / date", sig_lbl)

        wrec.set_column(0, 0, 22)
        wrec.set_column(1, 4, 18)
        wrec.set_column(5, 5, 12)
        wrec.set_tab_color("#1F6B3B")
        wrec.activate()                  # the document opens on the statement
        _print_setup(wrec, landscape=False, repeat_header_row=hr)

    # ---------- Summary sheet (LIVE formulas) ----
    s.write(0, 0, "OYO RECON — RECONCILIATION SUMMARY", title)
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

    wb.close()
    return str(out_path)


def default_output_path() -> Path:
    return settings.output_dir / "oyo_reconciliation.xlsx"

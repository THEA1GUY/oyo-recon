"""Synthetic reconciliation datasets with a KNOWN correct answer.

We plant the errors, so the right unreconciled variance is a fact, not an
opinion. That is what lets the suite assert a number instead of asserting
"it didn't crash".

Two datasets:
  build_simple — one clean month, one of every scenario.
  build_large  — three months, ~236 bank lines, real-world noise: hundreds of
                 fee lines, payroll batches with supporting schedules, an
                 out-of-window stray, an amount-collision trap.
"""
from __future__ import annotations

import random
from datetime import date
from decimal import Decimal
from pathlib import Path

import openpyxl

D = lambda x: Decimal(str(x))


def _write_bank(folder: Path, rows, opening: Decimal) -> None:
    """Date/Description/Debit/Credit/Balance — the layout the xlsx statement
    parser reads. Filename contains 'statement' so classify() routes it."""
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Statement"
    ws.append(["Date", "Description", "Debit", "Credit", "Balance"])
    bal = opening
    for d, narr, amt in sorted(rows, key=lambda x: x[0]):
        bal += amt
        ws.append([d.strftime("%d-%b-%Y"), narr,
                   float(-amt) if amt < 0 else None,
                   float(amt) if amt > 0 else None, float(bal)])
    wb.save(folder / "bank statement.xlsx")


def _write_cashbook(folder: Path, rows, cats, opening: Decimal) -> None:
    """Category matrix: Date, blank description col, category cols, TOTAL,
    with a 'Bal b/f' opening row — what parse_cashbook expects."""
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Sheet1"
    ws.append(["Date", "", *cats, "TOTAL"])
    ws.append([None, "Bal b/f", *[None] * len(cats), float(opening)])
    for d, desc, cat, amt in sorted(rows, key=lambda x: x[0]):
        row = [d, desc] + [None] * len(cats) + [float(amt)]
        row[2 + cats.index(cat)] = float(amt)
        ws.append(row)
    wb.save(folder / "cashbook.xlsx")


def _write_support(folder: Path, name: str, staff) -> None:
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Sheet1"
    ws.append(["S/N", "NAMES", "AMOUNT"])
    for i, (nm, amt) in enumerate(staff, 1):
        ws.append([i, nm, float(amt)])
    wb.save(folder / name)


def build_simple(tmp_path: Path):
    """One month. Openings equal (no opening difference) so the planted
    variance is unambiguous: a duplicate (+25k) and an unexplained loss (-90k).
    Everything else is routine or matches out."""
    folder = tmp_path / "simple"; folder.mkdir(parents=True, exist_ok=True)
    opening = D(1000000)
    bank, cash = [], []
    B = lambda day, n, a: bank.append((date(2025, 1, day), n, D(a)))
    C = lambda day, d, c, a: cash.append((date(2025, 1, day), d, c, D(a)))

    B(3, "CUSTOMER PAYMENT ACME LTD", 500000);  C(3, "Sales receipt", "Receipts", 500000)
    B(5, "RENT PAYMENT LANDLORD", -200000);     C(5, "Office rent", "Rent", -200000)
    B(25, "SALARY NIP TRANSFER BATCH", -300000)
    C(25, "Adhoc staff January salary", "Salary", -300000)
    C(28, "Cheque to supplier - uncleared", "Misc", -150000)   # timing (routine)
    B(31, "SERVICE CHARGE", -2500)                              # bank charge (routine)
    B(31, "INTEREST CREDIT", 5000)                              # direct credit (routine)
    B(10, "TRANSFER TO VENDOR", -40000);       C(10, "Vendor payment", "Misc", -40000)
    B(12, "REV- FAILED TRANSFER REVERSAL", 40000)               # reversal (routine)
    B(15, "PAYMENT TO BETA LTD", -25000)
    C(15, "Beta payment", "Misc", -25000)                       # matches
    C(16, "Beta payment (DUP)", "Misc", -25000)                 # FINDING: duplicate
    B(20, "TRANSFER TO XYZ HOLDINGS", -90000)                   # FINDING: unexplained

    _write_bank(folder, bank, opening)
    _write_cashbook(folder, cash, ["Receipts", "Rent", "Salary", "Charges", "Misc"], opening)
    _write_support(folder, "ADHOC JANUARY 2025 TO BANK.xlsx",
                   [(f"STAFF {i+1}", D(50000)) for i in range(6)])

    bank_close = opening + sum((a for _, _, a in bank), Decimal("0"))
    cash_close = opening + sum((a for _, _, _, a in cash), Decimal("0"))
    return folder, {
        "bank_close": bank_close, "cash_close": cash_close,
        "difference": bank_close - cash_close,
        "variance": D(25000) - D(90000),      # duplicate + unexplained loss
    }


def build_large(tmp_path: Path):
    """Three months at realistic scale and messiness."""
    random.seed(42)
    folder = tmp_path / "large"; folder.mkdir(parents=True, exist_ok=True)
    bank_open, cash_open = D(5000000), D(4800000)      # opening difference 200k
    bank, cash, findings = [], [], Decimal("0")
    B = lambda d, n, a: bank.append((d, n, D(a)))
    C = lambda d, desc, c, a: cash.append((d, desc, c, D(a)))
    mname = {1: "JANUARY", 2: "FEBRUARY", 3: "MARCH"}

    for mo in (1, 2, 3):
        per = f"2025-{mo:02d}"
        for i in range(60):                                    # fee noise
            B(date(2025, mo, random.randint(1, 28)), f"COMM/VAT CHARGE {i}",
              -D(random.choice([10.75, 26.88, 52.5, 105, 4.20, 250, 500])))
        staff = [(f"STAFF {per}-{i}", D(random.choice([45000, 47500, 50000, 52500])))
                 for i in range(50)]
        net = sum((a for _, a in staff), Decimal("0"))
        _write_support(folder, f"ADHOC {mname[mo]} 2025 TO BANK.xlsx", staff)
        B(date(2025, mo, 25), "SALARY NIP BULK TRANSFER", -net)
        C(date(2025, mo, 25), f"Adhoc staff {per} salary", "Salary", -net)
        for i in range(8):
            amt = D(random.randint(50, 400) * 1000)
            B(date(2025, mo, random.randint(2, 27)), f"VENDOR PAYMENT {per}-{i}", -amt)
            C(date(2025, mo, random.randint(2, 27)), f"Vendor {per}-{i}", "Vendors", -amt)
        for i in range(4):
            amt = D(random.randint(100, 600) * 1000)
            B(date(2025, mo, random.randint(2, 27)), f"RECEIPT {per}-{i}", amt)
            C(date(2025, mo, random.randint(2, 27)), f"Receipt {per}-{i}", "Receipts", amt)
        for i in range(2):
            B(date(2025, mo, random.randint(5, 25)), f"REV- FAILED TRANSFER {per}-{i}",
              D(random.randint(20, 60) * 1000))
        B(date(2025, mo, 28), "INTEREST CREDIT", D(random.randint(3, 9) * 1000))
        C(date(2025, mo, 27), f"Uncleared cheque {per}", "Vendors",
          -D(random.randint(80, 160) * 1000))

    # amount-collision trap: two unrelated payments, identical amount
    B(date(2025, 1, 8), "VENDOR ALPHA", -D(123456)); C(date(2025, 1, 8), "Alpha", "Vendors", -D(123456))
    B(date(2025, 1, 9), "VENDOR BETA", -D(123456));  C(date(2025, 1, 9), "Beta", "Vendors", -D(123456))
    # big pass-through (routine, but over the confirmation threshold)
    B(date(2025, 2, 14), "ICMA GRANT PASSTHROUGH TO SUBHEADS", D(15000000))
    # out-of-window stray: must roll into the opening, not vanish
    C(date(2024, 12, 20), "Prior-year adjustment", "Misc", -D(300000))

    for i, amt in enumerate([D(275000), D(410000)]):           # FINDINGS
        B(date(2025, 1 + i, 18), f"TRANSFER TO UNKNOWN {i}", -amt); findings -= amt
    B(date(2025, 3, 6), "UNIDENTIFIED LODGEMENT", D(180000));  findings += D(180000)
    for i, amt in enumerate([D(90000), D(140000)]):
        d = date(2025, 2 + (i % 2), 11)
        B(d, f"PAY GAMMA {i}", -amt)
        C(d, f"Gamma {i}", "Vendors", -amt)
        C(date(2025, 2 + (i % 2), 12), f"Gamma {i} DUPLICATE", "Vendors", -amt)
        findings += amt

    _write_bank(folder, bank, bank_open)
    _write_cashbook(folder, cash, ["Receipts", "Salary", "Vendors", "Misc"], cash_open)

    bank_close = bank_open + sum((a for _, _, a in bank), Decimal("0"))
    cash_close = cash_open + sum((a for _, _, _, a in cash), Decimal("0"))
    return folder, {
        "bank_close": bank_close, "cash_close": cash_close,
        "difference": bank_close - cash_close,
        "variance": findings,
    }

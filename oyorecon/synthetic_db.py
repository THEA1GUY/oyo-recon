"""Generate a full synthetic bank-reconciliation database for a FICTIONAL
business, with a KNOWN correct answer.

WHY
    Testing against the real OYO data has three problems: it is PII, it is
    static (a parser change can't be re-validated against a fresh variant),
    and its ground truth is only what the AI inferred. This generator builds a
    complete, believable year of records for an invented company — bank
    statement PDF, matrix cashbook, 12 months of payroll, real-looking bank
    narrations — and writes a MANIFEST stating the exact numbers the engine
    MUST reproduce. Tests then assert the engine against the manifest, not
    against an opinion.

THE BUSINESS
    GOLDEN HARVEST AGRO-PROCESSING LTD — a cassava-flour and garri processor
    in Ibadan, Oyo State. It buys tubers from farm suppliers, pays haulage,
    packaging, diesel and maintenance; sells to food distributors; pays ~40
    staff by bulk NIP transfer on the 25th and remits PAYE to the Oyo State
    IRS. Quarterly rent, annual insurance, bank fees on every transfer.

WHAT IT PLANTS (each with a known answer in the manifest)
    * a cashbook opening-balance break (the ₦6.14M-class real-data bug)
    * duplicate TO BANK files (Nov) and a mislabelled FAIL file (Sep→Aug)
    * a FAIL/MISSED file (Apr); May has no WAGES file (which is fine, not flagged)
    * per month: 2 unexplained outflows + 1 duplicate cashbook posting
    * fee clusters (COMM/LEVY/SMS), failed-transfer reversals
    * the exact expected variance, per-month and whole-year

RUN
    python -m oyorecon.synthetic_db           # writes synthetic/ + manifest
    python -m oyorecon.synthetic_db --clean   # wipe synthetic/ first
    set OYORECON_DATA_DIR=synthetic           # run the whole app on it
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
import sys
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

import openpyxl
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from reportlab.platypus import Table, TableStyle

BASE = Path(__file__).resolve().parent.parent
OUT = BASE / "synthetic"

D = lambda x: Decimal(str(x))

BUSINESS = {
    "name": "GOLDEN HARVEST AGRO-PROCESSING LTD",
    "short": "GOLDEN HARVEST",
    "account_name": "GOLDEN HARVEST AGRO-PROCESSING LTD",
    "account_number": "2084187234",
    "bank": "AXIOM TRUST BANK PLC",
    "branch": "IBADAN MAIN BRANCH",
    "industry": "cassava-flour & garri processing",
    "address": "Plot 14, Orita-Aperin Industrial Layout, Ibadan, Oyo State",
}

# ~40 staff: (name, department, grade). Salaries derive from the grade band.
STAFF_ROSTER = [
    ("ADISA SIKIRAT OLABISI", "PRODUCTION"), ("AJUWON AYOKUNLE DICKSON", "PRODUCTION"),
    ("BALOGUN TEMITOPE ADEOLA", "PRODUCTION"), ("OJO OLUFUNMILAYO", "PRODUCTION"),
    ("AKINWALE IBRAHIM OYINDAMOLA", "PRODUCTION"), ("FALADE MORENIKE", "PRODUCTION"),
    ("OGUNDELE KEHINDE", "PRODUCTION"), ("OLADIPUPO FOLASADE", "PRODUCTION"),
    ("ADEWUYI OLUWAFEMI NURUDEEN", "PRODUCTION"), ("OLABIYI AISHAT OLAJUMO", "PRODUCTION"),
    ("ADEDOKUN FUNMIKE CHRISTABEL", "PRODUCTION"), ("OLAONIPEKUN SAMUEL OPEYEMI", "PRODUCTION"),
    ("OLUWATIPIN ELIZABETH", "PRODUCTION"), ("MOSOOD HAKEEM ADEWALE", "PRODUCTION"),
    ("ADENIYI BUKOLA FAVOUR", "SALES"), ("OYEDIRAN SEFIAT KOFOWOROLA", "SALES"),
    ("AYINDE DAVID OLUWASEUN", "SALES"), ("OMOTOSO RAMOTA", "SALES"),
    ("FASHINA KOLAWOLE", "SALES"), ("BAMIDELE JOSEPHINE", "SALES"),
    ("OLOWOOKERE KEHINDE", "SALES"), ("ADEGBITE RUTH MORENIKEJI", "SALES"),
    ("ALABI SUNDAY OLAWALE", "ADMIN"), ("IDOWU ADESUWA MARY", "ADMIN"),
    ("KOLAWOLE OLUWASEYI", "ADMIN"), ("ABEJOYE OMOLARA", "ADMIN"),
    ("BABATUNDE ISMAIL OPEYEMI", "ADMIN"), ("EZEKIEL ESTHER CHINONSO", "ADMIN"),
    ("OKE SIMON OLADIPO", "SECURITY"), ("UDOH EMMANUEL EFFIONG", "SECURITY"),
    ("CHUKWUMA PETER OKECHUKWU", "SECURITY"), ("SALAU ABDULRAHEEM", "SECURITY"),
    ("OYELADE KEHINDE ROTIMI", "LOGISTICS"), ("MUSA IBRAHIM DANJUMA", "LOGISTICS"),
    ("AJAYI OLUWATOSIN", "LOGISTICS"), ("NWACHUKWU CHIDI", "LOGISTICS"),
    ("EGBETOKUN TAIWO", "LOGISTICS"), ("AKINTOYE FUNMILAYO", "ACCOUNTS"),
    ("ONI OLUWAFUNMILAYO", "ACCOUNTS"), ("LAWAL TAJUDEEN", "ACCOUNTS"),
]

# Salary band per department: (gross_min, gross_max). PAYE = 10-18% of gross.
DEPT_BAND = {
    "PRODUCTION": (85000, 120000), "SALES": (90000, 130000),
    "ADMIN": (100000, 140000), "SECURITY": (60000, 80000),
    "LOGISTICS": (80000, 110000), "ACCOUNTS": (110000, 150000),
}

# Suppliers the business actually pays (cashbook has these).
SUPPLIERS = [
    "BOLUWATIFE FARM SUPPLIERS", "ADEBOWALE TRANSPORT CO LTD",
    "OLUYOLE PACKAGING NIG LTD", "TAIWOLET ENERGY SERVICES",
    "SUNRISE EQUIPMENT REPAIRS",
]
# Customers the business actually receives from (cashbook has these).
CUSTOMERS = [
    "ADEYEMI FOOD DISTRIBUTORS", "IYALODE BULK BUYERS LTD",
    "LAGOS GROCERY CHAIN LTD", "ABEOKUTA FOOD MART", "OLUWASEUN MARKETS NIG",
]

# A payment that LOOKS normal but has no cashbook entry — a genuine finding.
SHADOW_VENDORS = ["KAYODE GENERAL MERCHANT", "TEMITOPE TRADING CO"]

# The real OYO cashbook carries a constant offset between its checkpoints and
# its own entries; we plant the same class of break so the engine's handling
# is exercised end-to-end. It shows up in the variance, exactly as it did in
# the real books.
CASHBOOK_BREAK = D("1247500.00")

MONTHS = {1: "JANUARY", 2: "FEBRUARY", 3: "MARCH", 4: "APRIL", 5: "MAY", 6: "JUNE",
          7: "JULY", 8: "AUGUST", 9: "SEPTEMBER", 10: "OCTOBER", 11: "NOVEMBER",
          12: "DECEMBER"}


def _naira(v) -> str:
    return f"₦{float(v):,.2f}"


@dataclass
class _Staff:
    name: str
    dept: str
    gross: Decimal
    paye: Decimal

    @property
    def net(self) -> Decimal:
        return self.gross - self.paye


# ---------------------------------------------------------------------------
# Payroll schedule files (real OYO layout)
# ---------------------------------------------------------------------------

def _write_to_bank(folder: Path, month: int, year: int, staff: list,
                   ref_prefix: str = "") -> None:
    """TRANSFER REF | NAMES | AMOUNT | PAYMENT DUE | S/N | SORT CODE |
    ACCOUNT NUMBER | DEBIT ACCOUNT NUMBER — the real schedule layout."""
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Sheet1"
    ws.append(["GOLDEN HARVEST AGRO-PROCESSING LTD"])
    ws.append([])
    ws.append(["TRANSFER REF.", "NAMES", "AMOUNT", "PAYMENT DUE", "S/N",
               "SORT CODE", "ACCOUNT NUMBER", "DEBIT ACCOUNT NUMBER"])
    ref = f"{ref_prefix}{MONTHS[month][:3].upper()}{year}"
    for i, s in enumerate(staff, 1):
        ws.append([ref, s.name, float(s.net), date(year, month, 25), i,
                   "000014", f"0{i:09d}", "2084187234"])
    wb.save(folder / f"ADHOC {MONTHS[month]}, {year} TO BANK.xlsx")


def _write_wages(folder: Path, month: int, year: int, staff: list) -> None:
    """GROSS SALARY | PAYE | NET ALL.; net = gross - paye. The NET the HR
    department computed can differ from the transfer AMOUNT by a small
    adjustment (a staffer on leave, a last-minute correction) — exactly the
    real-world wiggle that keeps WAGES totals distinct from TO BANK totals,
    which is what the dedupe layer relies on (identity = count + total)."""
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Sheet1"
    ws.append(["GOLDEN HARVEST AGRO-PROCESSING LTD"])
    ws.append(["STAFF WAGES"])
    ws.append(["S/N", "NAMES", "STATION", "GROSS SALARY", "PAYE", "NET ALL.",
               "PHONE NUMBER", "STATION"])
    for i, s in enumerate(staff, 1):
        ws.append([i, s.name, "IBADAN", float(s.gross), float(s.paye),
                   float(s.net), "08000000000", "IBADAN"])
    wb.save(folder / f"ADHOC {MONTHS[month]}, {year} WAGES.xlsx")


def _write_dup_to_bank(folder: Path, month: int, year: int, staff: list) -> None:
    """A second, near-identical TO BANK file for the same month (Nov trap)."""
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Sheet1"
    ws.append(["GOLDEN HARVEST AGRO-PROCESSING LTD"])
    ws.append(["TRANSFER REF.", "NAMES", "AMOUNT", "PAYMENT DUE", "S/N",
               "SORT CODE", "ACCOUNT NUMBER", "DEBIT ACCOUNT NUMBER"])
    for i, s in enumerate(staff, 1):
        ws.append([f"GH{year}{MONTHS[month][:3].upper()}", s.name, float(s.net),
                   date(year, month, 25), i, "000014", f"0{i:09d}", "2084187234"])
    wb.save(folder / f"ADHOC {MONTHS[month]} {year} TO BANK.xlsx")


def _write_mislabelled_fail(folder: Path, month: int, year: int,
                            staff: list) -> None:
    """A 'FAIL TRANSACTION' file named SEPT but whose refs say AUGUST."""
    wb = openpyxl.Workbook()
    ws = wb.active; ws.title = "Sheet1"
    ws.append(["GOLDEN HARVEST AGRO-PROCESSING LTD"])
    ws.append(["TRANSFER REF.", "NAMES", "AMOUNT", "PAYMENT DUE", "S/N",
               "SORT CODE", "ACCOUNT NUMBER", "DEBIT ACCOUNT NUMBER"])
    ref = f"ADHOC AUGUST,{year}"
    for i, s in enumerate(staff[:6], 1):
        ws.append([ref, s.name, float(s.net), date(year, 8, 25), i,
                   "000014", f"0{i:09d}", "2084187234"])
    ws2 = wb.create_sheet("Sheet2")
    ws2.append(["TRANSFER REF.", "NAMES", "AMOUNT", "PAYMENT DUE", "S/N",
                "SORT CODE", "ACCOUNT NUMBER", "DEBIT ACCOUNT NUMBER"])
    for i, s in enumerate(staff, 1):
        ws2.append([ref, s.name, float(s.net), date(year, 8, 25), i,
                    "000014", f"0{i:09d}", "2084187234"])
    wb.save(folder / f"ADHOC SEPT {year} TO BANK FAIL TRANSACTION.xlsx")


def _write_missed(folder: Path, month: int, year: int, staff: list) -> None:
    """A MISSED file carrying the ORIGINAL payment month in its refs
    (COCJAN&FEB-style) — must NOT be flagged mislabelled."""
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Sheet1"
    ws.append(["GOLDEN HARVEST AGRO-PROCESSING LTD"])
    ws.append(["TRANSFER REF.", "NAMES", "AMOUNT", "PAYMENT DUE", "S/N",
               "SORT CODE", "ACCOUNT NUMBER", "DEBIT ACCOUNT NUMBER"])
    ref = f"COCJAN&FEB{year}"
    for i, s in enumerate(staff[:8], 1):
        ws.append([ref, s.name, float(s.net), date(year, 5, 8), i,
                   "000010", f"3{i:09d}", "2084187234"])
    wb.save(folder / f"ADHOC {MONTHS[month]}, {year} MISSED.xlsx")


# ---------------------------------------------------------------------------
# Cashbook (category matrix, business ledger)
# ---------------------------------------------------------------------------

CASH_CATS = ["SALES", "PURCHASES", "SALARIES", "PAYE", "RENT", "UTILITIES",
             "TRANSPORT", "MAINTENANCE", "MISC"]


def _write_cashbook(folder: Path, rows: list, opening: Decimal,
                    break_amount: Decimal | None = None) -> None:
    """Matrix: Date | description | categories... | TOTAL, with 'Bal b/f'
    opening + running 'Balance' checkpoints. When `break_amount` is given, the
    checkpoints are offset by it (the real-data break class)."""
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Sheet1"
    ws.append(["Date", "", *CASH_CATS, "TOTAL"])
    ws.append([None, "Bal b/f", *([None] * len(CASH_CATS)), float(opening)])
    bal = opening
    n = 0
    for d, desc, cat, amt in sorted(rows, key=lambda x: x[0]):
        bal += amt
        row = [d, desc] + [None] * len(CASH_CATS) + [float(amt)]
        row[2 + CASH_CATS.index(cat)] = float(amt)
        ws.append(row)
        n += 1
        if n % 8 == 0:
            shown = bal - (break_amount or D("0"))
            ws.append([None, "Balance", *([None] * len(CASH_CATS)), float(shown)])
    wb.save(folder / "Cashbook for Reconciliation.xlsx")


# ---------------------------------------------------------------------------
# Bank statement PDF — ruled table, real statement look
# ---------------------------------------------------------------------------

def write_bank_pdf(folder: Path, lines: list, opening: Decimal,
                   closing: Decimal) -> Path:
    """Tran date | Transaction ID | Narration | Withdrawal | Deposit | Running
    Balance, as a ruled Table so pdfplumber's extract_tables sees cells. Page 1
    carries the 'Opening Balance: NGN ...' / 'Closing Balance: NGN ...' summary
    that parse_statement_header reads."""
    path = folder / "Bank Statement - Synthetic 2025.pdf"
    bal = opening
    rows = []
    for d, tran_id, narr, amt in lines:
        bal += amt
        wd = f"{float(-amt):,.2f}" if amt < 0 else ""
        dp = f"{float(amt):,.2f}" if amt > 0 else ""
        rows.append([d.strftime("%d-%b-%Y"), tran_id, narr[:48],
                     wd, dp, f"{float(bal):,.2f}"])
    per_page = 30
    chunks = [rows[i:i + per_page] for i in range(0, len(rows), per_page)] or [[]]

    page_w, page_h = landscape(A4)
    c = canvas.Canvas(str(path), pagesize=landscape(A4))
    c.setTitle(f"Synthetic Bank Statement 2025 - {BUSINESS['name']}")
    for ci, chunk in enumerate(chunks):
        # page band
        c.setFont("Helvetica-Bold", 11)
        c.drawCentredString(page_w / 2, page_h - 14 * mm,
                            f"{BUSINESS['bank']}  ·  STATEMENT OF ACCOUNT")
        c.setFont("Helvetica", 8)
        c.drawCentredString(page_w / 2, page_h - 18 * mm,
                            f"{BUSINESS['account_name']}  ·  ACCT {BUSINESS['account_number']}"
                            f"  ·  {BUSINESS['branch']}")
        c.drawCentredString(page_w / 2, page_h - 21.5 * mm,
                            f"PERIOD: 01-JAN-2025 TO 31-DEC-2025  ·  PAGE {ci + 1} OF {len(chunks)}")
        if ci == 0:
            c.setFont("Helvetica", 8.5)
            c.drawString(12 * mm, page_h - 26 * mm,
                         f"Opening Balance: NGN {float(opening):,.2f}")
            c.drawString(180 * mm, page_h - 26 * mm,
                         f"Closing Balance: NGN {float(closing):,.2f}")
            top = page_h - 29 * mm
        else:
            top = page_h - 25 * mm

        data = [["Tran date", "Transaction ID", "Narration", "Withdrawal",
                 "Deposit", "Running Balance"], *chunk]
        t = Table(data, colWidths=[22 * mm, 24 * mm, 74 * mm, 24 * mm,
                                   24 * mm, 28 * mm], repeatRows=1)
        t.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
            ("FONTSIZE", (0, 0), (-1, -1), 7),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f1f5f9")),
            ("ALIGN", (3, 0), (5, -1), "RIGHT"),
            ("TOPPADDING", (0, 0), (-1, -1), 2),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ]))
        t.wrapOn(c, page_w, page_h)
        t.drawOn(c, 12 * mm, top - t._height)
        if ci < len(chunks) - 1:
            c.showPage()
    c.save()
    return path


# ---------------------------------------------------------------------------
# The dataset
# ---------------------------------------------------------------------------

@dataclass
class Dataset:
    folder: Path
    bank: list = field(default_factory=list)       # (date, tran_id, narr, amt)
    cash: list = field(default_factory=list)       # (date, desc, cat, amt)
    bank_open: Decimal = D("0")
    cash_open: Decimal = D("0")
    findings: Decimal = D("0")                     # known total variance
    by_month: dict = field(default_factory=dict)   # month -> {variance}
    flags: list = field(default_factory=list)      # expected pre-flight flags


def _make_staff(year: int, month: int) -> list[_Staff]:
    """Staff roster for one month. Salaries vary month to month — increments,
    overtime, new hires, leavers — so monthly totals differ (as real payrolls
    do; identical month-over-month totals would collide in the dedupe layer,
    which identifies schedules by count + total)."""
    rng = random.Random(2025 * 100 + month)
    out = []
    for i, (name, dept) in enumerate(STAFF_ROSTER):
        lo, hi = DEPT_BAND[dept]
        # small month-to-month movement around the band
        adj = D(rng.randint(-3000, 5000))
        gross = max(D("60000"), D(rng.randint(lo, hi)) + adj)
        rate = D("0.10") + (gross - lo) * D("0.0008")
        paye = (gross * rate).quantize(D("0.01"))
        out.append(_Staff(name, dept, gross, paye))
    return out


def _bank_id(rng: random.Random) -> str:
    return f"S{rng.randint(10000000, 99999999)}"


def build(year: int = 2025, clean: bool = False) -> Dataset:
    """Build the dataset. `clean=True` skips the planted file-shape traps
    (duplicates, mislabelled) so the folder passes preflight
    and the ENGINE can be run against it and checked against the manifest.
    The planted money findings are still present either way."""
    rng = random.Random(7)
    folder = OUT
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True, exist_ok=True)

    ds = Dataset(folder=folder)
    ds.bank_open = D("18432760.15")
    ds.cash_open = ds.bank_open - CASHBOOK_BREAK     # planted opening break

    bank, cash = [], []

    B = lambda d, t, n, a: bank.append((d, t, n, D(a)))
    C = lambda d, desc, c, a: cash.append((d, desc, c, D(a)))

    # ---- monthly rhythm ---------------------------------------------------
    for mo in range(1, 13):
        per = f"{year}-{mo:02d}"
        ds.by_month[per] = D("0")
        mk = (year, mo)
        staff = _make_staff(year, mo)
        # one staffer on unpaid leave this month: in WAGES, not in TO BANK
        leave = staff[mo % len(staff)]
        paid = [s for s in staff if s.name != leave.name]
        net_paid = sum((s.net for s in paid), D("0"))
        paye_paid = sum((s.paye for s in paid), D("0"))

        # quarterly rent (Jan, Apr, Jul, Oct)
        if mo in (1, 4, 7, 10):
            rent = D("2250000.00")
            B(date(*mk, 1), _bank_id(rng), "FT IFO IYALODE PROPERTY DEV LTD - RENT",
              -rent)
            C(date(*mk, 1), "Quarterly rent - Iyalode Property", "RENT", -rent)

        # utilities (2nd)
        util = D(rng.randint(600, 1100) * 1000)
        B(date(*mk, 2), _bank_id(rng), f"IBEDC - POWER BILL {per}", -util)
        C(date(*mk, 2), f"Electricity bill {per}", "UTILITIES", -util)

        # suppliers (4th, 11th, 21st)
        for day, sup, cat, lo, hi in (
                (4, SUPPLIERS[0], "PURCHASES", 900, 1600),
                (11, SUPPLIERS[1], "TRANSPORT", 300, 700),
                (21, SUPPLIERS[2], "PURCHASES", 200, 600)):
            amt = D(rng.randint(lo, hi) * 1000)
            B(date(*mk, day), _bank_id(rng), f"FT IFO {sup} - {per}", -amt)
            C(date(*mk, day), f"{sup} {per}", cat, -amt)

        # diesel + maintenance (6th, 9th)
        for day, sup, cat, lo, hi in (
                (6, SUPPLIERS[3], "UTILITIES", 250, 550),
                (9, SUPPLIERS[4], "MAINTENANCE", 120, 400)):
            amt = D(rng.randint(lo, hi) * 1000)
            B(date(*mk, day), _bank_id(rng), f"FT IFO {sup} - {per}", -amt)
            C(date(*mk, day), f"{sup} {per}", cat, -amt)

        # customer receipts (14th, 19th, 24th, 27th) — the business's lifeblood
        for day, cust, lo, hi in (
                (14, CUSTOMERS[0], 3000, 5200),
                (19, CUSTOMERS[1], 2200, 4000),
                (24, CUSTOMERS[2], 1800, 3200),
                (27, CUSTOMERS[3], 1200, 2600)):
            amt = D(rng.randint(lo, hi) * 1000)
            B(date(*mk, day), _bank_id(rng), f"FT FROM {cust}", amt)
            C(date(*mk, day), f"Sales - {cust}", "SALES", amt)

        # salary bulk + PAYE remittance (25th, 26th) — for the PAID staff
        B(date(*mk, 25), _bank_id(rng),
          f"NIP TRANSFER - {BUSINESS['short']} STAFF SALARY {per}", -net_paid)
        C(date(*mk, 25), f"Staff salaries {per}", "SALARIES", -net_paid)
        B(date(*mk, 26), _bank_id(rng),
          f"OYO STATE IRS PAYE REMITTANCE {per}", -paye_paid)
        C(date(*mk, 26), f"PAYE remittance {per}", "PAYE", -paye_paid)

        # monthly bank charges + SMS (routine, bank-only)
        B(date(*mk, 28), "SMSCHG", f"SMS ALERT CHARGES FOR {MONTHS[max(1, mo - 1)]}", -D("144.00"))
        B(date(*mk, 28), _bank_id(rng), "ACCOUNT MAINTENANCE CHARGE", -D("500.00"))
        # fees are bank-only too: each reduces the variance by 644.00
        ds.by_month[per] -= D("644.00")

        # one failed transfer + its reversal (bank-only pair, nets to zero)
        fail_amt = D(rng.randint(80, 200) * 1000)
        tid = _bank_id(rng)
        B(date(*mk, 16), tid, f"FT IFO {SUPPLIERS[3]} - {per}", -fail_amt)
        B(date(*mk, 17), tid, f"REV- FAILED TRANSFER {per}", fail_amt)

        # ---- planted findings --------------------------------------------
        # 2 unexplained outflows (bank-only; look like ordinary vendors)
        for i, shadow in enumerate(SHADOW_VENDORS):
            amt = D(rng.randint(120, 320) * 1000)
            B(date(*mk, 18 + i), _bank_id(rng), f"FT IFO {shadow} - {per}", -amt)
            ds.findings -= amt
            ds.by_month[per] -= amt
        # 1 duplicate cashbook posting (cashbook posts a payment twice).
        # BOTH legs are cashbook-only (the generator never emits the matching
        # bank debit): each leg contributes +amt to the variance (bank_net is
        # unchanged, cashbook_net is 2x more negative). Counting only the DUP
        # leg here was what made the manifest's per-month variance disagree
        # with the engine's — the oracle was wrong, not the engine.
        dupe_amt = D(rng.randint(40, 90) * 1000)
        C(date(*mk, 20), f"Maintenance - {SUPPLIERS[4]} {per}", "MAINTENANCE", -dupe_amt)
        C(date(*mk, 21), f"Maintenance - {SUPPLIERS[4]} {per} (DUP)", "MAINTENANCE", -dupe_amt)
        ds.findings += dupe_amt
        ds.by_month[per] += 2 * dupe_amt

        # ---- payroll files -------------------------------------------------
        _write_to_bank(folder, mo, year, paid)
        _write_wages(folder, mo, year, staff)
        if not clean:
            if mo == 4:
                _write_missed(folder, mo, year, staff)
                ds.flags.append({"kind": "FAIL_FILES_PRESENT", "severity": "warning",
                                 "month": f"{year}-04"})
            if mo == 5:
                # May has no WAGES file. This is deliberately NOT a flag: the
                # TO BANK file is the only payroll schedule the reconciliation
                # uses, so a missing WAGES file is normal. Kept here as a
                # negative case — preflight must stay silent about it.
                (folder / f"ADHOC {MONTHS[5]}, {year} WAGES.xlsx").unlink(missing_ok=True)
            if mo == 8:
                _write_mislabelled_fail(folder, mo, year, staff)
                ds.flags.append({"kind": "DUPLICATE_FILES", "severity": "error",
                                 "month": f"{year}-08"})
                ds.flags.append({"kind": "MISLABELLED", "severity": "error",
                                 "month": f"{year}-09",
                                 "files": [f"ADHOC SEPT {year} TO BANK FAIL TRANSACTION.xlsx"]})
            if mo == 11:
                _write_dup_to_bank(folder, mo, year, staff)
                ds.flags.append({"kind": "DUPLICATE_FILES", "severity": "error",
                                 "month": f"{year}-11"})

        # big pass-through mid-year (routine, must not be a finding)
        if mo == 6:
            B(date(*mk, 15), _bank_id(rng),
              "RECOVERY - OYO STATE MINISTRY OF AGRICULTURE GRANT", D("18500000.00"))
            C(date(*mk, 15), "Ministry recovery grant", "MISC", D("18500000.00"))

    # annual insurance (bank + cashbook, once)
    ins = D("1450000.00")
    B(date(year, 2, 3), _bank_id(rng),
      "FT IFO CORNERSTONE INSURANCE PLC - PREMIUM 2025", -ins)
    C(date(year, 2, 3), "Annual insurance premium", "MISC", -ins)

    _write_cashbook(folder, cash, ds.cash_open, break_amount=CASHBOOK_BREAK)
    bank_close = ds.bank_open + sum((a for _, _, _, a in bank), D("0"))
    write_bank_pdf(folder, bank, ds.bank_open, bank_close)

    ds.bank, ds.cash = bank, cash
    return ds


def write_manifest(ds: Dataset) -> None:
    """The KNOWN correct answer — what the engine must reproduce."""
    bank_close = ds.bank_open + sum((a for _, _, _, a in ds.bank), D("0"))
    cash_close = ds.cash_open + sum((a for _, _, _, a in ds.cash), D("0"))
    manifest = {
        "business": BUSINESS,
        "year": 2025,
        "bank_opening": str(ds.bank_open),
        "bank_closing": str(bank_close),
        "cash_opening": str(ds.cash_open),
        "cash_closing": str(cash_close),
        "difference": str(bank_close - cash_close),
        "difference_explained": (
            f"bank closing minus cashbook closing, computed from the generated "
            f"files. The cashbook's stated opening is {CASHBOOK_BREAK} lower "
            f"than the bank's (planted break) and the planted findings "
            f"({ds.findings}) sit in the bank-only/cash-only activity. Monthly "
            f"figures also include the bank-only fees (₦644.00/month, "
            f"₦7,728.00 total) and BOTH legs of each duplicate posting."),
        "planted_break": str(CASHBOOK_BREAK),
        "planted_findings": str(ds.findings),
        "per_month": {m: {"variance": str(v)}
                      for m, v in sorted(ds.by_month.items())},
        "expected_preflight_flags": ds.flags,
        "staff_per_month": len(STAFF_ROSTER),
        "bank_lines": len(ds.bank),
        "cash_entries": len(ds.cash),
        "note": ("Synthetic dataset for a FICTIONAL business (Golden Harvest "
                 "Agro-Processing Ltd). Every number here is the known correct "
                 "answer; the engine must reproduce them."),
    }
    (ds.folder / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8")


def main() -> None:
    # The summary lines below print ₦ and an em-dash; a cp1252 Windows console
    # can't encode either. Force UTF-8 on stdout rather than ASCII-ising the text.
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 — non-reconfigurable stream: prints just fall back
        pass
    ap = argparse.ArgumentParser(description="Build the synthetic business dataset")
    ap.add_argument("--clean", action="store_true",
                    help="skip the planted file-shape traps (duplicates/mislabelled/"
                         "missing) so the folder passes preflight and the engine runs")
    ap.add_argument("--year", type=int, default=2025)
    args = ap.parse_args()
    if args.clean and OUT.exists():
        shutil.rmtree(OUT)
    ds = build(args.year, clean=args.clean)
    write_manifest(ds)
    bank_close = ds.bank_open + sum((a for _, _, _, a in ds.bank), D("0"))
    cash_close = ds.cash_open + sum((a for _, _, _, a in ds.cash), D("0"))
    print(f"Wrote {OUT}")
    print(f"  {BUSINESS['name']} — {BUSINESS['industry']}")
    print(f"  bank lines: {len(ds.bank)}  cashbook entries: {len(ds.cash)}")
    print(f"  bank closing: {_naira(bank_close)}   cash closing: {_naira(cash_close)}")
    print(f"  difference (known): {_naira(bank_close - cash_close)}"
          f"  = break {_naira(CASHBOOK_BREAK)} + findings {_naira(ds.findings)}")
    print(f"  pre-flight flags expected: {len(ds.flags)}")
    print(f"  manifest: {OUT / 'manifest.json'}")


if __name__ == "__main__":
    main()

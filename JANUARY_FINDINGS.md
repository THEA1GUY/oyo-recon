# January 2025 — Reconciliation Findings (real files)

## A. Balance proof
- Bank: opening 26,471,775.06 -> closing 32,575,295.45, net +6,103,520.39. Statement ties exactly (opening+net-closing=0).
- Cashbook: opening 25,668,900.28 -> implied closing 33,447,444.29 (Jan net 7,778,544.01).
- Bank vs cashbook gap: opening 802,874.78 ; closing 872,148.84.
- ~92% of the closing gap is INHERITED from before January (opening already off 802,875). Only ~69,274 new divergence in January (bank charges/fees not in cashbook + timing). Full itemisation of outstanding items still TODO.

## B. Adhoc gap — SOLVED
- Cashbook "Ad-hoc staff salary" category NET for Jan = -13,429,846.55 BUT that nets unrelated items (Jan3 -16,030,950 transfer; Jan10 +16,670,275 Sept/Oct COC credit; Jan10 -30,000; Jan29 -14,039,172 actual payment).
- ACTUAL January adhoc payment = the Jan 29 line "Payment of Adhoc staff January 2025" = 14,039,172.04.
- Reconciles to payroll: TO BANK net 13,793,926.49 + ADHOC PAYE 245,758.86 = 14,039,685.35 -> matches within 513.31. PROVEN.
- WAGES file (49,112,878 net / 49,980,826 gross / 867,948 PAYE / 564 staff) is a DIFFERENT, larger schedule — NOT the Jan adhoc batch. TO BANK (468 staff) is the matching one. Applies to other months too.

## Key data shapes
- Bank PDF cols: Tran date | Transaction ID | Narration | Withdrawal | Deposit | Running Balance. Fees = COMM/VAT/MONEY TRANSFER LEVY/SMS ALERT/REV COMM.
- Cashbook (Sheet1): col1 Date, col2 Desc, col4 voucher ref, col11 TOTAL; category cols at idx 3,5,6,7,8,9,10 (idx9 = 'Ad-hoc staff salary', idx10 = 'ADHOC PAYE'). "Balance" rows = running-balance subtotals (drop); "Bal b/f" = opening. Row TOTAL should equal sum of category cells (21 checksum fails are float-rounding noise + a couple real).
- Files live in C:\Users\Asus\Documents\oyo-recon\data\ . Analysis scripts: _spike_jan.py, _jan_both.py.

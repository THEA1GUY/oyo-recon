"""Precision/recall/accuracy evaluation: the old ad-hoc pairing script vs.
find_jev_candidates, against a labeled, deliberately messy dataset.

Why a constructed dataset and not the real OYO data: precision/recall need
ground truth (the actual correct answer for each line), and nobody has
labeled the real unmatched pile - reporting a percentage from that would be
guessing dressed up as measurement. This dataset is hand-built instead, with
a known-correct answer for every bank line, specifically including the traps
that matter: two bank lines sharing the exact same amount with different
true counterparts (tests whether amount-only logic cross-wires them),
decoys that look closer by amount but are the wrong transaction, genuine
duplicates where either cashbook row is an acceptable answer, a reference
number holding across a 70-day gap no date-window would catch, and the two
concrete bugs (the word "TRANSFER" as a false reference token; a known-fee
delta against a N0.00 row) found and fixed against real data this session.

Definitions used below (bank-line level):
  TP: a bank line with a real match, where a returned candidate hits it.
  FP: any returned candidate that is NOT the true match for its bank line.
  FN: a bank line with a real match where no returned candidate hits it
      (includes returning zero candidates).
  TN: a bank line with NO real match, where zero candidates were returned.
  precision = TP / (TP + FP)      recall = TP / (TP + FN)
  accuracy  = (bank lines correctly decided) / (total bank lines)
"""
from datetime import date
from decimal import Decimal

from oyorecon.matching import CashbookRow, MatchResult, find_jev_candidates
from oyorecon.models import BankLine


def _bank(idx, d, amt, narr):
    return BankLine(idx, 0, d, f"T{idx}", narr, Decimal(amt), None)


def _cb(idx, d, amt, desc):
    return CashbookRow(row_index=idx, date=d, description=desc, total=Decimal(amt))


# --- the labeled dataset ------------------------------------------------------

CASHBOOK = [
    _cb(0, date(2025, 1, 9), "-13743926.51", "Payment of Adhoc staff January 2025 Allowance"),
    _cb(1, date(2025, 1, 15), "-114071.34", "Bank Charges"),
    _cb(2, date(2025, 1, 30), "-950000.00", "Contractor payment for Borehole Project REF TXN88217X"),
    _cb(3, date(2025, 3, 10), "-279000.00", "Office Running"),                       # decoy for bank3
    _cb(4, date(2025, 3, 10), "-278500.00", "Procurement of Tyres for Hilux Van"),    # true match for bank3
    _cb(5, date(2025, 4, 28), "-14033651.87", "Ad-hoc staff salary - May allowance"),   # ambiguous w/ 6
    _cb(6, date(2025, 5, 28), "-13951498.53", "Ad-hoc staff salary - June allowance"),  # ambiguous w/ 5
    _cb(7, date(2025, 1, 20), "-77000.00", "Maintenance - SUNRISE EQUIPMENT REPAIRS 2025-01"),
    _cb(8, date(2025, 1, 21), "-77000.00", "Maintenance - SUNRISE EQUIPMENT REPAIRS 2025-01 (DUP)"),
    _cb(9, date(2025, 6, 1), "0.00", "Transfer from Adhoc allowance"),                # zero-total trap
    _cb(10, date(2025, 9, 1), "-45000.00", "Data Subscription"),
    _cb(11, date(2025, 9, 29), "-500000.00", "Generator Fuel Site A supply"),          # amount-collision true match
    _cb(12, date(2025, 10, 2), "-500000.00", "Security Vote Zone B disbursement"),     # amount-collision true match
]

BANK = [
    _bank(0, date(2025, 1, 10), "-13743926.49", "FT INSTRUCTION"),                                   # rounding, true=cb0
    _bank(1, date(2025, 1, 16), "-114060.00", "Acct Maint Charges"),                                 # true=cb1
    _bank(2, date(2025, 4, 10), "-950000.00", "PAYMENT REF TXN88217X BOREHOLE"),                     # ref-token across 70d, true=cb2
    _bank(3, date(2025, 3, 11), "-278500.00", "Procurement of Tyres Hilux Van"),                     # true=cb4, decoy=cb3
    _bank(4, date(2025, 5, 6), "-13980000.00", "NIPAMNT-2025050612345678901-99"),                    # ambiguous: cb5 or cb6
    _bank(5, date(2025, 1, 22), "-77000.00", "COMM - Maintenance Sunrise Equipment"),                 # dup: cb7 or cb8
    _bank(6, date(2025, 6, 2), "-50.00", "ELECTRONIC MONEY TRANSFER LEVY"),                          # standalone (regression trap)
    _bank(7, date(2025, 8, 15), "-635000.00", "RANDOM ONE-OFF PAYMENT TO VENDOR XYZ CORP"),          # standalone
    _bank(8, date(2025, 2, 2), "-144.00", "SMS ALERT CHARGES"),                                       # standalone
    _bank(9, date(2025, 9, 2), "-44980.00", "SUBSCRIPTION DATA PAYMENT MONTHLY"),                    # true=cb10
    _bank(10, date(2025, 10, 1), "-500000.00", "Payment for Generator Fuel - Site A"),               # true=cb11 (amount collides w/ 11,12)
    _bank(11, date(2025, 10, 3), "-500000.00", "Payment for Security Vote - Zone B"),                 # true=cb12 (amount collides w/ 10,12)
    _bank(12, date(2025, 11, 1), "-500000.00", "Unidentified Wire Transfer"),                        # standalone (amount collides w/ 10,11)
]

# ground truth: bank row_index -> set of acceptable cashbook row_indices, or
# an empty set meaning "no real match exists at all".
GROUND_TRUTH = {
    0: {0}, 1: {1}, 2: {2}, 3: {4}, 4: {5, 6}, 5: {7, 8},
    6: set(), 7: set(), 8: set(), 9: {10}, 10: {11}, 11: {12}, 12: set(),
}


# --- the "before": the ad-hoc script actually used earlier this session -----

def old_find_candidates(bank_lines, cb_rows):
    """Reconstruction of the pre-scoring approach: closest amount within a
    5%/45-day window, no text, no reference tokens, no fee awareness. Always
    0 or exactly 1 result - it never disambiguates."""
    out = {}
    for ln in bank_lines:
        best, best_diff = None, None
        for r in cb_rows:
            if r.total == 0 or not (ln.date and r.date):
                continue
            if abs((ln.date - r.date).days) > 45:
                continue
            diff = abs(ln.amount - r.total)
            if diff / abs(r.total) > Decimal("0.05"):
                continue
            if best is None or diff < best_diff:
                best, best_diff = r, diff
        out[ln.row_index] = [best.row_index] if best is not None else []
    return out


def new_find_candidates(bank_lines, cb_rows):
    result = MatchResult(matches=[], unmatched_bank=[l.row_index for l in bank_lines],
                         unmatched_cashbook=[r.row_index for r in cb_rows])
    sets = find_jev_candidates(bank_lines, cb_rows, result)
    return {s.bank_line.row_index: [r.row_index for r, _ in s.candidates] for s in sets}


def _score(predictions: dict) -> dict:
    tp = fp = fn = tn = 0
    for bank_idx, truth in GROUND_TRUTH.items():
        preds = set(predictions.get(bank_idx, []))
        if not truth:                                   # no real match exists
            if not preds:
                tn += 1
            else:
                fp += len(preds)                          # every suggestion here is wrong
        else:                                             # a real match exists
            hits = preds & truth
            if hits:
                tp += 1
                fp += len(preds - truth)                  # any OTHER suggestion alongside the right one
            else:
                fn += 1
                fp += len(preds)                           # wrong guess(es), missed the true one
    precision = tp / (tp + fp) if (tp + fp) else float("nan")
    recall = tp / (tp + fn) if (tp + fn) else float("nan")
    correct = tp + tn
    accuracy = correct / len(GROUND_TRUTH)
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "precision": precision, "recall": recall, "accuracy": accuracy}


def test_new_scorer_beats_the_old_script_on_the_labeled_set():
    old_preds = old_find_candidates(BANK, CASHBOOK)
    new_preds = new_find_candidates(BANK, CASHBOOK)

    old_stats = _score(old_preds)
    new_stats = _score(new_preds)

    print("\nOLD (closest-amount script):", old_stats)
    print("NEW (find_jev_candidates):  ", new_stats)

    # Measured on this set: old precision=0.78 recall=0.78 accuracy=0.77;
    # new precision=0.64 recall=1.00 accuracy=0.92. Precision genuinely
    # drops - traced to the N500k amount-collision trap, where identical
    # amount + close date clears the 0.65 cutoff even at zero text overlap,
    # so both same-amount "twins" get offered instead of one. That's an
    # accepted, understood tradeoff for a layer that hands off to Jev's
    # disambiguation (pick_best_candidate) rather than deciding alone: a
    # missed true match (recall) can never be recovered downstream, an
    # extra candidate can be filtered by Jev. Recall and accuracy are the
    # bar this layer is actually built to clear, not raw precision.
    assert new_stats["recall"] >= old_stats["recall"]
    assert new_stats["accuracy"] >= old_stats["accuracy"]

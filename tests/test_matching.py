"""Matching engine tests — Tier 1 exact + the partition invariant."""
import glob
from datetime import date
from decimal import Decimal

import pytest

from oyorecon.config import DATA_DIR
from oyorecon.dates import period_key
from oyorecon.models import BankLine, CashbookEntry
from oyorecon.matching import (
    CashbookRow, MatchResult, cashbook_rows, check_partition, find_jev_candidates,
    known_fee_label, match_exact, match_grouped, reconcile, score_candidate,
)


@pytest.fixture(autouse=True)
def _isolate_candidate_score_log(tmp_path, monkeypatch):
    """Mirrors jev.py's confidence-log isolation fixture — without this,
    mocked/synthetic amounts in these tests write straight into the real
    output/candidate_score_log.jsonl, contaminating the evidence it exists
    to collect."""
    import oyorecon.matching as matching_mod
    monkeypatch.setattr(matching_mod, "CANDIDATE_SCORE_LOG_PATH",
                        tmp_path / "candidate_score_log.jsonl")


def _bank(idx, d, amt, narr=""):
    return BankLine(idx, 0, d, f"T{idx}", narr, Decimal(amt), None)


# --- synthetic (precise) -----------------------------------------------------
def test_exact_match_and_partition():
    bank = [
        _bank(0, date(2025, 1, 10), "-557280.00"),   # matches row 0
        _bank(1, date(2025, 1, 15), "-3700000.00"),  # matches row 1
        _bank(2, date(2025, 1, 20), "-12345.00"),    # no match
    ]
    rows = [
        cashbook_rows([CashbookEntry(0, date(2025, 1, 10), "Pub", "Fund",
                                     Decimal("-557280.00"), row_total=Decimal("-557280.00"))])[0],
        cashbook_rows([CashbookEntry(1, date(2025, 1, 14), "Data", "DATA",
                                     Decimal("-3700000.00"), row_total=Decimal("-3700000.00"))])[0],
    ]
    res = match_exact(bank, rows)
    assert len(res.matches) == 2
    assert res.unmatched_bank == [2]
    assert res.unmatched_cashbook == []
    assert check_partition(res, bank, rows)


def test_amount_blocking_prevents_wrong_amount_match():
    bank = [_bank(0, date(2025, 1, 10), "-100.00")]
    rows = cashbook_rows([CashbookEntry(0, date(2025, 1, 10), "x", "c",
                                        Decimal("-200.00"), row_total=Decimal("-200.00"))])
    res = match_exact(bank, rows)
    assert res.matches == []
    assert res.unmatched_bank == [0] and res.unmatched_cashbook == [0]


def test_date_window_respected():
    bank = [_bank(0, date(2025, 2, 1), "-500.00")]   # 30 days after cashbook
    rows = cashbook_rows([CashbookEntry(0, date(2025, 1, 1), "x", "c",
                                        Decimal("-500.00"), row_total=Decimal("-500.00"))])
    assert match_exact(bank, rows, window=3).matches == []     # outside window
    assert len(match_exact(bank, rows, window=40).matches) == 1  # inside window


def test_grouped_n_cashbook_to_one_bank():
    bank = [_bank(0, date(2025, 1, 12), "15000.00", "TRF VALUE PAYMENT ALPHA")]
    ents = [
        CashbookEntry(0, date(2025, 1, 10), "Alpha receipt 1", "c", Decimal("5000.00"), row_total=Decimal("5000.00")),
        CashbookEntry(1, date(2025, 1, 11), "Alpha receipt 2", "c", Decimal("4000.00"), row_total=Decimal("4000.00")),
        CashbookEntry(2, date(2025, 1, 11), "Alpha receipt 3", "c", Decimal("6000.00"), row_total=Decimal("6000.00")),
    ]
    rows = cashbook_rows(ents)
    t1 = match_exact(bank, rows, window=5)
    t2 = match_grouped(bank, rows, t1, window=10, cap=8)
    assert t2.summary() == {"matches": 1, "unmatched_bank": 0, "unmatched_cashbook": 0}
    assert t2.matches[0].cardinality == "N:1"
    assert t2.matches[0].method == "GROUPED"
    assert t2.matches[0].score < Decimal("1.0")
    assert check_partition(t2, bank, rows)


def test_grouped_rejects_cross_month_amount_coincidence():
    # A March payment whose amount equals two unrelated rows from January and
    # April. Each leg is individually within 60 days of March (Jan 20 is 57
    # days back, Apr 5 is 18 days ahead), and they share a payee token — but
    # Jan→Apr is 75 days apart, so the GROUP span gate must refuse it.
    bank = [_bank(0, date(2025, 3, 18), "-193000.00", "FT IFO GAMMA VENDOR")]
    ents = [
        CashbookEntry(0, date(2025, 1, 20), "Gamma jan row", "c", Decimal("-77000.00"), row_total=Decimal("-77000.00")),
        CashbookEntry(1, date(2025, 4, 5), "Gamma apr row", "c", Decimal("-58000.00"), row_total=Decimal("-58000.00")),
        CashbookEntry(2, date(2025, 3, 1), "Gamma mar row", "c", Decimal("-58000.00"), row_total=Decimal("-58000.00")),
    ]
    rows = cashbook_rows(ents)
    t1 = match_exact(bank, rows, window=5)
    t2 = match_grouped(bank, rows, t1, window=60, cap=8)
    assert t2.summary() == {"matches": 0, "unmatched_bank": 1, "unmatched_cashbook": 3}


def test_grouped_without_payee_overlap_is_refused():
    # Same-month, but the cashbook rows name a different entity entirely. The
    # payee gate must refuse it too.
    bank = [_bank(0, date(2025, 1, 12), "15000.00", "TRF VALUE PAYMENT BETA")]
    ents = [
        CashbookEntry(0, date(2025, 1, 10), "Gamma receipt 1", "c", Decimal("5000.00"), row_total=Decimal("5000.00")),
        CashbookEntry(1, date(2025, 1, 11), "Gamma receipt 2", "c", Decimal("4000.00"), row_total=Decimal("4000.00")),
        CashbookEntry(2, date(2025, 1, 11), "Gamma receipt 3", "c", Decimal("6000.00"), row_total=Decimal("6000.00")),
    ]
    rows = cashbook_rows(ents)
    t1 = match_exact(bank, rows, window=5)
    t2 = match_grouped(bank, rows, t1, window=10, cap=8)
    assert t2.summary() == {"matches": 0, "unmatched_bank": 1, "unmatched_cashbook": 3}


def test_carry_forward_across_month_boundary():
    # cheque written 28 Jan, clears 3 Feb (6 days) — tight window misses, wide catches
    bank = [_bank(0, date(2025, 2, 3), "-90000.00", "cheque cleared")]
    rows = cashbook_rows([CashbookEntry(0, date(2025, 1, 28), "cheque", "Fund",
                                        Decimal("-90000.00"), row_total=Decimal("-90000.00"))])
    assert match_exact(bank, rows, window=3).matches == []   # same-period pass misses
    res = reconcile(bank, rows)                               # full reconcile catches it
    assert len(res.matches) == 1
    assert check_partition(res, bank, rows)


# --- real data ---------------------------------------------------------------
from pathlib import Path
_has = bool(glob.glob(str(DATA_DIR / "*.pdf")))
_is_synthetic = (DATA_DIR / "Bank Statement - Synthetic 2025.pdf").exists()


@pytest.mark.skipif(not _has or _is_synthetic, reason="no real sample data (synthetic set loaded)")
def test_real_january_partition_and_known_match():
    from oyorecon.pipeline import ingest
    b = ingest(DATA_DIR)
    bank = [l for l in b.statement_lines if period_key(l.date) == "2025-01"]
    rows = [r for r in cashbook_rows(b.cashbook.entries)
            if r.date and period_key(r.date) == "2025-01"]
    res = match_exact(bank, rows)
    assert check_partition(res, bank, rows)
    assert len(res.matches) >= 5
    # the unambiguous Publication-in-Tribune payment must match
    amounts = {m.amount for m in res.matches}
    assert Decimal("-557280.00") in amounts


@pytest.mark.skipif(not _has or _is_synthetic, reason="no real sample data (synthetic set loaded)")
def test_real_full_reconcile_partition_holds():
    from oyorecon.pipeline import ingest
    b = ingest(DATA_DIR)
    rows = cashbook_rows(b.cashbook.entries)
    res = reconcile(b.statement_lines, rows)
    # the invariant must hold across the whole year, every line accounted for
    assert check_partition(res, b.statement_lines, rows)
    assert len(res.matches) >= 40


# --- candidate scoring for Jev (not a match tier) ----------------------------

def _cb(idx, d, amt, desc=""):
    return CashbookRow(row_index=idx, date=d, description=desc, total=Decimal(amt))


def test_known_fee_label_recognizes_real_fixed_fees():
    # grounded in the real data: 625 real COMM lines, every one exactly N25 or N50
    assert known_fee_label(Decimal("25.00"), Decimal("-77000.00")) == "fixed_fee_25.00"
    assert known_fee_label(Decimal("-50.00"), Decimal("-77000.00")) == "fixed_fee_50.00"
    assert known_fee_label(Decimal("1234.56"), Decimal("-77000.00")) is None


def test_known_fee_label_rejects_zero_base():
    """Real-data bug: a N50 EMTL fee scored a 'perfect' match against a
    cashbook row totaling N0.00 - a fee can't explain a gap from nothing."""
    assert known_fee_label(Decimal("50.00"), Decimal("0.00")) is None


def test_reference_tokens_require_a_digit_not_just_a_long_word():
    """Real-data bug: 'TRANSFER' (8 letters, no digit) was extracted as a
    reference token and paired an EMTL fee against an unrelated cashbook row
    purely because both narrations happened to say 'transfer' somewhere."""
    from oyorecon.matching import _extract_reference_tokens
    assert _extract_reference_tokens("ELECTRONIC MONEY TRANSFER LEVY") == set()
    assert _extract_reference_tokens("Transfer from Adhoc allowance") == set()
    assert _extract_reference_tokens("PAYMENT REF TXN991A2025X") == {"TXN991A2025X"}


def test_find_jev_candidates_does_not_pair_fee_against_zero_total_row():
    """The exact real pairing that exposed both bugs together."""
    bank = [_bank(0, date(2025, 1, 8), "-50.00",
                  "ELECTRONIC MONEY TRANSFER LEVY 1 TRANS: 08-JAN-25")]
    rows = [_cb(0, date(2025, 1, 3), "0.00", "Transfer from Adhoc allowance")]
    result = MatchResult(matches=[], unmatched_bank=[0], unmatched_cashbook=[0])
    sets = find_jev_candidates(bank, rows, result)
    assert sets[0].candidates == []


def test_score_candidate_high_for_tight_real_style_pair():
    # the real rounding case found in testing: 1 day apart, N0.02 off, matching text
    bank = _bank(0, date(2025, 1, 10), "-13743926.49", "Payment of Adhoc staff January 2025 Allowance")
    cb = _cb(0, date(2025, 1, 9), "-13743926.51", "Payment of Adhoc staff January 2025 Allowance")
    score = score_candidate(bank, cb)
    assert score >= settings_cutoff()


def test_score_candidate_low_for_coincidental_pair():
    bank = _bank(0, date(2025, 1, 10), "-0.75", "VAT - OKOLOCHA CHIAMAKA JO")
    cb = _cb(0, date(2025, 5, 15), "0.00", "Transfer from Adhoc allowance")
    score = score_candidate(bank, cb)
    assert score < settings_cutoff()


def settings_cutoff():
    from oyorecon.config import settings
    return settings.match.candidate_score_cutoff


def test_find_jev_candidates_buckets_zero_one_two():
    bank = [
        _bank(0, date(2025, 1, 10), "-13743926.49", "Payment of Adhoc staff January 2025 Allowance"),  # -> 1
        _bank(1, date(2025, 3, 12), "-1035000.00", "TRANSFER"),                                        # -> 2
        _bank(2, date(2025, 6, 1), "-999999.99", "TOTALLY UNRELATED NARRATION XYZ"),                   # -> 0
    ]
    rows = [
        _cb(0, date(2025, 1, 9), "-13743926.51", "Payment of Adhoc staff January 2025 Allowance"),
        _cb(1, date(2025, 3, 13), "-1045000.00", "Office Running"),
        _cb(2, date(2025, 3, 14), "-1045000.00", "Overpayment by bank to ECBIR"),
    ]
    result = MatchResult(matches=[], unmatched_bank=[0, 1, 2], unmatched_cashbook=[0, 1, 2])
    sets = find_jev_candidates(bank, rows, result)
    by_bank = {s.bank_line.row_index: s for s in sets}

    assert len(by_bank[0].candidates) == 1
    assert len(by_bank[1].candidates) == 2       # the real ambiguous case: two equally-plausible rows
    assert len(by_bank[2].candidates) == 0        # nothing plausible at all -> standalone


def test_find_jev_candidates_matches_on_shared_reference_token_beyond_date_window():
    # a reference number ties two records together even ~200 days apart -
    # the normal amount+date net alone would never find this pair
    bank = [_bank(0, date(2025, 1, 10), "-50000.00", "PAYMENT REF TXN991A2025X")]
    rows = [_cb(0, date(2025, 8, 1), "-50000.00", "Contractor payment TXN991A2025X settled")]
    result = MatchResult(matches=[], unmatched_bank=[0], unmatched_cashbook=[0])
    sets = find_jev_candidates(bank, rows, result)
    assert len(sets[0].candidates) == 1
    assert sets[0].candidates[0][0].row_index == 0


def test_find_jev_candidates_never_touches_the_match_result():
    bank = [_bank(0, date(2025, 1, 10), "-13743926.49", "Payment of Adhoc staff January 2025 Allowance")]
    rows = [_cb(0, date(2025, 1, 9), "-13743926.51", "Payment of Adhoc staff January 2025 Allowance")]
    result = MatchResult(matches=[], unmatched_bank=[0], unmatched_cashbook=[0])
    find_jev_candidates(bank, rows, result)
    assert result.matches == [] and result.unmatched_bank == [0] and result.unmatched_cashbook == [0]


def test_score_candidate_logs_every_score(monkeypatch, tmp_path):
    import json
    import oyorecon.matching as matching_mod
    log_path = tmp_path / "log.jsonl"
    monkeypatch.setattr(matching_mod, "CANDIDATE_SCORE_LOG_PATH", log_path)

    bank = _bank(0, date(2025, 1, 10), "-0.75", "VAT - OKOLOCHA CHIAMAKA JO")
    cb = _cb(0, date(2025, 5, 15), "0.00", "Transfer from Adhoc allowance")
    score_candidate(bank, cb)   # a LOW score - must still be logged

    lines = log_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["bank_row"] == 0 and entry["cb_row"] == 0 and "score" in entry and "ts" in entry

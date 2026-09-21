"""Jev client tests — no live calls. Verifies the degrade-safe fallback and
the response parsing against the shape confirmed live on 2026-09-21
(POST /api/v1/systemone, model jev-1.13)."""
import json
from decimal import Decimal

import pytest

import oyorecon.jev as jev
from oyorecon.config import settings


@pytest.fixture(autouse=True)
def _isolate_confidence_log(tmp_path, monkeypatch):
    """Every test in this file mocks httpx.post but not necessarily the log
    path — without this, mocked test fixture values (like the noul=0.03 used
    below) leak straight into the real output/jev_confidence_log.jsonl,
    contaminating the exact evidence this log exists to collect. Applies to
    every test automatically, including future ones, rather than requiring
    each test to remember to redirect it."""
    monkeypatch.setattr(jev, "CONFIDENCE_LOG_PATH", tmp_path / "jev_confidence_log.jsonl")


class _FakeResponse:
    def __init__(self, body):
        self._body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self._body


def test_jev_available_reflects_key(monkeypatch):
    monkeypatch.delenv(settings.jev.api_key_env, raising=False)
    assert jev.jev_available() is False
    monkeypatch.setenv(settings.jev.api_key_env, "sk-or-test")
    assert jev.jev_available() is True


def test_classify_without_key_returns_none(monkeypatch):
    monkeypatch.delenv(settings.jev.api_key_env, raising=False)
    result = jev.classify_discrepancy_reason("SAL PYMT J.DOE", "STAFF WAGES",
                                             Decimal("2.00"), 3)
    assert result is None


def test_classify_parses_choice_response(monkeypatch):
    monkeypatch.setenv(settings.jev.api_key_env, "sk-or-test")
    # Real shape, confirmed live 2026-09-21: `choice` is the winning label as
    # a string, `probabilities` carries the full distribution.
    body = {"model": "typesafe/jev-1.13-20260917",
            "answers": {"reason": {"type": "choice", "choice": "timing",
                                    "probabilities": {"rounding": 0.05, "fx": 0.02,
                                                       "timing": 0.85, "duplicate": 0.05,
                                                       "unknown": 0.03},
                                    "confidence": 0.85}}}
    monkeypatch.setattr("httpx.post", lambda *a, **k: _FakeResponse(body))

    result = jev.classify_discrepancy_reason("SAL PYMT J.DOE", "STAFF WAGES",
                                             Decimal("2.00"), 3)
    assert result == {"reason": "timing", "confidence": 0.85, "raw": body}


def test_classify_falls_back_to_probabilities_argmax(monkeypatch):
    """If `choice`/`confidence` are ever absent, fall back to the argmax of
    `probabilities` rather than failing outright."""
    monkeypatch.setenv(settings.jev.api_key_env, "sk-or-test")
    body = {"answers": {"reason": {"type": "choice",
                                    "probabilities": {"rounding": 0.1, "timing": 0.7}}}}
    monkeypatch.setattr("httpx.post", lambda *a, **k: _FakeResponse(body))

    result = jev.classify_discrepancy_reason("SAL PYMT J.DOE", "STAFF WAGES",
                                             Decimal("2.00"), 3)
    assert result == {"reason": "timing", "confidence": 0.7, "raw": body}


def test_classify_degrades_on_unexpected_shape(monkeypatch):
    """The response schema is unverified — a shape we didn't anticipate must
    return None, never raise, until the real contract is confirmed."""
    monkeypatch.setenv(settings.jev.api_key_env, "sk-or-test")
    monkeypatch.setattr("httpx.post", lambda *a, **k: _FakeResponse({"unexpected": True}))

    result = jev.classify_discrepancy_reason("SAL PYMT J.DOE", "STAFF WAGES",
                                             Decimal("2.00"), 3)
    assert result is None


def test_classify_degrades_on_network_error(monkeypatch):
    monkeypatch.setenv(settings.jev.api_key_env, "sk-or-test")

    def boom(*a, **k):
        raise ConnectionError("simulated network failure")
    monkeypatch.setattr("httpx.post", boom)

    result = jev.classify_discrepancy_reason("SAL PYMT J.DOE", "STAFF WAGES",
                                             Decimal("2.00"), 3)
    assert result is None


def test_transaction_type_shares_naming_with_rules_py():
    """bank_charge/direct_credit/reversal/other must match rules.py's own
    category names exactly — a bank-only line and a rule-classified line
    should end up comparable, not two parallel vocabularies for the same
    concept (interest was 'interest_income' here vs 'direct_credit' in
    rules.py before this was reconciled)."""
    from oyorecon.rules import DEFAULT_RULES
    rules_categories = {r["category"] for r in DEFAULT_RULES} | {"other"}
    shared = rules_categories & set(jev.TRANSACTION_TYPE_CRITERIA)
    assert shared == rules_categories  # every rules.py category has a Jev counterpart
    assert "interest_income" not in jev.TRANSACTION_TYPE_CRITERIA
    assert "refund" not in jev.TRANSACTION_TYPE_CRITERIA  # folded into reversal


def test_classify_transaction_type_parses_choice_response(monkeypatch):
    monkeypatch.setenv(settings.jev.api_key_env, "sk-or-test")
    body = {"answers": {"type": {"type": "choice", "choice": "vendor_payment",
                                 "probabilities": {"vendor_payment": 0.8, "other": 0.2},
                                 "confidence": 0.8}}}
    monkeypatch.setattr("httpx.post", lambda *a, **k: _FakeResponse(body))

    result = jev.classify_transaction_type("FT IFO KAYODE GENERAL MERCHANT",
                                           Decimal("-151000.00"))
    assert result == {"type": "vendor_payment", "confidence": 0.8, "raw": body}


def test_classify_transaction_type_without_key_returns_none(monkeypatch):
    monkeypatch.delenv(settings.jev.api_key_env, raising=False)
    result = jev.classify_transaction_type("FT IFO KAYODE GENERAL MERCHANT",
                                           Decimal("-151000.00"))
    assert result is None


# --- cascade stage 1: plausibility (noul + score combined in one call) ------

def test_check_pair_plausible_parses_combined_response(monkeypatch):
    monkeypatch.setenv(settings.jev.api_key_env, "sk-or-test")
    body = {"answers": {
        "plausible": {"type": "noul", "noul": 0.03},
        "match_confidence": {"type": "score", "score": 0.2, "confidence": 0.6,
                             "legend": {"0": "weak_reference_match", "1": "some_similarity",
                                        "2": "strong_similarity", "3": "deterministic_match"},
                             "probabilities": {"0": 0.8, "1": 0.2, "2": 0.0, "3": 0.0}},
    }}
    monkeypatch.setattr("httpx.post", lambda *a, **k: _FakeResponse(body))

    result = jev.check_pair_plausible("VAT - OKOLOCHA CHIAMAKA JO", "Transfer from Adhoc allowance",
                                      Decimal("0.75"), 126)
    assert result == {"plausible": 0.03, "match_score": 0.2, "match_label": "weak_reference_match",
                      "match_confidence": 0.6, "raw": body}


def test_check_pair_plausible_without_key_returns_none(monkeypatch):
    monkeypatch.delenv(settings.jev.api_key_env, raising=False)
    result = jev.check_pair_plausible("A", "B", Decimal("1"), 5)
    assert result is None


def test_check_pair_plausible_degrades_if_either_question_missing(monkeypatch):
    """Both noul and score answers must be present and valid - missing
    either one degrades to None rather than returning a half-complete dict."""
    monkeypatch.setenv(settings.jev.api_key_env, "sk-or-test")
    monkeypatch.setattr("httpx.post", lambda *a, **k: _FakeResponse(
        {"answers": {"plausible": {"type": "noul", "noul": 0.9}}}))  # match_confidence missing
    result = jev.check_pair_plausible("A", "B", Decimal("1"), 5)
    assert result is None


# --- cascade stage 2: disambiguation (choice over candidates) ----------------

def test_pick_best_candidate_parses_choice_response(monkeypatch):
    monkeypatch.setenv(settings.jev.api_key_env, "sk-or-test")
    # The real ambiguity found in testing: one bank TRANSFER, two competing
    # cashbook entries of the same amount.
    body = {"answers": {"best_match": {"type": "choice", "choice": "cb13",
                                       "probabilities": {"cb11": 0.15, "cb13": 0.85},
                                       "confidence": 0.85}}}
    monkeypatch.setattr("httpx.post", lambda *a, **k: _FakeResponse(body))

    candidates = [
        {"id": "cb11", "description": "Overpayment by bank to ECBIR",
         "amount": Decimal("-1045000.00"), "days_apart": 12},
        {"id": "cb13", "description": "Office Running",
         "amount": Decimal("-1045000.00"), "days_apart": 13},
    ]
    result = jev.pick_best_candidate("TRANSFER", Decimal("-1035000.00"), candidates)
    assert result == {"choice": "cb13", "confidence": 0.85, "raw": body}


def test_pick_best_candidate_requires_at_least_two_candidates():
    result = jev.pick_best_candidate("TRANSFER", Decimal("-1035000.00"),
                                     [{"id": "cb11", "description": "x",
                                       "amount": Decimal("1"), "days_apart": 1}])
    assert result is None


def test_needs_human_review_gate():
    """40% floor: below it, surface to a human; at/above it, trust it the
    same way the deterministic matching tiers already auto-apply."""
    assert jev.needs_human_review(0.17) is True   # the real 58/42 disambiguation case
    assert jev.needs_human_review(0.39) is True
    assert jev.needs_human_review(0.40) is False  # exactly at the floor: trusted
    assert jev.needs_human_review(0.96) is False  # the real rounding case


def test_review_tier_three_way_split():
    assert jev.review_tier(0.05) == "unknown"     # below 10%: no usable signal
    assert jev.review_tier(0.09) == "unknown"
    assert jev.review_tier(0.10) == "unsure"      # exactly at 10%: weak lean
    assert jev.review_tier(0.17) == "unsure"      # the real 58/42 disambiguation case
    assert jev.review_tier(0.39) == "unsure"
    assert jev.review_tier(0.40) == "trusted"     # exactly at 40%: auto-apply
    assert jev.review_tier(0.96) == "trusted"     # the real rounding case


def test_review_tier_against_todays_real_confidence_values():
    """Sanity check against every live confidence number collected today
    (synthetic + real OYO data, both well-gated and deliberately-bad pairs).
    Documents the actual split, not an assumption: ~4% of well-gated real
    pairs landed below the 'trusted' floor, vs. ~50% of the deliberately
    coincidental pairings from the "closest amount only" pairing bug."""
    well_gated = [0.83, 0.96, 0.90, 0.87, 0.89, 0.91, 0.94, 0.94, 0.94,
                  0.66, 0.68, 0.73, 0.75, 0.97, 0.97, 0.95, 0.95,
                  0.39, 0.75, 0.83, 0.72, 0.67, 0.65, 0.90]
    bad_pairings = [0.11, 0.38, 0.57, 0.61, 0.97, 0.45, 0.36, 0.17]

    tiers = [jev.review_tier(c) for c in well_gated]
    assert tiers.count("trusted") == 23
    assert tiers.count("unsure") == 1     # the 0.39 case
    assert tiers.count("unknown") == 0

    tiers = [jev.review_tier(c) for c in bad_pairings]
    assert tiers.count("unsure") == 4
    # None of today's observed low scores actually dropped below 10% - even
    # the worst coincidental pairing (0.11) landed in "unsure", not "unknown".
    # That's real, not assumed: the 10% floor hasn't been exercised by
    # anything collected so far, only 40% has.
    assert tiers.count("unknown") == 0


def test_pick_best_candidate_without_key_returns_none(monkeypatch):
    monkeypatch.delenv(settings.jev.api_key_env, raising=False)
    candidates = [
        {"id": "a", "description": "x", "amount": Decimal("1"), "days_apart": 1},
        {"id": "b", "description": "y", "amount": Decimal("1"), "days_apart": 2},
    ]
    result = jev.pick_best_candidate("TRANSFER", Decimal("1"), candidates)
    assert result is None


# --- confidence logging (for calibrating the thresholds later) --------------

def test_classify_logs_confidence_as_valid_jsonl(monkeypatch):
    monkeypatch.setenv(settings.jev.api_key_env, "sk-or-test")
    # CONFIDENCE_LOG_PATH is already redirected to a tmp path by the
    # autouse _isolate_confidence_log fixture above.
    body = {"answers": {"reason": {"type": "choice", "choice": "rounding",
                                   "probabilities": {"rounding": 0.9}, "confidence": 0.9}}}
    monkeypatch.setattr("httpx.post", lambda *a, **k: _FakeResponse(body))
    jev.classify_discrepancy_reason("A", "B", Decimal("0.02"), 1)

    lines = jev.CONFIDENCE_LOG_PATH.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["source"] == "classify_discrepancy_reason"
    assert entry["confidence"] == 0.9
    assert entry["tier"] == "trusted"
    assert "ts" in entry


def test_logging_failure_never_breaks_the_call(monkeypatch, tmp_path):
    """A read-only/unwritable log path must degrade silently -- logging is
    diagnostic, never load-bearing."""
    monkeypatch.setenv(settings.jev.api_key_env, "sk-or-test")
    # Point the log at a path whose parent can't exist (a file, not a dir),
    # so mkdir/open both fail no matter the OS or permissions model.
    bogus_dir = tmp_path / "not_a_directory"
    bogus_dir.write_text("x")
    monkeypatch.setattr(jev, "CONFIDENCE_LOG_PATH", bogus_dir / "log.jsonl")

    body = {"answers": {"reason": {"type": "choice", "choice": "rounding",
                                   "probabilities": {"rounding": 0.9}, "confidence": 0.9}}}
    monkeypatch.setattr("httpx.post", lambda *a, **k: _FakeResponse(body))

    result = jev.classify_discrepancy_reason("A", "B", Decimal("0.02"), 1)
    assert result == {"reason": "rounding", "confidence": 0.9, "raw": body}


# --- score_duplicate_risk ----------------------------------------------------

def test_score_duplicate_risk_parses_score_response(monkeypatch):
    monkeypatch.setenv(settings.jev.api_key_env, "sk-or-test")
    body = {"answers": {"duplicate_risk": {
        "type": "score", "score": 2.9, "confidence": 0.88,
        "legend": {"0": "unique_transaction", "1": "similar_but_distinct",
                  "2": "likely_duplicate", "3": "exact_duplicate"},
        "probabilities": {"0": 0.0, "1": 0.0, "2": 0.1, "3": 0.9},
    }}}
    monkeypatch.setattr("httpx.post", lambda *a, **k: _FakeResponse(body))

    result = jev.score_duplicate_risk(
        "Maintenance - SUNRISE EQUIPMENT REPAIRS 2025-01 (DUP)", Decimal("-77000.00"),
        [{"narration": "Maintenance - SUNRISE EQUIPMENT REPAIRS 2025-01",
          "amount": Decimal("-77000.00"), "date": "2025-01-20"}])
    assert result == {"score": 2.9, "label": "exact_duplicate", "confidence": 0.88, "raw": body}


def test_score_duplicate_risk_without_history_returns_none():
    result = jev.score_duplicate_risk("X", Decimal("1"), [])
    assert result is None


def test_score_duplicate_risk_without_key_returns_none(monkeypatch):
    monkeypatch.delenv(settings.jev.api_key_env, raising=False)
    result = jev.score_duplicate_risk("X", Decimal("1"),
                                      [{"narration": "Y", "amount": Decimal("1"), "date": "2025-01-01"}])
    assert result is None


# --- score_narration_quality --------------------------------------------------

def test_score_narration_quality_parses_score_response(monkeypatch):
    monkeypatch.setenv(settings.jev.api_key_env, "sk-or-test")
    body = {"answers": {"quality": {
        "type": "score", "score": 0.1, "confidence": 0.95,
        "legend": {"0": "no_useful_identifiers", "1": "partial_identifiers",
                  "2": "clear_identifiers", "3": "fully_identified"},
        "probabilities": {"0": 0.95, "1": 0.05, "2": 0.0, "3": 0.0},
    }}}
    monkeypatch.setattr("httpx.post", lambda *a, **k: _FakeResponse(body))

    result = jev.score_narration_quality("WIRE IN TRN: 000000000000 /NONREF/")
    assert result == {"score": 0.1, "label": "no_useful_identifiers",
                      "confidence": 0.95, "raw": body}


def test_score_narration_quality_without_key_returns_none(monkeypatch):
    monkeypatch.delenv(settings.jev.api_key_env, raising=False)
    result = jev.score_narration_quality("X")
    assert result is None


# --- classify_overpayment -----------------------------------------------------

def test_classify_overpayment_parses_choice_response(monkeypatch):
    monkeypatch.setenv(settings.jev.api_key_env, "sk-or-test")
    body = {"answers": {"overpayment_reason": {
        "type": "choice", "choice": "refund_due",
        "probabilities": {"refund_due": 0.7, "data_entry_error": 0.2,
                          "advance_for_future_period": 0.05, "unexplained_overpayment": 0.05},
        "confidence": 0.7,
    }}}
    monkeypatch.setattr("httpx.post", lambda *a, **k: _FakeResponse(body))

    result = jev.classify_overpayment("Overpayment by bank to ECBIR",
                                      Decimal("-1000000.00"), Decimal("-1045000.00"))
    assert result == {"reason": "refund_due", "confidence": 0.7, "raw": body}


def test_classify_overpayment_without_key_returns_none(monkeypatch):
    monkeypatch.delenv(settings.jev.api_key_env, raising=False)
    result = jev.classify_overpayment("X", Decimal("1"), Decimal("2"))
    assert result is None


# --- batched calls (one request, multiple questions) -------------------------

def test_evaluate_pair_parses_all_four_answers_from_one_call(monkeypatch):
    monkeypatch.setenv(settings.jev.api_key_env, "sk-or-test")
    calls = []
    body = {"answers": {
        "plausible": {"type": "noul", "noul": 0.9},
        "match_confidence": {"type": "score", "score": 2.6, "confidence": 0.6,
                             "legend": {"0": "weak_reference_match", "1": "some_similarity",
                                        "2": "strong_similarity", "3": "deterministic_match"},
                             "probabilities": {"0": 0.0, "1": 0.0, "2": 0.4, "3": 0.6}},
        "reason": {"type": "choice", "choice": "rounding",
                  "probabilities": {"rounding": 0.9}, "confidence": 0.9},
        "recommendation": {"type": "choice", "choice": "post_to_cashbook",
                           "probabilities": {"post_to_cashbook": 0.85}, "confidence": 0.85},
    }}

    def fake_post(url, **kwargs):
        calls.append(kwargs)
        return _FakeResponse(body)
    monkeypatch.setattr("httpx.post", fake_post)

    result = jev.evaluate_pair("A", "B", Decimal("0.02"), 1)
    assert len(calls) == 1  # one request, not four
    assert set(calls[0]["json"]["questions"]) == {"plausible", "match_confidence", "reason", "recommendation"}
    assert result == {
        "plausible": 0.9, "match_score": 2.6, "match_label": "deterministic_match",
        "match_confidence": 0.6, "reason": "rounding", "reason_confidence": 0.9,
        "recommendation": "post_to_cashbook", "recommendation_confidence": 0.85, "raw": body,
    }


def test_evaluate_pair_degrades_if_any_answer_missing(monkeypatch):
    monkeypatch.setenv(settings.jev.api_key_env, "sk-or-test")
    monkeypatch.setattr("httpx.post", lambda *a, **k: _FakeResponse(
        {"answers": {"plausible": {"type": "noul", "noul": 0.9}}}))  # the other three missing
    result = jev.evaluate_pair("A", "B", Decimal("0.02"), 1)
    assert result is None


def test_recommendation_criteria_matches_accountant_vocabulary_exactly():
    """RECOMMENDATION_CRITERIA must be usable by _Office.resolve() with zero
    translation - if this ever drifts from accountant.py's own vocabulary,
    a Jev-proposed recommendation could fail validation there."""
    from oyorecon.accountant import _RECOMMENDATIONS
    assert set(jev.RECOMMENDATION_CRITERIA) == set(_RECOMMENDATIONS)


def test_evaluate_pair_without_key_returns_none(monkeypatch):
    monkeypatch.delenv(settings.jev.api_key_env, raising=False)
    result = jev.evaluate_pair("A", "B", Decimal("1"), 1)
    assert result is None


def test_evaluate_bank_only_parses_both_answers_from_one_call(monkeypatch):
    monkeypatch.setenv(settings.jev.api_key_env, "sk-or-test")
    calls = []
    body = {"answers": {
        "quality": {"type": "score", "score": 1.9, "confidence": 0.7,
                   "legend": {"0": "no_useful_identifiers", "1": "partial_identifiers",
                              "2": "clear_identifiers", "3": "fully_identified"},
                   "probabilities": {"0": 0.0, "1": 0.1, "2": 0.7, "3": 0.2}},
        "type": {"type": "choice", "choice": "vendor_payment",
                "probabilities": {"vendor_payment": 0.8}, "confidence": 0.8},
    }}

    def fake_post(url, **kwargs):
        calls.append(kwargs)
        return _FakeResponse(body)
    monkeypatch.setattr("httpx.post", fake_post)

    result = jev.evaluate_bank_only("FT IFO KAYODE GENERAL MERCHANT", Decimal("-151000.00"))
    assert len(calls) == 1
    assert set(calls[0]["json"]["questions"]) == {"quality", "type"}
    assert result == {
        "quality_score": 1.9, "quality_label": "clear_identifiers", "quality_confidence": 0.7,
        "type": "vendor_payment", "type_confidence": 0.8, "raw": body,
    }


def test_evaluate_bank_only_without_key_returns_none(monkeypatch):
    monkeypatch.delenv(settings.jev.api_key_env, raising=False)
    result = jev.evaluate_bank_only("X", Decimal("1"))
    assert result is None


# --- Phase 5: audit_explanation (does the evidence support the conclusion) --

def test_audit_explanation_parses_noul_response(monkeypatch):
    monkeypatch.setenv(settings.jev.api_key_env, "sk-or-test")
    body = {"answers": {"supported": {"type": "noul", "noul": 0.85}}}
    monkeypatch.setattr("httpx.post", lambda *a, **k: _FakeResponse(body))

    result = jev.audit_explanation("rounding", "Jev matched this against cb[4] — rounding, 96%",
                                   "post_to_cashbook")
    assert result == {"supported": 0.85, "raw": body}


def test_audit_explanation_without_key_returns_none(monkeypatch):
    monkeypatch.delenv(settings.jev.api_key_env, raising=False)
    result = jev.audit_explanation("other", "vague guess", "research")
    assert result is None


# --- audit_explanation_corroborated (second independent call, cross-checked) -

def test_audit_explanation_corroborated_averages_when_calls_agree(monkeypatch):
    """Both calls land in 'trusted' (>=40%) -- agreement, supported = the
    weaker of the two (never the more flattering one)."""
    monkeypatch.setenv(settings.jev.api_key_env, "sk-or-test")
    bodies = [{"answers": {"supported": {"type": "noul", "noul": 0.9}}},
             {"answers": {"supported": {"type": "noul", "noul": 0.7}}}]
    calls = iter(bodies)
    monkeypatch.setattr("httpx.post", lambda *a, **k: _FakeResponse(next(calls)))

    result = jev.audit_explanation_corroborated("rounding", "solid evidence", "post_to_cashbook")
    assert result["agreement"] is True
    assert result["supported"] == 0.7   # the weaker of 0.9/0.7
    assert result["first"] == 0.9 and result["second"] == 0.7


def test_audit_explanation_corroborated_flags_disagreement_instead_of_averaging(monkeypatch):
    """One call trusted (90%), the other unknown (5%) -- different tiers, so
    this must NOT quietly average to a misleadingly-confident 47.5%."""
    monkeypatch.setenv(settings.jev.api_key_env, "sk-or-test")
    bodies = [{"answers": {"supported": {"type": "noul", "noul": 0.9}}},
             {"answers": {"supported": {"type": "noul", "noul": 0.05}}}]
    calls = iter(bodies)
    monkeypatch.setattr("httpx.post", lambda *a, **k: _FakeResponse(next(calls)))

    result = jev.audit_explanation_corroborated("rounding", "thin evidence", "post_to_cashbook")
    assert result["agreement"] is False
    assert result["supported"] is None
    assert result["first"] == 0.9 and result["second"] == 0.05


def test_audit_explanation_corroborated_none_if_either_call_fails(monkeypatch):
    monkeypatch.setenv(settings.jev.api_key_env, "sk-or-test")
    bodies = [{"answers": {"supported": {"type": "noul", "noul": 0.9}}},
             {"unexpected": True}]
    calls = iter(bodies)
    monkeypatch.setattr("httpx.post", lambda *a, **k: _FakeResponse(next(calls)))

    result = jev.audit_explanation_corroborated("rounding", "evidence", "post_to_cashbook")
    assert result is None


def test_audit_explanation_corroborated_without_key_returns_none(monkeypatch):
    monkeypatch.delenv(settings.jev.api_key_env, raising=False)
    result = jev.audit_explanation_corroborated("other", "vague guess", "research")
    assert result is None

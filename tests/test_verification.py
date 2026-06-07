"""Verification gate tests — proves the gate catches hallucinated numbers and
malformed output BEFORE any AI is trusted. No live AI calls."""
from decimal import Decimal

from oyorecon.facts import Facts
from oyorecon.verification import verify


def _facts_with(*values):
    f = Facts()
    f.figures = [{"label": f"fig{i}", "value": str(Decimal(v))} for i, v in enumerate(values)]
    return f


def test_grounded_observation_passes():
    facts = _facts_with("16410275.07", "13793926.48")
    ai = {
        "observations": [
            {"title": "salary mismatch",
             "detail": "payroll ₦16,410,275.07 vs sent ₦13,793,926.48",
             "cited_figures": ["16410275.07", "13793926.48"]},
        ],
        "questions": [{"question": "which is authoritative?"}],
    }
    res = verify(ai, facts)
    assert res.passed
    assert len(res.verified) == 1
    assert not res.unverified


def test_hallucinated_number_is_caught():
    facts = _facts_with("16410275.07")
    ai = {
        "observations": [
            {"title": "made up", "detail": "the gap is ₦99,999,999.00",
             "cited_figures": ["99,999,999.00"]},
        ],
        "questions": [],
    }
    res = verify(ai, facts)
    assert not res.passed
    assert res.unverified
    assert "99,999,999.00" in res.unverified[0][1]
    assert "NOT in the provided facts" in res.feedback


def test_mixed_some_pass_some_fail():
    facts = _facts_with("100.00", "200.00")
    ai = {"observations": [
        {"title": "good", "detail": "₦100.00 is real", "cited_figures": ["100.00"]},
        {"title": "bad", "detail": "₦500.00 is fake", "cited_figures": ["500.00"]},
    ], "questions": []}
    res = verify(ai, facts)
    assert not res.passed
    assert len(res.verified) == 1
    assert len(res.unverified) == 1


def test_malformed_output_rejected():
    facts = _facts_with("100.00")
    res = verify({"observations": "not a list"}, facts)
    assert not res.passed
    assert res.structural_errors


def test_years_and_counts_not_flagged():
    # plain integers (years, staff counts) must NOT be treated as money figures
    facts = _facts_with("100.00")
    ai = {"observations": [
        {"title": "ok", "detail": "in 2025 there were 468 staff; total ₦100.00",
         "cited_figures": ["100.00"]},
    ], "questions": []}
    res = verify(ai, facts)
    assert res.passed

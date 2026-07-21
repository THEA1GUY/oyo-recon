"""AI verify->correct loop tests, using an injected fake proposer (no live calls).
Proves the loop self-corrects within 2 runs and flags what stays ungrounded."""
import pytest

# `ai.run_analysis` — the verify->correct loop this file covers — was removed
# from the codebase. The tests are kept (not deleted) because the behaviour they
# describe (self-correct within two attempts, flag figures that stay ungrounded)
# is exactly what the agent design calls for; restore the function and drop this
# skip to bring them back.
pytest.skip("ai.run_analysis was removed; see note above", allow_module_level=True)

from decimal import Decimal

from oyorecon.ai import run_analysis
from oyorecon.facts import Facts


def _facts(*values):
    f = Facts()
    f.figures = [{"label": f"f{i}", "value": str(Decimal(v))} for i, v in enumerate(values)]
    return f


def test_loop_corrects_on_second_attempt():
    facts = _facts("100.00", "200.00")
    calls = {"n": 0}

    def proposer(facts_dict, feedback):
        calls["n"] += 1
        if calls["n"] == 1:                       # first try: hallucinate
            return {"observations": [
                {"title": "x", "detail": "gap is ₦999.00", "cited_figures": ["999.00"]}],
                "questions": []}
        assert feedback and "999.00" in feedback   # got grounded feedback
        return {"observations": [                  # second try: corrected
            {"title": "x", "detail": "gap uses ₦100.00", "cited_figures": ["100.00"]}],
            "questions": [{"question": "ok?"}]}

    res = run_analysis(facts, propose_fn=proposer)
    assert res.attempts == 2
    assert res.passed
    assert len(res.verified) == 1 and not res.unverified


def test_loop_flags_unverified_after_two_failures():
    facts = _facts("100.00")

    def proposer(facts_dict, feedback):             # always hallucinates
        return {"observations": [
            {"title": "bad", "detail": "₦777.00", "cited_figures": ["777.00"]}],
            "questions": []}

    res = run_analysis(facts, propose_fn=proposer)
    assert res.attempts == 2
    assert not res.passed
    assert res.verified == []
    assert len(res.unverified) == 1               # flagged, not dropped, not trusted


def test_loop_handles_proposer_crash_gracefully():
    facts = _facts("100.00")

    def proposer(facts_dict, feedback):
        raise RuntimeError("network down")

    res = run_analysis(facts, propose_fn=proposer)
    assert not res.passed
    assert res.questions  # degrades to "review manually" instead of crashing


def test_loop_passes_first_try_when_clean():
    facts = _facts("100.00")

    def proposer(facts_dict, feedback):
        return {"observations": [
            {"title": "ok", "detail": "₦100.00 fine", "cited_figures": ["100.00"]}],
            "questions": []}

    res = run_analysis(facts, propose_fn=proposer)
    assert res.attempts == 1 and res.passed

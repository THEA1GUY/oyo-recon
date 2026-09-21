"""Jev client tests — no live calls. Verifies the degrade-safe fallback and
the response parsing against the shape confirmed live on 2026-09-21
(POST /api/v1/systemone, model jev-1.13)."""
from decimal import Decimal

import oyorecon.jev as jev
from oyorecon.config import settings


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

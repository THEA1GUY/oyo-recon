"""Shared test fixtures.

The suite must run FREE and OFFLINE. The AI classification step is stubbed with
a deterministic fake so tests never touch the network, never cost money, and
never fail because OpenAI was slow. Anything the real AI is expected to fix
(duplicates, pass-throughs, direct credits) is encoded in the stub from the
narration alone — the same evidence the real model gets.
"""
from __future__ import annotations

import pytest

from oyorecon.schemas import ReasonCorrection, ReasonReview


@pytest.fixture(autouse=True)
def _no_leaked_password_gate(monkeypatch):
    """Keep the password gate OFF unless a test switches it on itself.

    `oyorecon.ai` calls load_dotenv() at import time, so merely importing it
    (as the AI tests do) pushes OYORECON_PASSWORD from the developer's .env
    into os.environ. Every later test then hits the login gate and gets a 303
    redirect instead of JSON — which made the web tests pass alone and fail in
    the full suite. Clearing it per-test makes runs order-independent; the gate
    tests still set it explicitly via monkeypatch.
    """
    monkeypatch.delenv("OYORECON_PASSWORD", raising=False)


@pytest.fixture(autouse=True)
def _no_leaked_jev_key(monkeypatch):
    """Same leak, same fix, for Jev: a developer's real TYPESAFE_API_KEY in
    .env makes jev.jev_available() True inside a plain _Office(), which then
    makes REAL network calls against the REAL default data/ folder the
    moment any tool reaches _get_year() (e.g. t_finish's _residual_index())
    -- discovered when _report_jev_summary's on_progress event started
    leaking into tests that never expected it. Tests that want Jev
    available restore it themselves via monkeypatch, same as test_jev.py
    already does per-test."""
    from oyorecon.config import settings
    monkeypatch.delenv(settings.jev.api_key_env, raising=False)


def _fake_category(description: str, deterministic_tag: str) -> tuple[str, str, str]:
    """Mimic the judgement calls the real reviewer makes, deterministically."""
    t = (description or "").upper()
    if "DUPLICATE" in t or "DUP" in t:
        return "duplicate", "high", "description says duplicate"
    if "PASSTHROUGH" in t or "PASS THROUGH" in t or "GRANT" in t:
        return "pass_through", "high", "routed onward to other sub-heads"
    if "INTEREST" in t:
        return "direct_credit", "high", "bank-paid interest"
    return deterministic_tag, "high", "rule stands"


@pytest.fixture
def offline_ai(monkeypatch):
    """Force the AI layer offline and answer with a deterministic stub."""
    import oyorecon.ai as ai

    monkeypatch.setattr(ai, "ai_available", lambda: True)

    def fake_call_structured(system, user, model_cls, **kwargs):
        import json
        payload = json.loads(user)
        if model_cls is ReasonReview:
            out = []
            for it in payload.get("items", []):
                cat, conf, ev = _fake_category(it.get("description", ""),
                                               it.get("deterministic_tag", "other"))
                out.append(ReasonCorrection(
                    ref=it["ref"], category=cat, confidence=conf, evidence=ev,
                    root_cause=f"stubbed: {ev}", action="stubbed action",
                    changed=cat != it.get("deterministic_tag")))
            return ReasonReview(items=out)
        return None                       # other schemas: behave as "no answer"

    monkeypatch.setattr(ai, "call_structured", fake_call_structured)
    return ai

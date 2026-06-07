"""AI layer tests — no live calls (those cost tokens). We verify the safe
fallback behavior and availability detection only."""
import oyorecon.ai as ai


def test_ai_available_reflects_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert ai.ai_available() is False
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    assert ai.ai_available() is True


def test_narrate_falls_back_without_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    text = "RECONCILIATION PLAN\nsome facts"
    # with no key, narration returns the input unchanged (never crashes)
    assert ai.narrate_plan(text) == text


def test_check_connection_without_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    ok, msg = ai.check_connection()
    assert ok is False
    assert "no OPENAI_API_KEY" in msg

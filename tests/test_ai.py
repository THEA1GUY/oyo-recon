"""AI layer tests — no live calls (those cost tokens). We verify the safe
fallback behavior and availability detection only."""
import oyorecon.ai as ai
from oyorecon.config import settings


def test_ai_available_reflects_key(monkeypatch):
    monkeypatch.delenv(settings.ai.api_key_env, raising=False)
    assert ai.ai_available() is False
    monkeypatch.setenv(settings.ai.api_key_env, "sk-test")
    assert ai.ai_available() is True


def test_ai_available_uses_provider_key_env(monkeypatch):
    """OpenRouter deployments key OPENROUTER_API_KEY, not OPENAI_API_KEY."""
    from oyorecon.config import _PROVIDER
    if _PROVIDER == "openrouter":
        monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        assert ai.ai_available() is False       # the OpenAI key does not count
        monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
        assert ai.ai_available() is True


def test_narrate_falls_back_without_key(monkeypatch):
    monkeypatch.delenv(settings.ai.api_key_env, raising=False)
    text = "RECONCILIATION PLAN\nsome facts"
    # with no key, narration returns the input unchanged (never crashes)
    assert ai.narrate_plan(text) == text


def test_check_connection_without_key(monkeypatch):
    monkeypatch.delenv(settings.ai.api_key_env, raising=False)
    ok, msg = ai.check_connection()
    assert ok is False
    assert "no" in msg and "found" in msg      # provider-neutral wording


def test_provider_switches_by_env_only(monkeypatch):
    """The whole stack follows AI_PROVIDER / AI_BASE_URL / AI_API_KEY_ENV.
    Nothing in code needs to change for a new provider."""
    import oyorecon.config as cfg
    from oyorecon.config import AISettings

    # clear any ambient role/global overrides so the test is hermetic
    for k in ("AI_PROVIDER", "AI_BASE_URL", "AI_API_KEY_ENV",
              "AI_FAST_PROVIDER", "AI_FAST_BASE_URL", "AI_FAST_API_KEY_ENV",
              "AI_ACCOUNTANT_PROVIDER", "AI_ACCOUNTANT_BASE_URL",
              "AI_ACCOUNTANT_API_KEY_ENV"):
        monkeypatch.delenv(k, raising=False)

    def resolve(provider, base_url=None, key_env=None):
        monkeypatch.setattr(cfg, "_PROVIDER", provider)
        monkeypatch.setenv("AI_BASE_URL", base_url or "")
        monkeypatch.setenv("AI_API_KEY_ENV", key_env or "")
        s = AISettings()
        return s.base_url, s.api_key_env

    # known provider: defaults derived
    s = resolve("groq")
    assert s == ("https://api.groq.com/openai/v1", "GROQ_API_KEY")

    # unknown provider + explicit overrides: works, no known-default needed
    base, key = resolve("acme", "https://acme.example/v1", "ACME_KEY")
    assert base == "https://acme.example/v1" and key == "ACME_KEY"

    # explicit base_url wins over a known provider's default
    base, key = resolve("openrouter", "https://relay.example/v1")
    assert base == "https://relay.example/v1" and key == "OPENROUTER_API_KEY"

    # no provider known, no explicit vars -> OpenAI fallback
    base, key = resolve("mystery")
    assert base is None and key == "OPENAI_API_KEY"

    # per-role providers diverge from the global: fast=gmi, accountant=openrouter
    monkeypatch.setattr(cfg, "_PROVIDER", "openai")
    monkeypatch.setenv("AI_FAST_PROVIDER", "gmi")
    monkeypatch.setenv("AI_FAST_BASE_URL", "https://api.gmi-serving.com/v1")
    monkeypatch.setenv("AI_FAST_API_KEY_ENV", "GMI_API_KEY")
    monkeypatch.setenv("AI_ACCOUNTANT_PROVIDER", "openrouter")
    monkeypatch.setenv("AI_ACCOUNTANT_API_KEY_ENV", "OPENROUTER_API_KEY")
    s = AISettings()
    assert s.fast_base_url == "https://api.gmi-serving.com/v1"
    assert s.fast_key_env == "GMI_API_KEY"
    assert s.accountant_base_url == "https://openrouter.ai/api/v1"
    assert s.accountant_key_env == "OPENROUTER_API_KEY"
    # the shared/global path follows the fast role (no global provider set)
    assert s.base_url == "https://api.gmi-serving.com/v1"
    assert s.api_key_env == "GMI_API_KEY"

    for k in ("AI_BASE_URL", "AI_API_KEY_ENV",
              "AI_FAST_PROVIDER", "AI_FAST_BASE_URL", "AI_FAST_API_KEY_ENV",
              "AI_ACCOUNTANT_PROVIDER", "AI_ACCOUNTANT_BASE_URL",
              "AI_ACCOUNTANT_API_KEY_ENV"):
        monkeypatch.delenv(k, raising=False)

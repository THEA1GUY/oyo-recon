"""Central configuration: paths, money rules, matching thresholds, AI settings.

One place to change knobs so nothing important is buried in the code. Values
here are defaults; the reconciliation PLAN can override per-run choices that
need human judgment (e.g. which staff population a support file maps to).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

# --- Folders -----------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent
# The data folder is overridable (OYORECON_DATA_DIR=synthetic runs the whole
# app against the synthetic test database instead of the real PII files).
DATA_DIR = Path(os.getenv("OYORECON_DATA_DIR", BASE_DIR / "data"))
OUTPUT_DIR = BASE_DIR / "output"    # generated reports (gitignored)
DB_PATH = BASE_DIR / "oyorecon.db"  # SQLite store (gitignored)

# Load .env BEFORE anything below reads the environment. Config values are
# computed at module import time, and the old order let `ai.py`'s load_dotenv
# run AFTER config had already snapshotted the provider/models — so a fresh
# .env edit (e.g. AI_PROVIDER=openrouter) was silently ignored by whichever
# module imported config first. `override=False` (the default) preserves real
# environment variables set by a deployment/supervisor; .env only fills gaps.
from dotenv import load_dotenv  # noqa: E402
load_dotenv(BASE_DIR / ".env")


# --- Money -------------------------------------------------------------------
# All money is exact Decimal, quantized to 2 dp (kobo). Excel floats carry
# dust at the 8th decimal — we kill it on the way in. Never use float for money.
CENT = Decimal("0.01")

# Gap direction convention constant (Lock: Bank minus Cashbook everywhere)
GAP_CONVENTION_BANK_MINUS_CASHBOOK: str = "BANK_MINUS_CASHBOOK"


# --- Matching thresholds (tunable defaults) ----------------------------------
@dataclass(frozen=True)
class AgingThresholds:
    low_days: int = 30
    medium_days: int = 60
    high_days: int = 90
    low_score: int = 25
    medium_score: int = 50
    high_score: int = 75
    critical_score: int = 100

@dataclass(frozen=True)
class MatchSettings:
    """Knobs for the tiered matching engine (used in later tasks)."""
    # Tier-1 exact: how many days the bank may lag the cashbook.
    exact_date_window_days: int = 3
    # When a reference is missing on one side, fall back to a tight window.
    missing_ref_date_window_days: int = 2
    # Outstanding cheque / slow clearance window for carry-forward (default 60 days).
    outstanding_window_days: int = 60
    # An item outstanding beyond this becomes a STALE_OUTSTANDING exception.
    stale_outstanding_days: int = 60
    # Tier-2 fuzzy: rapidfuzz description score (0-100) to accept.
    fuzzy_desc_threshold: int = 80
    # Grouped (many-to-one) subset-sum: cap group size so search stays cheap.
    max_group_size: int = 8

    # Tier-3 batch matching: one cashbook summary row -> the N bank lines that
    # compose it. The window is deliberately TIGHT — it is what keeps the
    # candidate pool at a handful of lines rather than hundreds, which makes an
    # exact subset search both fast and unlikely to sum correctly by accident.
    batch_date_window_days: int = 2
    batch_max_group_size: int = 10
    batch_max_candidates: int = 30

    # Anchored matching: a supporting-file total ties a bank outflow to a
    # cashbook outflow that are CLOSE but not equal (they differ by tax withheld,
    # fees, reserves). These knobs are the allowed gap. Relative + a small floor
    # so they generalise to any client, with no amount hard-coded to one dataset.
    anchor_rel_tolerance: str = "0.10"    # 10% of the anchor amount
    anchor_tolerance_floor: str = "5000"  # minor units, for small batches

    # Aggregate matching (aggregate.py) gets its OWN, far tighter tolerance.
    # Anchored matching's 10% is justified there because a supporting document
    # explains the gap. Aggregate matching has no such evidence — it is pairing
    # groups on totals alone, so its tolerance may only cover rounding. At 10%
    # it would quietly absorb half a million on a five-million payroll and call
    # the books reconciled.
    aggregate_rel_tolerance: str = "0.0005"   # 5 basis points
    aggregate_tolerance_floor: str = "100"    # minor units, for small groups


# --- AI (OpenAI or any OpenAI-compatible provider) ----------------------------
# `AI_PROVIDER` names the provider. For the well-known ones (openai, openrouter,
# azure, groq, together, ollama, deepseek, xai...) defaults are derived; for any
# OTHER provider, set AI_BASE_URL and AI_API_KEY_ENV explicitly and it works
# unchanged — the SDK only needs a base URL and a key env var.
#
# Resolution order everywhere (an explicit var always wins):
#   AI_BASE_URL      -> provider-known default  -> None (SDK's OpenAI endpoint)
#   AI_API_KEY_ENV   -> provider-known default  -> "OPENAI_API_KEY"
#   OPENAI_MODEL / OPENAI_ACCOUNTANT_MODEL -> code default (the de-facto
#   cross-gateway names; OpenRouter docs tell users to set these.)
_PROVIDER = os.getenv("AI_PROVIDER", "openai").strip().lower()

# Known endpoints + their key env vars. A provider not listed here simply has
# no default: you give it AI_BASE_URL + AI_API_KEY_ENV and it's first-class.
_PROVIDER_DEFAULTS = {
    "openai":    {"base_url": None,  "key_env": "OPENAI_API_KEY"},
    "openrouter": {"base_url": "https://openrouter.ai/api/v1",
                   "key_env": "OPENROUTER_API_KEY"},
    "azure":     {"base_url": "https://api.azure.com/v1",
                  "key_env": "AZURE_OPENAI_API_KEY"},
    "groq":      {"base_url": "https://api.groq.com/openai/v1",
                  "key_env": "GROQ_API_KEY"},
    "together":  {"base_url": "https://api.together.xyz/v1",
                  "key_env": "TOGETHER_API_KEY"},
    "deepseek":  {"base_url": "https://api.deepseek.com/v1",
                  "key_env": "DEEPSEEK_API_KEY"},
    "ollama":    {"base_url": "http://localhost:11434/v1",
                  "key_env": "OLLAMA_API_KEY"},
    "xai":       {"base_url": "https://api.x.ai/v1",
                  "key_env": "XAI_API_KEY"},
    "anthropic": {"base_url": "https://api.anthropic.com/v1",
                  "key_env": "ANTHROPIC_API_KEY"},
}


@dataclass(frozen=True)
class AISettings:
    """AI provider settings. Keys are read from the environment, never hard-coded."""
    # Cheap workhorse for narration / classification; stronger model for the plan.
    fast_model: str = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    reasoning_model: str = "o3-mini"
    # The AI accountant's agent loop AND the research/structured calls both read
    # this, so the model can be switched in ONE place. Reads OPENAI_ACCOUNTANT_MODEL
    # so a deployment's env is the single source of truth (was split-brained: the
    # env only reached the chat loop, leaving research on the hardcoded default).
    accountant_model: str = os.getenv("OPENAI_ACCOUNTANT_MODEL", "gpt-4o")

    # --- per-role provider resolution -----------------------------------------
    # THREE knobs per role, each with a role-specific override that wins:
    #   AI_{ROLE}_PROVIDER  (e.g. AI_FAST_PROVIDER, AI_ACCOUNTANT_PROVIDER)
    #   AI_{ROLE}_BASE_URL
    #   AI_{ROLE}_API_KEY_ENV
    # Falls back to the GLOBAL AI_PROVIDER / AI_BASE_URL / AI_API_KEY_ENV, then
    # to the provider-known default. This is what lets the FAST role run on one
    # vendor (cheap, quick) while the ACCOUNTANT role runs on another (deep
    # reasoning) — both in one process, decided entirely by env.

    def _role_env(self, role: str, suffix: str, fallback: str) -> str:
        """`AI_{ROLE}_{SUFFIX}` if set, else the global value, else fallback."""
        r = os.getenv(f"AI_{role}_{suffix}", "").strip()
        if r:
            return r
        return os.getenv(f"AI_{suffix}", "").strip() or fallback

    def _role_provider(self, role: str) -> str:
        return self._role_env(role, "PROVIDER", _PROVIDER)

    def _role_base_url(self, role: str, provider: str) -> str | None:
        explicit = os.getenv(f"AI_{role}_BASE_URL", "").strip()
        if explicit:
            return explicit
        explicit = os.getenv("AI_BASE_URL", "").strip()
        if explicit:
            return explicit
        return _PROVIDER_DEFAULTS.get(provider, {}).get("base_url")

    def _role_key_env(self, role: str, provider: str) -> str:
        explicit = os.getenv(f"AI_{role}_API_KEY_ENV", "").strip()
        if explicit:
            return explicit
        explicit = os.getenv("AI_API_KEY_ENV", "").strip()
        if explicit:
            return explicit
        return _PROVIDER_DEFAULTS.get(provider, {}).get(
            "key_env", "OPENAI_API_KEY")

    @property
    def provider(self) -> str:
        return _PROVIDER

    @property
    def fast_provider(self) -> str:
        return self._role_provider("FAST")

    @property
    def accountant_provider(self) -> str:
        return self._role_provider("ACCOUNTANT")

    @property
    def api_key_env(self) -> str:
        """Which env var holds the key for the ACTIVE provider.

        For the shared/global path (narration, parsing, connection checks).
        Role-specific callers use `fast_key_env` / `accountant_key_env`."""
        return self._role_key_env("FAST", self.fast_provider)

    @property
    def fast_key_env(self) -> str:
        return self._role_key_env("FAST", self.fast_provider)

    @property
    def accountant_key_env(self) -> str:
        return self._role_key_env("ACCOUNTANT", self.accountant_provider)

    @property
    def base_url(self) -> str | None:
        """The endpoint the SDK points at for the shared/global path."""
        return self._role_base_url("FAST", self.fast_provider)

    @property
    def fast_base_url(self) -> str | None:
        return self._role_base_url("FAST", self.fast_provider)

    @property
    def accountant_base_url(self) -> str | None:
        return self._role_base_url("ACCOUNTANT", self.accountant_provider)

    @property
    def api_key(self) -> str | None:
        return os.getenv(self.api_key_env)

    @property
    def fast_api_key(self) -> str | None:
        return os.getenv(self.fast_key_env)

    @property
    def accountant_api_key(self) -> str | None:
        return os.getenv(self.accountant_key_env)


# --- Runtime AI settings store (gitignored) -----------------------------------
# The web picker writes its model choices here — a tiny JSON file in the same
# gitignored output folder as the app's other caches — so a browser can change
# the model without the server process owning write access to .env. Resolution
# order everywhere is: runtime store (picked in the UI) -> environment -> code
# default, so a deployment can still pin a model with env vars that win over
# an old pick.
AI_RUNTIME_FILE = OUTPUT_DIR / "_ai_runtime.json"


def _load_runtime() -> dict:
    try:
        if AI_RUNTIME_FILE.exists():
            return json.loads(AI_RUNTIME_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — a corrupt cache must not break the app
        pass
    return {}


def _save_runtime(data: dict) -> None:
    try:
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        AI_RUNTIME_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:  # noqa: BLE001 — persistence is best-effort
        pass


def runtime_model(role: str) -> str | None:
    """The model picked in the UI for a role ('accountant'|'fast'|'plan'),
    or None if the picker never saved one."""
    val = _load_runtime().get("models", {}).get(role)
    return str(val).strip() if val else None


def set_runtime_model(role: str, model: str) -> None:
    """Persist a UI pick for a role. A blank value clears the pick."""
    data = _load_runtime()
    models = data.setdefault("models", {})
    model = (model or "").strip()
    if model:
        models[role] = model
    else:
        models.pop(role, None)
    _save_runtime(data)


def resolve_model(env_var: str, fallback: str, role: str) -> str:
    """Effective model for a role: UI pick wins, then the env var, then the
    code default. `role` is the runtime-store key ('accountant'|'fast'|'plan')."""
    return runtime_model(role) or os.getenv(env_var) or fallback


@dataclass(frozen=True)
class Settings:
    base_dir: Path = BASE_DIR
    data_dir: Path = DATA_DIR
    output_dir: Path = OUTPUT_DIR
    db_path: Path = DB_PATH
    cent: Decimal = CENT
    match: MatchSettings = field(default_factory=MatchSettings)
    aging: AgingThresholds = field(default_factory=AgingThresholds)
    ai: AISettings = field(default_factory=AISettings)

    # --- Tenant identity -----------------------------------------------------
    # Everything a deployment must state about ITSELF. This is a commercial
    # product: nothing below may ever be defaulted to a real client's details,
    # because a blank here shows as a blank, while a wrong default silently
    # prints one client's name on another client's signed statement.
    client_name: str = os.getenv("ORG_NAME", "")          # report headers
    client_context: str = os.getenv("ORG_CONTEXT", "")    # disambiguates research
    client_country: str = os.getenv("ORG_COUNTRY", "")    # ditto
    currency_symbol: str = os.getenv("ORG_CURRENCY_SYMBOL", "")
    currency_code: str = os.getenv("ORG_CURRENCY_CODE", "")
    # Excel number format for money. 409 is the locale id; the symbol is
    # whatever the tenant uses.
    @property
    def excel_money_format(self) -> str:
        return f"[${self.currency_symbol}-409]#,##0.00"

    @property
    def org_title(self) -> str:
        """Header for client-facing documents. Never a client name in code."""
        return self.client_name or "BANK RECONCILIATION"

    # --- Materiality ---------------------------------------------------------
    # No auditor chases every kobo, so "anything unexplained is a problem" is a
    # useless bar — it marks every month alike and hides which one actually
    # matters. The profession's answer is materiality: a proportion of the
    # entity's own activity.
    #
    # A RATE, never an amount. An amount hardcoded here would be wrong for the
    # next client by orders of magnitude; a rate re-derives itself from whatever
    # passes through the account. The benchmark is computed per period from the
    # real data (see service._materiality), so nothing about any one client is
    # baked into this file.
    #
    # 0.5% of activity is the common starting point for a public body; a
    # deployment overrides it with MATERIALITY_PCT.
    materiality_pct: Decimal = Decimal(os.getenv("MATERIALITY_PCT", "0.5"))
    # A floor stops a quiet month making trivia look material. Rate-derived too,
    # as a share of the whole run's average activity.
    materiality_floor_pct: Decimal = Decimal(os.getenv("MATERIALITY_FLOOR_PCT", "0.1"))


settings = Settings()

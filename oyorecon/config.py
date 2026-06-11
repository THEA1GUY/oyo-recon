"""Central configuration: paths, money rules, matching thresholds, AI settings.

One place to change knobs so nothing important is buried in the code. Values
here are defaults; the reconciliation PLAN can override per-run choices that
need human judgment (e.g. which staff population a support file maps to).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

# --- Folders -----------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"        # real input files live here (gitignored)
OUTPUT_DIR = BASE_DIR / "output"    # generated reports (gitignored)
DB_PATH = BASE_DIR / "oyorecon.db"  # SQLite store (gitignored)


# --- Money -------------------------------------------------------------------
# All money is exact Decimal, quantized to 2 dp (kobo). Excel floats carry
# dust at the 8th decimal — we kill it on the way in. Never use float for money.
CENT = Decimal("0.01")


# --- Matching thresholds (tunable defaults) ----------------------------------
@dataclass(frozen=True)
class MatchSettings:
    """Knobs for the tiered matching engine (used in later tasks)."""
    # Tier-1 exact: how many days the bank may lag the cashbook.
    exact_date_window_days: int = 3
    # When a reference is missing on one side, fall back to a tight window.
    missing_ref_date_window_days: int = 2
    # Outstanding cheque / slow clearance window for carry-forward.
    outstanding_window_days: int = 30
    # An item outstanding beyond this becomes a STALE_OUTSTANDING exception.
    stale_outstanding_days: int = 90
    # Tier-2 fuzzy: rapidfuzz description score (0-100) to accept.
    fuzzy_desc_threshold: int = 80
    # Grouped (many-to-one) subset-sum: cap group size so search stays cheap.
    max_group_size: int = 8


# --- AI (OpenAI) — used in tasks 7-9 only ------------------------------------
@dataclass(frozen=True)
class AISettings:
    """OpenAI settings. The key is read from the environment, never hard-coded."""
    # Cheap workhorse for narration / classification; stronger model for the plan.
    fast_model: str = "gpt-4o-mini"
    reasoning_model: str = "o3-mini"
    # The AI accountant's agent loop needs a model that plans well across many
    # tool calls. Override with OPENAI_ACCOUNTANT_MODEL in .env.
    accountant_model: str = "gpt-4o"
    api_key_env: str = "OPENAI_API_KEY"

    @property
    def api_key(self) -> str | None:
        return os.getenv(self.api_key_env)


@dataclass(frozen=True)
class Settings:
    base_dir: Path = BASE_DIR
    data_dir: Path = DATA_DIR
    output_dir: Path = OUTPUT_DIR
    db_path: Path = DB_PATH
    cent: Decimal = CENT
    match: MatchSettings = field(default_factory=MatchSettings)
    ai: AISettings = field(default_factory=AISettings)


settings = Settings()

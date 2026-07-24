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


# --- AI (OpenAI) — used in tasks 7-9 only ------------------------------------
@dataclass(frozen=True)
class AISettings:
    """OpenAI settings. The key is read from the environment, never hard-coded."""
    # Cheap workhorse for narration / classification; stronger model for the plan.
    fast_model: str = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    reasoning_model: str = "o3-mini"
    # The AI accountant's agent loop AND the research/structured calls both read
    # this, so the model can be switched in ONE place. Reads OPENAI_ACCOUNTANT_MODEL
    # so a deployment's env is the single source of truth (was split-brained: the
    # env only reached the chat loop, leaving research on the hardcoded default).
    accountant_model: str = os.getenv("OPENAI_ACCOUNTANT_MODEL", "gpt-4o")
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

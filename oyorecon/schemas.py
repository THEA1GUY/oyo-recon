"""Typed models (Pydantic) for two things the rest of the app must be able to
trust: (1) what the LLM hands back, and (2) the shape of the reconciliation
report.

Design rule (unchanged): the AI never *produces* money figures. So every LLM
schema here is text-only — categories, reasons, actions, labels. Amounts live
on the deterministic `ReconcilingItem` (built by code, checked by code).

The core parsing records (BankLine, CashbookEntry) stay dataclasses — they are
the hot deterministic path and keep exact `Decimal` money. Pydantic is used
here only at the AI boundary and for the report structures.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Literal, Optional

from pydantic import BaseModel, Field

# Which side of the books an item sits on.
Side = Literal["BANK", "CASHBOOK"]

# The reason a leftover (unmatched) line is causing a variance. Deterministic
# rules assign a first guess; the AI reviews and may correct it.
ReasonCategory = Literal[
    "reversal",             # REV-/RVSL: a failed transfer credited back
    "bank_charge",          # NIP fee, COMM, VAT, EMTL, SMS — bank-direct deduction
    "timing",               # dated in-month but not yet cleared / outstanding
    "direct_credit",        # interest / direct deposit the books simply must post
    "pass_through",         # money routed through the account to other sub-heads
    "unrecorded_credit",    # an UNIDENTIFIED credit the cashbook missed — a finding
    "unrecorded_debit",     # money out of the bank not posted to the cashbook
    "erroneous_payment",    # wrong payment, possibly partly refunded
    "duplicate",            # double payment / double record
    "opening_difference",   # prior-year b/f timing difference
    "other",                # genuinely unclear — needs a human
]


# ROUTINE reconciling items: legitimate timing/recording differences that just
# need posting or monitoring (bank charges, interest, known pass-throughs). They
# explain the gap and are shown with a clear action, but they are NOT the
# alarming number. Everything else is a genuine FINDING that stays in the
# unreconciled variance until a human resolves it. Both tiers are surfaced; only
# the findings tier is the headline "unreconciled variance".
EXPLAINED_CATEGORIES = frozenset({
    "reversal", "bank_charge", "timing", "direct_credit",
    "opening_difference", "pass_through",
})

Confidence = Literal["high", "medium", "low"]

# An explained item above this magnitude is too big to auto-accept on the AI's
# say-so; it is flagged for a human and, until confirmed, kept IN the variance.
CONFIRM_THRESHOLD = Decimal("10000000")   # NGN 10,000,000


# ---------------------------------------------------------------------------
# LLM response schemas (validated with model_validate_json before code trusts)
# ---------------------------------------------------------------------------

class ReasonCorrection(BaseModel):
    """The AI's verdict on ONE tagged leftover after reviewing the code's guess.

    `ref` ties the correction back to the exact line the code sent. No amount —
    the AI never touches the number, only the label and the explanation.
    """
    ref: str = Field(...,
                     description="the item's stable id, echoed back unchanged")
    category: ReasonCategory
    confidence: Confidence = Field(
        "medium", description="how sure — low confidence keeps the item unexplained")
    evidence: str = Field(
        "", description="the words in the narration that justify this category")
    root_cause: str = Field(...,
                            description="plain-English why this item is unreconciled")
    action: str = Field(..., description="the concrete step to clear it")
    changed: bool = Field(
        False, description="true if this differs from the deterministic tag")


class ReasonReview(BaseModel):
    """The AI's review of the whole tagged list for one month."""
    items: list[ReasonCorrection] = Field(default_factory=list)


# --- the AI auditing the classification POLICY, not the transactions --------
# One call per rule-table change instead of thousands per run. Its output is a
# PROPOSAL a human accepts or rejects; nothing here moves a label on its own.

class RuleVerdict(BaseModel):
    """The AI's judgement on ONE rule in the table."""
    rule_id: str
    ok: bool = Field(..., description="is this rule sound as written?")
    problem: str = Field("", description="what is wrong — too broad, too narrow, "
                                         "missing a magnitude guard, wrong category")
    suggested_change: str = Field("", description="the concrete edit proposed")


class NewRuleProposal(BaseModel):
    """A pattern the AI spotted in the unmatched pile that deserves a rule."""
    pattern: str
    category: ReasonCategory
    why: str


class RuleReview(BaseModel):
    """The AI's audit of the whole rule table."""
    verdicts: list[RuleVerdict] = Field(default_factory=list)
    new_rules: list[NewRuleProposal] = Field(default_factory=list)
    summary: str = ""


# ---------------------------------------------------------------------------
# Report models (deterministic — carry exact Decimal money)
# ---------------------------------------------------------------------------

class ReconcilingItem(BaseModel):
    """One transaction that stands between the bank and the cashbook — a single
    line in the itemised variance (the target report's Section H). Built and
    summed by code; the AI only refines `category`/`root_cause`/`action`."""
    ref: str
    side: Side
    date: Optional[str] = None
    description: str = ""
    # signed: its effect on (bank - cashbook)
    amount: Decimal
    category: ReasonCategory = "other"
    confidence: Confidence = "high"     # deterministic tags are high by rule
    evidence: str = ""
    root_cause: str = ""
    action: str = ""
    # did the AI look at (and maybe fix) the tag?
    ai_reviewed: bool = False
    needs_confirmation: bool = False    # big explained item awaiting human sign-off
    # human decision (None = not yet decided)
    confirmed: Optional[bool] = None

    @property
    def is_explained(self) -> bool:
        """Does this item benignly explain the gap, and is it settled enough to
        count as such? An explained category still counts as unexplained while
        it awaits confirmation (unless a human already confirmed it), and a
        low-confidence AI call never explains anything away."""
        if self.category not in EXPLAINED_CATEGORIES:
            return False
        if self.confidence == "low":
            return False
        if self.needs_confirmation and self.confirmed is not True:
            return False
        return True

    model_config = {"json_encoders": {Decimal: str}}

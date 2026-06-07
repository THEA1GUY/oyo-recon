"""Verification gate — deterministic code that checks the AI's output.

No AI here. This is the dumb, reliable wall between what the AI *says* and what
the human is allowed to see. It enforces:
  1. STRUCTURE  — the output has the required shape (schema).
  2. GROUNDING  — every money figure the AI cites actually exists in the facts.
                  Anything it invents is rejected.
  3. FEEDBACK   — when something fails, it writes a grounded correction message
                  (listing the bad number + real ones) for the retry loop.

An observation only passes if it is structurally valid AND every figure it
references is grounded. Failures are never silently included or trusted.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .money import parse_money, quantize

# money-shaped tokens only: has ₦, or thousands-commas, or a 2-dp decimal.
# (Avoids flagging years like 2025 or counts like 468 as "ungrounded numbers".)
_MONEY_TOKEN = re.compile(
    r"\(?₦?\s?-?(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d{2})\)?"
)


@dataclass
class VerificationResult:
    passed: bool
    verified: list = field(default_factory=list)        # observations that passed
    unverified: list = field(default_factory=list)      # [(obs, [ungrounded_strs])]
    structural_errors: list = field(default_factory=list)
    feedback: str = ""


def _money_tokens(text: str) -> list[str]:
    return [m.group(0) for m in _MONEY_TOKEN.finditer(text or "")]


def _is_grounded(token: str, grounded: set) -> bool:
    val = parse_money(token)
    if val is None:
        return True   # not actually a parseable money value -> ignore
    return quantize(val) in grounded


def _check_structure(ai_output: dict) -> list[str]:
    errs = []
    if not isinstance(ai_output, dict):
        return ["output is not an object"]
    for key in ("observations", "questions"):
        if key not in ai_output:
            errs.append(f"missing '{key}'")
        elif not isinstance(ai_output[key], list):
            errs.append(f"'{key}' must be a list")
    for i, obs in enumerate(ai_output.get("observations", []) or []):
        if not isinstance(obs, dict):
            errs.append(f"observation[{i}] not an object")
            continue
        for field_name in ("title", "detail"):
            if not obs.get(field_name):
                errs.append(f"observation[{i}] missing '{field_name}'")
    for i, q in enumerate(ai_output.get("questions", []) or []):
        if isinstance(q, dict):
            if not q.get("question"):
                errs.append(f"question[{i}] missing 'question'")
        elif not isinstance(q, str):
            errs.append(f"question[{i}] wrong type")
    return errs


def _ungrounded_in(obs: dict, grounded: set) -> list[str]:
    """Every money figure the observation references must be grounded."""
    tokens = list(obs.get("cited_figures", []) or [])
    tokens += _money_tokens(obs.get("title", ""))
    tokens += _money_tokens(obs.get("detail", ""))
    bad = []
    for t in tokens:
        if not _is_grounded(str(t), grounded):
            bad.append(str(t))
    return bad


def verify(ai_output: dict, facts) -> VerificationResult:
    """Check the AI output against the grounded facts."""
    grounded = facts.grounded_values()
    structural = _check_structure(ai_output)
    if structural:
        # can't trust anything if the shape is wrong
        fb = "Your output had structural problems: " + "; ".join(structural) + \
             ". Return valid JSON with 'observations' and 'questions' lists."
        return VerificationResult(passed=False, structural_errors=structural,
                                  feedback=fb)

    verified, unverified = [], []
    for obs in ai_output.get("observations", []):
        bad = _ungrounded_in(obs, grounded)
        if bad:
            unverified.append((obs, bad))
        else:
            verified.append(obs)

    passed = not unverified
    feedback = ""
    if unverified:
        sample = sorted({f["value"] for f in facts.figures})[:25]
        lines = ["Some figures you cited are NOT in the provided facts. "
                 "You may ONLY cite numbers that appear in the facts. Fix these:"]
        for obs, bad in unverified:
            lines.append(f"  - in '{obs.get('title','?')}': ungrounded {bad}")
        lines.append(f"Valid figures include: {sample}")
        feedback = "\n".join(lines)

    return VerificationResult(passed=passed, verified=verified,
                              unverified=unverified, feedback=feedback)

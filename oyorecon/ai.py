"""AI layer (OpenAI) — judgment only, never arithmetic.

This is where the system "explains" rather than "calculates". The golden rule
holds: the AI gets the FACTS the deterministic code already computed and turns
them into plain English (or, later, proposes fuzzy matches that code re-checks).
It must not invent or alter numbers.

Safe-by-default: if there's no API key, every function degrades to the built-in
deterministic text, so the app never hard-depends on the network.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Callable, Optional

from dotenv import load_dotenv

from .config import settings
from .verification import verify

load_dotenv(settings.base_dir / ".env")

_MODEL = os.getenv("OPENAI_MODEL", settings.ai.fast_model)


def ai_available() -> bool:
    return bool(os.getenv(settings.ai.api_key_env))


def _client():
    from openai import OpenAI
    return OpenAI(api_key=os.getenv(settings.ai.api_key_env))


def check_connection() -> tuple[bool, str]:
    """Tiny live call to confirm the key + model work."""
    if not ai_available():
        return False, "no OPENAI_API_KEY found"
    try:
        resp = _client().chat.completions.create(
            model=_MODEL,
            messages=[{"role": "user", "content": "reply with the single word: ok"}],
            max_tokens=5, temperature=0,
        )
        return True, f"{_MODEL}: {resp.choices[0].message.content.strip()}"
    except Exception as e:  # noqa: BLE001 - surface any client/network error
        return False, f"{type(e).__name__}: {e}"


_NARRATE_SYSTEM = (
    "You are an audit assistant helping a NON-ACCOUNTANT understand a bank "
    "reconciliation plan. Rewrite the plan below in clear, plain English. "
    "Rules: (1) Do NOT invent, change, or recompute any number — only use "
    "figures present in the input. (2) Be concise: short sections, simple words. "
    "(3) Clearly restate the questions the human must answer before reconciling. "
    "(4) If something looks risky (money not tying out, duplicate views), say so "
    "plainly. Never claim the books are fine if the input shows breaks."
)


_ANALYZE_SYSTEM = (
    "You are an audit assistant analyzing bank-reconciliation FACTS that were "
    "computed by trusted code. Your job: spot discrepancies, ambiguities, and "
    "risks a human reviewer should look at, and write the questions to ask them. "
    "HARD RULES:\n"
    "1. You may ONLY cite numbers that appear in the facts. Put every money "
    "figure you reference into that observation's 'cited_figures' list, copied "
    "exactly from the facts.\n"
    "2. NEVER invent, estimate, or recompute a number. The code owns all maths.\n"
    "3. If you are unsure, set confidence to 'low' rather than guessing.\n"
    "4. Output ONLY JSON of this shape:\n"
    '{"observations":[{"title":str,"detail":str,"cited_figures":[str],'
    '"severity":"info|warn|high","confidence":"low|med|high"}],'
    '"questions":[{"question":str,"why":str}]}'
)


@dataclass
class AnalysisResult:
    verified: list = field(default_factory=list)      # grounded observations
    unverified: list = field(default_factory=list)    # [(obs, [ungrounded])] flagged
    questions: list = field(default_factory=list)
    attempts: int = 0
    passed: bool = False


def _real_propose(facts_dict: dict, feedback: Optional[str],
                  human_feedback: Optional[str] = None) -> dict:
    """One OpenAI call returning the proposal JSON. Low temp for repeatability."""
    user = "FACTS:\n" + json.dumps(facts_dict, indent=2)
    if human_feedback:
        user += ("\n\nTHE HUMAN REVIEWER REPLIED TO THE PREVIOUS PLAN. Follow "
                 "this instruction when choosing what to examine and what to "
                 "ask (it does not loosen the hard rules):\n" + human_feedback)
    if feedback:
        user += ("\n\nYour previous answer failed verification. Fix exactly "
                 "these problems and resubmit:\n" + feedback)
    resp = _client().chat.completions.create(
        model=_MODEL, temperature=0,
        response_format={"type": "json_object"},
        messages=[{"role": "system", "content": _ANALYZE_SYSTEM},
                  {"role": "user", "content": user}],
    )
    return json.loads(resp.choices[0].message.content)


def run_analysis(facts, propose_fn: Optional[Callable] = None,
                 max_attempts: int = 2,
                 human_feedback: Optional[str] = None) -> AnalysisResult:
    """Bounded verify->correct loop: propose -> verify -> (feedback -> retry).

    `propose_fn(facts_dict, feedback) -> dict` is injectable for testing. Each
    attempt is a full re-proposal, so the final attempt is authoritative; items
    still ungrounded after the last attempt are flagged 'unverified', never
    trusted, never dropped silently. `human_feedback` is the human's reply to a
    previous plan — an instruction the AI must take on board.
    """
    if propose_fn is None:
        def propose_fn(fd, fb):
            return _real_propose(fd, fb, human_feedback)
    feedback = None
    result = AnalysisResult()
    for attempt in range(1, max_attempts + 1):
        result.attempts = attempt
        try:
            out = propose_fn(facts.to_dict(), feedback)
        except Exception as e:  # noqa: BLE001
            result.questions = [{"question": "AI analysis unavailable — review "
                                 "the deterministic findings manually.",
                                 "why": f"{type(e).__name__}: {e}"}]
            return result
        v = verify(out, facts)
        result.verified = v.verified
        result.unverified = v.unverified
        result.questions = out.get("questions", []) or []
        result.passed = v.passed
        if v.passed:
            break
        feedback = v.feedback
    return result


_MAPCOLS_SYSTEM = (
    "You map the columns of a Nigerian government payroll / bank-transfer "
    "spreadsheet. You are given the first rows of one sheet as a JSON grid "
    "(a list of rows; each row is a list of cell values, left to right). "
    "Find the HEADER row, and for each field say which 0-based column index "
    "holds it. Fields:\n"
    "  name           - the staff member's full name\n"
    "  amount         - the amount actually transferred/paid (a 'TO BANK' sheet)\n"
    "  gross          - gross salary (a full 'WAGES' payroll sheet)\n"
    "  paye           - the PAYE tax deducted\n"
    "  net            - net pay (gross minus tax)\n"
    "  bank           - bank name\n"
    "  account_number - the bank account number\n"
    "  transfer_ref   - the transfer reference / instruction id\n"
    "  station        - the staff posting/station\n"
    "HARD RULES: only map columns you can actually see in the grid; never "
    "invent a column. If a field is not present, use null. Header labels may "
    "be worded differently than these names — judge by meaning and by the "
    "sample values beneath each column.\n"
    "Output ONLY JSON of this exact shape:\n"
    '{"header_row": int, "columns": {"name": int|null, "amount": int|null, '
    '"gross": int|null, "paye": int|null, "net": int|null, "bank": int|null, '
    '"account_number": int|null, "transfer_ref": int|null, '
    '"station": int|null}}'
)


def map_columns_ai(grid_preview: list) -> Optional[dict]:
    """Ask the AI which column is which, for a sheet whose headers we couldn't
    match by exact label. Returns {'header_row': int, 'columns': {...}} or None.

    This is a FALLBACK for when OYO changes their spreadsheet wording. The AI
    only proposes a mapping; the caller (adhoc parser) verifies it against the
    real cell values before trusting it. Safe-by-default: no key -> None.
    """
    if not ai_available():
        return None
    try:
        user = "GRID (first rows):\n" + json.dumps(grid_preview, default=str, indent=1)
        resp = _client().chat.completions.create(
            model=_MODEL, temperature=0,
            response_format={"type": "json_object"},
            messages=[{"role": "system", "content": _MAPCOLS_SYSTEM},
                      {"role": "user", "content": user}],
        )
        return json.loads(resp.choices[0].message.content)
    except Exception:  # noqa: BLE001 - any failure -> fall back to deterministic
        return None


def narrate_plan(plan_text: str) -> str:
    """Turn the deterministic plan text into a plain-English briefing.

    Falls back to returning the plan text unchanged if AI is unavailable.
    """
    if not ai_available():
        return plan_text
    try:
        resp = _client().chat.completions.create(
            model=_MODEL,
            messages=[
                {"role": "system", "content": _NARRATE_SYSTEM},
                {"role": "user", "content": plan_text},
            ],
            temperature=0.2,
        )
        return resp.choices[0].message.content.strip()
    except Exception as e:  # noqa: BLE001
        return f"[AI narration unavailable: {type(e).__name__}: {e}]\n\n{plan_text}"

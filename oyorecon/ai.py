"""AI layer (OpenAI) — generic utilities for the reconciliation system.

Provides:
  • Connection check
  • Generic column mapping (for ANY spreadsheet, not just payroll)
  • Plan narration

Safe-by-default: if there's no API key, every function degrades gracefully
so the app never hard-depends on the network.
"""
from __future__ import annotations

from . import policy

import json
import os
from typing import Optional

from dotenv import load_dotenv

from .config import resolve_model, settings

load_dotenv(settings.base_dir / ".env")

# The effective models, resolved in one place. Order: UI pick (runtime store)
# -> environment -> code default. Every call site reads these, so the settings
# screen's dropdowns genuinely switch the model the run uses.
_MODEL = resolve_model("OPENAI_MODEL", settings.ai.fast_model, "fast")
_ACCOUNTANT_MODEL = resolve_model("OPENAI_ACCOUNTANT_MODEL",
                                  settings.ai.accountant_model, "accountant")

# OpenAI's reasoning models (the o-series and the gpt-5 family) reject a
# non-default `temperature` — sending it 400s the request on turn one. Detect
# them so every call site can OMIT temperature rather than hardcoding it. This
# is what lets the investigator run on gpt-5 / o3 at all.
_REASONING_PREFIXES = ("o1", "o3", "o4", "gpt-5")


def is_reasoning_model(model: str) -> bool:
    m = (model or "").lower()
    return any(m == p or m.startswith(p + "-") for p in _REASONING_PREFIXES)


def sampling_kwargs(model: str, temperature: float = 0) -> dict:
    """The sampling controls a model actually accepts. Reasoning models take no
    temperature; every other model gets the requested value. Pass the result as
    **kwargs into chat.completions.create so the parameter simply isn't sent.

    reasoning_effort: on the measured engagement, 96% of output tokens were
    reasoning — at output rates, most of the output bill was the model thinking
    about steps that are mechanical (read the cluster map, follow the script).
    'low' is the default for gpt-5-family models; a deployment that wants
    deeper thought sets OPENAI_REASONING_EFFORT. Only sent to gpt-5* — the
    o-series handles the parameter differently version to version, and an
    unknown parameter is a 400 that kills the whole engagement turn.
    """
    if not is_reasoning_model(model):
        return {"temperature": temperature}
    m = (model or "").lower()
    if m == "gpt-5" or m.startswith("gpt-5-"):
        effort = os.getenv("OPENAI_REASONING_EFFORT", "low")
        if effort in ("minimal", "low", "medium", "high"):
            return {"reasoning_effort": effort}
    return {}


def ai_available(*, role: Optional[str] = None) -> bool:
    """Is the key for a role (or the shared path) present?

    `role="accountant"` checks the ACCOUNTANT provider's key env — which can
    differ from the fast role's. A role without its own provider falls back to
    the global one."""
    if role == "accountant":
        return bool(os.getenv(settings.ai.accountant_key_env))
    if role == "fast":
        return bool(os.getenv(settings.ai.fast_key_env))
    return bool(os.getenv(settings.ai.api_key_env))


def _client(*, role: Optional[str] = None):
    """An OpenAI-compatible client for a role.

    `role` is "accountant" or "fast" (or None = the shared/global path). Each
    role resolves its OWN base URL and key env — so the fast role can run on
    one vendor while the accountant runs on another, chosen entirely by env
    (AI_{ROLE}_PROVIDER / AI_{ROLE}_BASE_URL / AI_{ROLE}_API_KEY_ENV).
    """
    from openai import OpenAI
    # A hung network call must fail, not block forever. The SDK default is a
    # 600-second read timeout: one dead connection sat there ~10 minutes, and
    # the accountant's 5-attempt retry ladder multiplied it into ~50 minutes of
    # zero-CPU "running" (seen live: run 63 never finished, CPU flat at 494s).
    # connect/pool are short (a dead socket shows up in seconds); read gets
    # room because reasoning models legitimately take a while to answer.
    import httpx
    if role == "accountant":
        base_url = settings.ai.accountant_base_url
        key_env = settings.ai.accountant_key_env
    elif role == "fast":
        base_url = settings.ai.fast_base_url
        key_env = settings.ai.fast_key_env
    else:
        base_url = settings.ai.base_url
        key_env = settings.ai.api_key_env
    return OpenAI(
        api_key=os.getenv(key_env),
        base_url=base_url,
        timeout=httpx.Timeout(connect=10.0, read=120.0, write=60.0, pool=10.0),
    )


def accountant_model() -> str:
    """The effective model for the AI accountant (investigator) loop."""
    return _ACCOUNTANT_MODEL


def fast_model() -> str:
    """The effective model for narration / column mapping."""
    return _MODEL


def plan_model() -> str:
    """The effective model for the plan narrative. Shares the 'fast' env var
    with narration (OPENAI_MODEL), so the plan picker writes the same role."""
    return _MODEL


def list_models() -> dict:
    """The models the active provider offers, for the settings dropdown.

    Returns {"ok": bool, "models": [...], "provider": str, "error": str?}.
    OpenRouter's /models is a big catalogue; we send it down trimmed to the
    fields the picker needs. A missing key, a timeout, or a non-JSON reply
    degrades to an empty list + an honest error string — the settings screen
    must never hang or crash because the model list is unreachable.
    """
    key = os.getenv(settings.ai.api_key_env)
    if not key:
        return {"ok": False, "models": [], "provider": settings.ai.provider,
                "error": "No API key set."}
    url = settings.ai.base_url or "https://api.openai.com/v1"
    url = url.rstrip("/") + "/models"
    try:
        import httpx
        resp = httpx.get(url, headers={"Authorization": f"Bearer {key}"},
                         timeout=httpx.Timeout(connect=10.0, read=30.0,
                                               write=10.0, pool=10.0))
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:  # noqa: BLE001 — the picker must degrade gracefully
        return {"ok": False, "models": [], "provider": settings.ai.provider,
                "error": f"{type(e).__name__}: {e}"}
    raw = data.get("data") or []
    models = []
    for m in raw:
        mid = str(m.get("id", "")).strip()
        if not mid:
            continue
        models.append({
            "id": mid,
            "name": (str(m.get("name") or "")).strip() or mid,
            # OpenAI /models has no pricing; OpenRouter's does (per million
            # tokens, in USD). Shown to help pick a cheap vs strong model.
            "prompt_price": m.get("pricing", {}).get("prompt") if isinstance(
                m.get("pricing"), dict) else None,
        })
    return {"ok": True, "models": models, "provider": settings.ai.provider,
            "error": None}


def call_structured(system: str, user: str, model_cls, *,
                    model: Optional[str] = None, temperature: float = 0):
    """Call the LLM and return its reply parsed into `model_cls` (a Pydantic
    model), or None if there's no API key.

    The reply is forced through JSON mode and then validated against the model —
    so a malformed or hallucinated shape can never leak downstream. On a
    validation failure we retry ONCE, feeding the error back; if it still fails,
    we raise. Callers that can degrade (e.g. reason-review falling back to the
    deterministic tags) should catch; callers that need correctness let it raise.
    """
    if not ai_available():
        return None
    from pydantic import ValidationError
    mdl = model or _MODEL
    messages = [{"role": "system", "content": system},
                {"role": "user", "content": user}]
    last_err: Optional[Exception] = None
    for _ in range(2):
        resp = _client().chat.completions.create(
            model=mdl, **sampling_kwargs(mdl, temperature),
            response_format={"type": "json_object"},
            messages=messages,
        )
        raw = resp.choices[0].message.content or ""
        try:
            return model_cls.model_validate_json(raw)
        except ValidationError as e:
            last_err = e
            messages.append({"role": "assistant", "content": raw})
            messages.append({"role": "user", "content":
                f"That reply did not match the required schema: {e}. "
                "Return ONLY valid JSON matching the schema, nothing else."})
    raise last_err  # both attempts failed validation


def check_connection() -> tuple[bool, str]:
    """Tiny live call to confirm the key + model work."""
    if not ai_available():
        return False, f"no {settings.ai.api_key_env} found"
    try:
        resp = _client().chat.completions.create(
            model=_MODEL,
            messages=[{"role": "user", "content": "reply with the single word: ok"}],
            **sampling_kwargs(_MODEL),
        )
        return True, f"{_MODEL}: {resp.choices[0].message.content.strip()}"
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"


# ---------------------------------------------------------------------------
# Generic column mapper — works with ANY spreadsheet
# ---------------------------------------------------------------------------

_MAPCOLS_SYSTEM = (
    "You are given the first rows of a spreadsheet as a JSON grid "
    "(a list of rows; each row is a list of cell values, left to right). "
    "Your job is to identify the header row and map each column to its "
    "semantic meaning.\n\n"
    "Find the HEADER row (the row with column labels), and for each column "
    "determine what it represents. Common financial fields include:\n"
    "  date           - a date column\n"
    "  name           - a person or entity name\n"
    "  description    - transaction description / narration\n"
    "  reference      - reference number / transaction ID\n"
    "  amount         - a single amount column\n"
    "  debit          - money going out\n"
    "  credit         - money coming in\n"
    "  balance        - running balance\n"
    "  category       - account category / type\n"
    "  status         - payment status\n"
    "  bank           - bank name\n"
    "  account_number - bank account number\n"
    "  other          - anything else (describe it)\n\n"
    "RULES: only map columns you can actually see in the grid. Never "
    "invent a column. If you can't determine a column's purpose, use "
    "'unknown'. Judge by BOTH the header text AND the sample values.\n\n"
    "Output ONLY JSON of this shape:\n"
    '{"header_row": int, "columns": {"<field_name>": int, ...}, '
    '"file_type": "statement|cashbook|payroll|invoices|receipts|other", '
    '"notes": "brief description of what this file appears to be"}'
)


def map_columns_ai(grid_preview: list) -> Optional[dict]:
    """Ask the AI which column is which for any spreadsheet.

    Returns {'header_row': int, 'columns': {...}, 'file_type': str} or None.
    Safe-by-default: no key -> None.
    """
    if not ai_available():
        return None
    try:
        user = "GRID (first rows):\n" + json.dumps(grid_preview, default=str, indent=1)
        resp = _client().chat.completions.create(
            model=_MODEL, **sampling_kwargs(_MODEL),
            response_format={"type": "json_object"},
            messages=[{"role": "system", "content": policy.preamble(policy.PARSE) + _MAPCOLS_SYSTEM},
                      {"role": "user", "content": user}],
        )
        return json.loads(resp.choices[0].message.content)
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# Plan narration — make the plan human-readable
# ---------------------------------------------------------------------------

_NARRATE_SYSTEM = (
    "You are a financial assistant helping someone understand a bank "
    "reconciliation plan. Rewrite the plan below in clear, plain English. "
    "Rules: (1) Do NOT invent, change, or recompute any number — only use "
    "figures present in the input. (2) Be concise: short sections, simple words. "
    "(3) Clearly restate any questions the human must answer before reconciling. "
    "(4) If something looks risky (money not tying out), say so plainly."
)


def narrate_plan(plan_text: str) -> str:
    """Turn plan text into a plain-English briefing.
    Falls back to returning the plan text unchanged if AI is unavailable."""
    if not ai_available():
        return plan_text
    try:
        resp = _client().chat.completions.create(
            model=_MODEL,
            messages=[
                {"role": "system", "content": policy.preamble(policy.ACCOUNTANT) + _NARRATE_SYSTEM},
                {"role": "user", "content": plan_text},
            ],
            **sampling_kwargs(_MODEL, 0.2),
        )
        return resp.choices[0].message.content.strip()
    except Exception as e:  # noqa: BLE001
        return f"[AI narration unavailable: {type(e).__name__}: {e}]\n\n{plan_text}"

"""Jev (TypeSafe System One) client — structured decisions, not text.

One job: classify why a residual (unmatched) item didn't reconcile, into a
fixed taxonomy, so the accountant's investigation prompt is denser than raw
unmatched rows. Never touches EXACT/FUZZY/SEMANTIC matching or the numbers a
report is built from — this is advisory input to the AI investigator only.

Safe-by-default: no key, a timeout, or an unexpected response shape all
degrade to None. A reconciliation must never depend on this being reachable.

Verified live direct against TypeSafe 2026-09-21 (POST /v1/systemone, model
"jev-1.13.0" — pinned, not "-latest", so the run stays reproducible even if
TypeSafe's default snapshot moves on). A 'choice' answer comes back as
{"type": "choice", "choice": "<label>", "probabilities": {label: prob, ...},
"confidence": <float>} — see _parse_choice. (OpenRouter's /api/v1/systemone
and Vercel AI Gateway's /v1/evaluate proxy the same underlying shape, so this
client works unmodified against any of the three — only config.py's
JevSettings needs to change.)
"""
from __future__ import annotations

from decimal import Decimal
from typing import Optional

from .config import settings

REASON_CRITERIA = {
    "rounding": "A small difference explained by kobo/cent rounding.",
    "fx": "A difference caused by a foreign-exchange conversion.",
    "unpresented_cheque": "A payment we've already recorded as gone out, "
                          "that hasn't hit the bank statement yet.",
    "uncredited_item": "Money we've already recorded as received, that the "
                       "bank hasn't shown as credited yet (deposit in transit).",
    "duplicate": "The same transaction entered twice on one side.",
    "reversal": "A transaction that failed or was reversed — an equal and "
                "opposite entry cancels it out, so net effect is zero.",
    "bank_charge": "A bank-initiated fee, charge, or interest item that was "
                   "never recorded on our side.",
    "error": "A plain data-entry mistake — wrong amount or wrong account, "
             "not a small systematic difference like rounding.",
    "unknown": "None of the above explain it; a human needs to look.",
}

TRANSACTION_TYPE_CRITERIA = {
    "personnel_cost": "Staff salary, wages, or ad-hoc staff pay.",
    "tax_remittance": "Tax withheld/remitted to a revenue authority (PAYE, VAT, WHT).",
    "overhead_cost": "Office running costs: maintenance, utilities, stationery, subscriptions.",
    "security_provision": "Security-related allowance or expense.",
    "capital_expenditure": "Investment in infrastructure, equipment, or renovation.",
    "vendor_payment": "Payment to a named company or person for goods/services, "
                      "when nothing else fits.",
    "subvention_grant": "Funds received from or paid to another government "
                        "agency, or a grant.",
    "bank_charge": "A bank-initiated fee or charge deducted by the bank.",
    "direct_credit": "Interest or another credit the bank pays in on its own.",
    "transfer_internal": "Movement between the organization's own accounts.",
    "reversal": "A refunded, failed, or reversed transaction — same bucket "
               "as a bounced/returned transfer.",
    "other": "None of the above; a human needs to look.",
}


def jev_available() -> bool:
    return bool(settings.jev.api_key)


def _post(state: str, questions: dict) -> Optional[dict]:
    """Raw call to the Decisions endpoint. Returns the parsed JSON body, or
    None on any failure — missing key, network error, timeout, non-2xx,
    or a body that isn't JSON."""
    if not jev_available():
        return None
    try:
        import httpx
        resp = httpx.post(
            settings.jev.base_url,
            headers={"Authorization": f"Bearer {settings.jev.api_key}",
                     "Content-Type": "application/json"},
            json={"model": settings.jev.model, "state": state, "questions": questions},
            timeout=httpx.Timeout(connect=10.0, read=30.0, write=10.0, pool=10.0),
        )
        resp.raise_for_status()
        return resp.json()
    except Exception:  # noqa: BLE001 — this call is advisory, never load-bearing
        return None


def _parse_choice(answer: dict) -> Optional[tuple[str, float]]:
    """(label, confidence) out of a 'choice' answer: {"choice": "<label>",
    "confidence": <float>, "probabilities": {...}}. Falls back to the argmax
    of `probabilities` if `choice`/`confidence` are ever missing, and to None
    (not a crash) if neither is present."""
    label = answer.get("choice")
    if isinstance(label, str):
        conf = answer.get("confidence")
        if isinstance(conf, (int, float)):
            return label, float(conf)
    dist = answer.get("probabilities")
    if isinstance(dist, dict) and dist:
        label = max(dist, key=dist.get)
        return label, float(dist[label])
    return None


def classify_discrepancy_reason(
    bank_narration: str,
    cashbook_description: str,
    amount_diff: Decimal,
    days_apart: Optional[int],
) -> Optional[dict]:
    """Classify why one residual item didn't reconcile.

    Returns {"reason": str, "confidence": float, "raw": dict} or None if Jev
    is unavailable/unreachable/unparseable. The caller (accountant prompt
    builder) must treat None the same as "no AI reason" — never block on it.
    """
    state = (
        f"Bank narration: {bank_narration!r}\n"
        f"Cashbook description: {cashbook_description!r}\n"
        f"Amount difference: {amount_diff}\n"
        f"Days apart: {days_apart if days_apart is not None else 'unknown'}"
    )
    questions = {
        "reason": {
            "type": "choice",
            "instructions": "Which best explains why these two records don't "
                            "line up exactly?",
            "criteria": REASON_CRITERIA,
        }
    }
    body = _post(state, questions)
    if body is None:
        return None
    answer = (body.get("answers") or {}).get("reason")
    if not isinstance(answer, dict):
        return None
    parsed = _parse_choice(answer)
    if parsed is None:
        return None
    label, confidence = parsed
    return {"reason": label, "confidence": confidence, "raw": body}


def classify_transaction_type(
    narration: str,
    amount: Decimal,
    station: Optional[str] = None,
) -> Optional[dict]:
    """Tag a bank-only line (no cashbook match to inherit a category from)
    with what kind of transaction it likely is. Advisory only — this never
    overwrites `rules.classify()`'s deterministic category; it's a suggestion
    for a human to turn into a permanent rule, same pattern as `review_rules`.

    Returns {"type": str, "confidence": float, "raw": dict} or None.
    """
    state = (
        f"Narration: {narration!r}\n"
        f"Amount: {amount}\n"
        f"Station/branch: {station or 'unknown'}"
    )
    questions = {
        "type": {
            "type": "choice",
            "instructions": "What kind of transaction is this?",
            "criteria": TRANSACTION_TYPE_CRITERIA,
        }
    }
    body = _post(state, questions)
    if body is None:
        return None
    answer = (body.get("answers") or {}).get("type")
    if not isinstance(answer, dict):
        return None
    parsed = _parse_choice(answer)
    if parsed is None:
        return None
    label, confidence = parsed
    return {"type": label, "confidence": confidence, "raw": body}

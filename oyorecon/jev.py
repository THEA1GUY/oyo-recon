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

import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from .config import settings

# Every confidence/probability Jev returns, appended here regardless of tier -
# not to calibrate anything automatically, just to build up real evidence for
# whether UNSURE_THRESHOLD/UNKNOWN_THRESHOLD are set right. Best-effort: a
# logging failure must never break a classification call.
CONFIDENCE_LOG_PATH = settings.output_dir / "jev_confidence_log.jsonl"


def _log_confidence(source: str, confidence: float) -> None:
    try:
        CONFIDENCE_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(CONFIDENCE_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "ts": datetime.now(timezone.utc).isoformat(),
                "source": source,
                "confidence": confidence,
                "tier": review_tier(confidence),
            }) + "\n")
    except Exception:  # noqa: BLE001 — logging is best-effort, never load-bearing
        pass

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
    "personnel_cost": "Staff salary, wages, or ad-hoc staff pay — PAYE withheld "
                      "from that pay is tax_remittance, not this.",
    "tax_remittance": "PAYE/WHT withheld from STAFF PAY and owed to a revenue "
                      "authority. Does NOT include VAT the bank itself deducts "
                      "on a transfer fee — that's bank_charge, see below.",
    "overhead_cost": "Office running costs: maintenance, utilities, stationery, subscriptions.",
    "security_provision": "Security-related allowance or expense.",
    "capital_expenditure": "Investment in infrastructure, equipment, or renovation.",
    "vendor_payment": "Payment to a named company or person for goods/services, "
                      "when nothing else fits.",
    "subvention_grant": "Funds received from or paid to another government "
                        "agency, or a grant.",
    "bank_charge": "A bank-initiated fee or charge deducted by the bank — "
                   "including a small COMM (commission) or VAT line that "
                   "immediately follows a transfer. A person or company name "
                   "appearing in a COMM/VAT narration is that transfer's "
                   "beneficiary, not the payee of the fee itself; the bank "
                   "is who's being paid.",
    "direct_credit": "Interest or another credit the bank pays in on its own.",
    "transfer_internal": "Movement between the organization's own accounts.",
    "reversal": "A refunded, failed, or reversed transaction — same bucket "
               "as a bounced/returned transfer.",
    "other": "None of the above; a human needs to look.",
}


# Two tiers below full trust. At/above UNSURE_THRESHOLD: auto-apply, same as
# the deterministic EXACT/FUZZY/SEMANTIC tiers already do without per-item
# sign-off. Between UNKNOWN_THRESHOLD and UNSURE_THRESHOLD: Jev has a real
# but weak lean — surface it to a human as "unsure, here's my best guess."
# Below UNKNOWN_THRESHOLD: no usable signal at all — surface as "unknown",
# don't even show a guess. Starting points, not measured numbers — there's
# no labeled dataset yet to calibrate against; tune once real outcomes show
# whether these are too loose or too tight.
UNSURE_THRESHOLD = 0.40
UNKNOWN_THRESHOLD = 0.10


def review_tier(confidence: float) -> str:
    """Classify a Jev confidence/probability into a trust tier:
      'trusted' — confidence >= 40%: auto-apply.
      'unsure'  — 10-40%: surface to a human with the guess attached.
      'unknown' — below 10%: no real signal; surface without a guess.
    """
    if confidence < UNKNOWN_THRESHOLD:
        return "unknown"
    if confidence < UNSURE_THRESHOLD:
        return "unsure"
    return "trusted"


def needs_human_review(confidence: float) -> bool:
    """True for either 'unsure' or 'unknown' — kept as a simple boolean gate
    for callers that just need auto-apply vs. not, without caring which tier."""
    return confidence < UNSURE_THRESHOLD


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


def _parse_noul(answer: dict) -> Optional[float]:
    """A 'noul' answer is just {"type": "noul", "noul": <float 0-1>} — no
    confidence field, the probability itself is the whole answer."""
    val = answer.get("noul")
    return float(val) if isinstance(val, (int, float)) else None


MATCH_SCORE_RUBRIC = ["weak_reference_match", "some_similarity",
                      "strong_similarity", "deterministic_match"]


def _parse_score(answer: dict) -> Optional[dict]:
    """A 'score' answer: {"score": <float, interpolated position in the
    rubric list>, "confidence": <float>, "legend": {"0": label, ...},
    "probabilities": {"0": prob, ...}}. Returns {"score", "label" (nearest
    rubric entry), "confidence"} or None if the shape is unexpected."""
    score = answer.get("score")
    conf = answer.get("confidence")
    if not isinstance(score, (int, float)) or not isinstance(conf, (int, float)):
        return None
    legend = answer.get("legend")
    label = legend.get(str(round(score))) if isinstance(legend, dict) else None
    return {"score": float(score), "label": label, "confidence": float(conf)}


def check_pair_plausible(
    bank_narration: str,
    cashbook_description: str,
    amount_diff: Decimal,
    days_apart: Optional[int],
) -> Optional[dict]:
    """Cascade stage 1: could these two records plausibly be the same
    real-world transaction at all? Run this BEFORE classify_discrepancy_reason
    — asking "why doesn't it match" about a coincidental pairing (two
    unrelated records that happen to have similar amounts) produces a
    confident-sounding but meaningless answer, which is exactly what the
    "closest amount, no date check" pairing bug produced during testing.

    Asks two independent, differently-framed questions in one call against
    the same state: a noul yes/no lean, and a rubric-based score. Two signals
    that could disagree are more useful than one, and a score question judges
    "how well does this correlate" differently than a yes/no "is this real" —
    unlike asking the same question twice, which just repeats one blind spot.

    Returns {"plausible": <noul 0-1>, "match_score": <float>,
    "match_label": <str>, "match_confidence": <float>, "raw": dict} or None
    if Jev is unavailable/unreachable. A low `plausible` means: discard this
    pair, don't bother asking why it doesn't match.
    """
    state = (
        f"Bank narration: {bank_narration!r}\n"
        f"Cashbook description: {cashbook_description!r}\n"
        f"Amount difference: {amount_diff}\n"
        f"Days apart: {days_apart if days_apart is not None else 'unknown'}"
    )
    questions = {
        "plausible": {
            "type": "noul",
            "instructions": "Could these two records plausibly be the same "
                            "real-world transaction, given the amount and date?",
        },
        "match_confidence": {
            "type": "score",
            "instructions": "Rate the overall correlation between the bank "
                            "line and the cashbook entry.",
            "criteria": MATCH_SCORE_RUBRIC,
        },
    }
    body = _post(state, questions)
    if body is None:
        return None
    answers = body.get("answers") or {}
    plausible_answer = answers.get("plausible")
    score_answer = answers.get("match_confidence")
    if not isinstance(plausible_answer, dict) or not isinstance(score_answer, dict):
        return None
    noul = _parse_noul(plausible_answer)
    parsed_score = _parse_score(score_answer)
    if noul is None or parsed_score is None:
        return None
    _log_confidence("check_pair_plausible.plausible", noul)
    _log_confidence("check_pair_plausible.match_confidence", parsed_score["confidence"])
    return {
        "plausible": noul,
        "match_score": parsed_score["score"],
        "match_label": parsed_score["label"],
        "match_confidence": parsed_score["confidence"],
        "raw": body,
    }


def pick_best_candidate(
    anchor_narration: str,
    anchor_amount: Decimal,
    candidates: list[dict],
) -> Optional[dict]:
    """Cascade stage 2: when more than one candidate is equally plausible by
    amount + date alone (the real ambiguity found in testing: one ₦1,035,000
    bank transfer looked equally close to two different ₦1,045,000 cashbook
    entries), ask which one the narration text actually supports.

    `candidates`: each {"id": str, "description": str, "amount": Decimal,
    "days_apart": int}. Needs at least 2 — with only one candidate there's
    nothing to disambiguate.

    Returns {"choice": <candidate id>, "confidence": float, "raw": dict} or None.
    """
    if len(candidates) < 2:
        return None
    state = (
        f"Bank narration: {anchor_narration!r}\n"
        f"Bank amount: {anchor_amount}\n"
        "Candidate cashbook entries competing for this one bank line:\n" +
        "\n".join(f"  [{c['id']}] {c['description']!r} amount={c['amount']} "
                  f"days_apart={c['days_apart']}" for c in candidates)
    )
    criteria = {c["id"]: f"{c['description']!r}, amount {c['amount']}, "
                         f"{c['days_apart']} days apart" for c in candidates}
    questions = {
        "best_match": {
            "type": "choice",
            "instructions": "Which candidate is most likely the true "
                            "counterpart to this bank line?",
            "criteria": criteria,
        }
    }
    body = _post(state, questions)
    if body is None:
        return None
    answer = (body.get("answers") or {}).get("best_match")
    if not isinstance(answer, dict):
        return None
    parsed = _parse_choice(answer)
    if parsed is None:
        return None
    label, confidence = parsed
    _log_confidence("pick_best_candidate", confidence)
    return {"choice": label, "confidence": confidence, "raw": body}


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
    _log_confidence("classify_discrepancy_reason", confidence)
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
    _log_confidence("classify_transaction_type", confidence)
    return {"type": label, "confidence": confidence, "raw": body}


DUPLICATE_RISK_RUBRIC = ["unique_transaction", "similar_but_distinct",
                        "likely_duplicate", "exact_duplicate"]


def score_duplicate_risk(
    narration: str,
    amount: Decimal,
    recent_history: list[dict],
) -> Optional[dict]:
    """Score the risk that a bank line duplicates something already cleared
    recently — the real pattern found in testing (a cashbook posting entered
    twice, one day apart, same amount). A graduated score is more useful than
    a plain yes/no here, since "similar but distinct" (a routine recurring
    payment to the same vendor) needs to be told apart from "likely the exact
    same payment entered twice."

    `recent_history`: list of {"narration": str, "amount": Decimal, "date": str}
    already-cleared items to compare against. Returns {"score": float,
    "label": str, "confidence": float, "raw": dict} or None.
    """
    if not recent_history:
        return None
    state = (
        f"Current bank line: {narration!r}, amount {amount}\n"
        "Recently cleared history:\n" +
        "\n".join(f"  {h['narration']!r}, amount {h['amount']}, {h['date']}"
                  for h in recent_history)
    )
    questions = {
        "duplicate_risk": {
            "type": "score",
            "instructions": "Compare the current bank line against the "
                            "cleared history. Score the risk that this is a "
                            "duplicate of an already-cleared payment.",
            "criteria": DUPLICATE_RISK_RUBRIC,
        }
    }
    body = _post(state, questions)
    if body is None:
        return None
    answer = (body.get("answers") or {}).get("duplicate_risk")
    if not isinstance(answer, dict):
        return None
    parsed = _parse_score(answer)
    if parsed is None:
        return None
    _log_confidence("score_duplicate_risk", parsed["confidence"])
    parsed["raw"] = body
    return parsed


NARRATION_QUALITY_RUBRIC = ["no_useful_identifiers", "partial_identifiers",
                           "clear_identifiers", "fully_identified"]


def score_narration_quality(narration: str) -> Optional[dict]:
    """Score whether a bank narration carries enough information to be worth
    matching at all, before spending any matching effort on it. A narration
    like 'WIRE IN TRN: 000000000000 /NONREF/' has nothing to match against —
    skip straight to a human/suspense bucket instead of running it through
    fuzzy/semantic/Jev matching for no benefit.

    Returns {"score": float, "label": str, "confidence": float, "raw": dict} or None.
    """
    state = f"Bank narration: {narration!r}"
    questions = {
        "quality": {
            "type": "score",
            "instructions": "Score how much useful identifying information "
                            "(a name, an invoice/reference number, a clear "
                            "purpose) this narration contains.",
            "criteria": NARRATION_QUALITY_RUBRIC,
        }
    }
    body = _post(state, questions)
    if body is None:
        return None
    answer = (body.get("answers") or {}).get("quality")
    if not isinstance(answer, dict):
        return None
    parsed = _parse_score(answer)
    if parsed is None:
        return None
    _log_confidence("score_narration_quality", parsed["confidence"])
    parsed["raw"] = body
    return parsed


OVERPAYMENT_CRITERIA = {
    "refund_due": "The recipient was paid too much; the excess should come back to us.",
    "advance_for_future_period": "A legitimate early/advance payment against an "
                                 "upcoming obligation, not an error.",
    "data_entry_error": "Likely a data-entry mistake — wrong amount or extra digit.",
    "unexplained_overpayment": "None of the above explain it; a human needs to look.",
}


def classify_overpayment(
    description: str,
    expected_amount: Decimal,
    actual_amount: Decimal,
) -> Optional[dict]:
    """Classify why a payment came out higher than expected — the real
    pattern found in testing ('Overpayment by bank to ECBIR'). Separate from
    classify_discrepancy_reason because an overpayment needs a different
    downstream action (recover the excess vs. explain a shortfall), not just
    a different label.

    Returns {"reason": str, "confidence": float, "raw": dict} or None.
    """
    state = (
        f"Description: {description!r}\n"
        f"Expected amount: {expected_amount}\n"
        f"Actual amount paid: {actual_amount}\n"
        f"Overpayment: {actual_amount - expected_amount}"
    )
    questions = {
        "overpayment_reason": {
            "type": "choice",
            "instructions": "Why was more paid out than expected?",
            "criteria": OVERPAYMENT_CRITERIA,
        }
    }
    body = _post(state, questions)
    if body is None:
        return None
    answer = (body.get("answers") or {}).get("overpayment_reason")
    if not isinstance(answer, dict):
        return None
    parsed = _parse_choice(answer)
    if parsed is None:
        return None
    label, confidence = parsed
    _log_confidence("classify_overpayment", confidence)
    return {"reason": label, "confidence": confidence, "raw": body}


# Exactly accountant.py's own _RECOMMENDATIONS vocabulary (accountant.py:46) -
# reused verbatim, not a parallel taxonomy, so a Jev-proposed recommendation
# is directly usable by _Office.resolve() without any translation step.
RECOMMENDATION_CRITERIA = {
    "post_to_cashbook": "The cashbook needs an entry it doesn't have — post it.",
    "timing": "Already recorded on one side, just hasn't cleared/shown on the "
             "other side yet — no entry moves, it clears on its own.",
    "research": "Cannot be resolved from the records alone — needs looking into "
               "further (a counterparty identity, an ambiguous pattern).",
    "needs_client_records": "Cannot be established from the documents provided at "
                            "all — the client must supply something specific.",
    "exception": "A genuine error or irregularity (e.g. a lone reversal with no "
                "paired original) — flag it, don't quietly post it.",
}


def evaluate_pair(
    bank_narration: str,
    cashbook_description: str,
    amount_diff: Decimal,
    days_apart: Optional[int],
    extra_reason_criteria: Optional[dict] = None,
) -> Optional[dict]:
    """Batched version of check_pair_plausible + classify_discrepancy_reason,
    plus a recommendation: one call, four questions, evaluated in parallel
    against the same state - Jev's own docs note that adding questions
    "barely changes the response time," so this is strictly better than
    separate round-trips for the same pair. All labeling still comes from
    Jev; code only decides which answer to trust (review_tier), never what
    the label is.

    `extra_reason_criteria`: standing custom classifiers a human has added
    (see pipeline.load_instructions) — merged into REASON_CRITERIA for THIS
    call only, never mutating the module-level dict. A custom label can
    override a built-in one of the same name; that's how a human corrects a
    rule, not a name collision to guard against.

    Returns {"plausible", "match_score", "match_label", "match_confidence",
    "reason", "reason_confidence", "recommendation", "recommendation_confidence",
    "raw"} or None.
    """
    state = (
        f"Bank narration: {bank_narration!r}\n"
        f"Cashbook description: {cashbook_description!r}\n"
        f"Amount difference: {amount_diff}\n"
        f"Days apart: {days_apart if days_apart is not None else 'unknown'}"
    )
    reason_criteria = ({**REASON_CRITERIA, **extra_reason_criteria}
                       if extra_reason_criteria else REASON_CRITERIA)
    questions = {
        "plausible": {
            "type": "noul",
            "instructions": "Could these two records plausibly be the same "
                            "real-world transaction, given the amount and date?",
        },
        "match_confidence": {
            "type": "score",
            "instructions": "Rate the overall correlation between the bank "
                            "line and the cashbook entry.",
            "criteria": MATCH_SCORE_RUBRIC,
        },
        "reason": {
            "type": "choice",
            "instructions": "Which best explains why these two records don't "
                            "line up exactly?",
            "criteria": reason_criteria,
        },
        "recommendation": {
            "type": "choice",
            "instructions": "What should a person DO about this pair?",
            "criteria": RECOMMENDATION_CRITERIA,
        },
    }
    body = _post(state, questions)
    if body is None:
        return None
    answers = body.get("answers") or {}
    plausible_a, score_a, reason_a, rec_a = (
        answers.get("plausible"), answers.get("match_confidence"),
        answers.get("reason"), answers.get("recommendation"))
    if not all(isinstance(a, dict) for a in (plausible_a, score_a, reason_a, rec_a)):
        return None
    noul = _parse_noul(plausible_a)
    parsed_score = _parse_score(score_a)
    parsed_reason = _parse_choice(reason_a)
    parsed_rec = _parse_choice(rec_a)
    if noul is None or parsed_score is None or parsed_reason is None or parsed_rec is None:
        return None
    reason_label, reason_confidence = parsed_reason
    rec_label, rec_confidence = parsed_rec
    _log_confidence("evaluate_pair.plausible", noul)
    _log_confidence("evaluate_pair.match_confidence", parsed_score["confidence"])
    _log_confidence("evaluate_pair.reason", reason_confidence)
    _log_confidence("evaluate_pair.recommendation", rec_confidence)
    return {
        "plausible": noul,
        "match_score": parsed_score["score"],
        "match_label": parsed_score["label"],
        "match_confidence": parsed_score["confidence"],
        "reason": reason_label,
        "reason_confidence": reason_confidence,
        "recommendation": rec_label,
        "recommendation_confidence": rec_confidence,
        "raw": body,
    }


def audit_explanation(
    category: str,
    evidence: str,
    recommendation: str,
) -> Optional[dict]:
    """Final QA pass, run once per assembled explanation (the accountant's own
    rulings AND the auto-applied Jev ones alike): does the STATED evidence
    actually support this category/recommendation? This audits the
    REASONING, not the transaction — a genuinely different check than
    classify_discrepancy_reason/evaluate_pair, which classify the pair
    itself. A single noul lean, not a reclassification.

    Returns {"supported": <noul 0-1>, "raw": dict} or None if Jev is
    unavailable/unreachable/unparseable — the caller must treat that as "no
    audit opinion," never as a finding either way.
    """
    state = (
        f"Conclusion (category): {category!r}\n"
        f"Stated evidence: {evidence!r}\n"
        f"Recommendation: {recommendation!r}"
    )
    questions = {
        "supported": {
            "type": "noul",
            "instructions": "Does the stated evidence actually support this "
                            "conclusion and recommendation? If the evidence "
                            "itself states a confidence/probability number, "
                            "WEIGH IT: a low confidence stated in the evidence "
                            "(e.g. 'error, 41% confidence') is itself a reason "
                            "to answer LOW here, even if the reasoning reads "
                            "plausibly otherwise — do not round a weak stated "
                            "confidence up to a well-supported conclusion. "
                            "Answer low if the evidence is vague, names no "
                            "real source, admits it was not independently "
                            "investigated/verified, cites a confidence below "
                            "50%, or doesn't logically lead to this "
                            "category/action.",
        }
    }
    body = _post(state, questions)
    if body is None:
        return None
    answer = (body.get("answers") or {}).get("supported")
    if not isinstance(answer, dict):
        return None
    noul = _parse_noul(answer)
    if noul is None:
        return None
    _log_confidence("audit_explanation", noul)
    return {"supported": noul, "raw": body}


def audit_explanation_corroborated(
    category: str,
    evidence: str,
    recommendation: str,
) -> Optional[dict]:
    """audit_explanation, corroborated by a second independent call against
    the SAME state, so the QA pass doesn't rest on one LLM sample.

    Live testing found audit_explanation genuinely unreliable on a single
    call: fed evidence that literally read "Auto-applied, not independently
    investigated by the accountant" at 41% Jev confidence, it answered 63%
    "supported" -- not flagged. Two independent calls that land in the SAME
    review_tier corroborate each other; two that land in DIFFERENT tiers mean
    the question itself is ambiguous on this case, which is a finding in its
    own right, not something to average away.

    Returns, on agreement: {"supported": <the weaker of the two>,
    "agreement": True, "first": float, "second": float, "raw": [dict, dict]}.
    On disagreement: {"supported": None, "agreement": False, "first": float,
    "second": float, "raw": [dict, dict]} -- callers must treat disagreement
    itself as "needs a human," same footing as the 'unknown' tier, never
    compute a trust decision from a None `supported`.

    Returns None only if EITHER call itself failed/unreachable -- the usual
    "no audit opinion" degrade, never a partial result.
    """
    first = audit_explanation(category, evidence, recommendation)
    second = audit_explanation(category, evidence, recommendation)
    if first is None or second is None:
        return None
    agree = review_tier(first["supported"]) == review_tier(second["supported"])
    return {
        "supported": min(first["supported"], second["supported"]) if agree else None,
        "agreement": agree,
        "first": first["supported"],
        "second": second["supported"],
        "raw": [first["raw"], second["raw"]],
    }


INSTRUCTION_ROUTING_CRITERIA = {
    "investigation_note": "Guidance for THIS analysis only -- a fact, a "
                          "caveat, a one-off correction ('the March "
                          "statement is a corrected re-issue, ignore date "
                          "mismatches that month'). Does not describe a "
                          "recurring transaction pattern.",
    "jev_classifier": "A durable rule about a RECURRING pattern, reusable on "
                      "future engagements too (e.g. 'payments to Sunrise "
                      "Equipment are maintenance, not a vendor payment', "
                      "'anything under N100 difference is rounding').",
}


def route_custom_instruction(text: str) -> Optional[dict]:
    """Decide what a human's free-text instruction is FOR: one-off guidance
    for the AI investigator (investigation_note), or a durable pattern worth
    adding to Jev's own classification criteria (jev_classifier) so future
    engagements benefit too -- replaces the old pre-run plan-and-approve
    step, which only ever produced a one-time file-scope briefing.

    Returns {"kind": str, "confidence": float, "raw": dict} or None if Jev
    is unavailable/unreachable/unparseable. Callers must default an
    unroutable instruction to "investigation_note" -- the safe, always-valid
    fallback (every saved instruction is investigation context regardless of
    kind; jev_classifier is an ADDITIONAL destination, not a replacement)."""
    state = f"Instruction: {text!r}"
    questions = {
        "kind": {
            "type": "choice",
            "instructions": "What is this instruction for?",
            "criteria": INSTRUCTION_ROUTING_CRITERIA,
        }
    }
    body = _post(state, questions)
    if body is None:
        return None
    answer = (body.get("answers") or {}).get("kind")
    if not isinstance(answer, dict):
        return None
    parsed = _parse_choice(answer)
    if parsed is None:
        return None
    label, confidence = parsed
    _log_confidence("route_custom_instruction", confidence)
    return {"kind": label, "confidence": confidence, "raw": body}


def evaluate_bank_only(
    narration: str,
    amount: Decimal,
    station: Optional[str] = None,
) -> Optional[dict]:
    """Batched version of score_narration_quality + classify_transaction_type
    for a bank line with no cashbook candidate at all: one call, two
    questions. Same batching rationale as evaluate_pair.

    Returns {"quality_score", "quality_label", "quality_confidence",
    "type", "type_confidence", "raw"} or None.
    """
    state = (
        f"Narration: {narration!r}\n"
        f"Amount: {amount}\n"
        f"Station/branch: {station or 'unknown'}"
    )
    questions = {
        "quality": {
            "type": "score",
            "instructions": "Score how much useful identifying information "
                            "(a name, an invoice/reference number, a clear "
                            "purpose) this narration contains.",
            "criteria": NARRATION_QUALITY_RUBRIC,
        },
        "type": {
            "type": "choice",
            "instructions": "What kind of transaction is this?",
            "criteria": TRANSACTION_TYPE_CRITERIA,
        },
    }
    body = _post(state, questions)
    if body is None:
        return None
    answers = body.get("answers") or {}
    quality_a, type_a = answers.get("quality"), answers.get("type")
    if not isinstance(quality_a, dict) or not isinstance(type_a, dict):
        return None
    parsed_quality = _parse_score(quality_a)
    parsed_type = _parse_choice(type_a)
    if parsed_quality is None or parsed_type is None:
        return None
    type_label, type_confidence = parsed_type
    _log_confidence("evaluate_bank_only.quality", parsed_quality["confidence"])
    _log_confidence("evaluate_bank_only.type", type_confidence)
    return {
        "quality_score": parsed_quality["score"],
        "quality_label": parsed_quality["label"],
        "quality_confidence": parsed_quality["confidence"],
        "type": type_label,
        "type_confidence": type_confidence,
        "raw": body,
    }

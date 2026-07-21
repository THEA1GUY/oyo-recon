"""Diff two reconciliation runs.

Runs are immutable versions (like git commits): the AI may reach a different
conclusion on a second pass, and that is not a bug to hide — it is the most
useful signal in the system. Where two runs AGREE, confidence is high and nobody
needs to look. Where they DISAGREE, that is precisely the judgement call to put
in front of the accountant.

So this module answers one question: what changed between version A and version
B, and which disagreements are worth a human's time (ranked by money)?
"""
from __future__ import annotations

import json
from decimal import Decimal
from typing import Optional

from . import storage
from .money import quantize

_ZERO = Decimal("0")


def _load(run_id: int) -> Optional[dict]:
    conn = storage.connect()
    raw = storage.get_run_result(conn, run_id)
    return json.loads(raw) if raw else None


def _items_by_ref(result: dict) -> dict:
    """Every reconciling item across all months, keyed by its stable ref."""
    out = {}
    for m in result.get("monthly_results", []):
        for i in m.get("reconciling_items", []):
            out[i["ref"]] = {**i, "period": m.get("period")}
    return out


def diff_runs(run_a: int, run_b: int) -> dict:
    """Compare two runs. Returns headline movements plus per-item disagreements.

    An item that changed CATEGORY is a classification disagreement — the AI
    changed its mind. Ranked by absolute amount, because a reclassified NGN 200m
    inflow matters and a reclassified NGN 25 fee does not.
    """
    a, b = _load(run_a), _load(run_b)
    if a is None or b is None:
        return {"ok": False,
                "error": f"missing stored result for run "
                         f"{run_a if a is None else run_b}"}

    def headline(r: dict) -> dict:
        mr = r.get("monthly_results") or []
        last = mr[-1] if mr else {}
        ys = r.get("year_summary") or {}
        bank = Decimal(str(last.get("bank_closing", "0")))
        cash = Decimal(str(last.get("cashbook_closing", "0")))
        return {
            "months": len(mr),
            "bank_closing": str(bank),
            "cashbook_closing": str(cash),
            "difference": str(quantize(bank - cash)),
            "unreconciled_variance": str(ys.get("total_unreconciled_variance", "0")),
            "needs_confirmation": ys.get("total_needs_confirmation", 0),
        }

    ha, hb = headline(a), headline(b)
    ia, ib = _items_by_ref(a), _items_by_ref(b)

    changed, only_a, only_b = [], [], []
    for ref, item_a in ia.items():
        item_b = ib.get(ref)
        if item_b is None:
            only_a.append(item_a)
            continue
        if item_a.get("category") != item_b.get("category"):
            changed.append({
                "ref": ref,
                "period": item_a.get("period"),
                "date": item_a.get("date"),
                "description": item_a.get("description", "")[:80],
                "amount": item_a.get("amount"),
                "from": item_a.get("category"),
                "to": item_b.get("category"),
            })
    for ref, item_b in ib.items():
        if ref not in ia:
            only_b.append(item_b)

    changed.sort(key=lambda x: -abs(Decimal(str(x["amount"]))))
    moved = quantize(sum((abs(Decimal(str(c["amount"]))) for c in changed), _ZERO))

    return {
        "ok": True,
        "run_a": run_a, "run_b": run_b,
        "headline_a": ha, "headline_b": hb,
        "variance_moved": str(quantize(
            Decimal(hb["unreconciled_variance"]) - Decimal(ha["unreconciled_variance"]))),
        "difference_moved": str(quantize(
            Decimal(hb["difference"]) - Decimal(ha["difference"]))),
        "reclassified_count": len(changed),
        "reclassified_value": str(moved),
        "reclassified": changed[:50],      # ranked, biggest money first
        "only_in_a": len(only_a),
        "only_in_b": len(only_b),
    }


def agreement_report(run_a: int, run_b: int) -> dict:
    """Turn a diff into the question a human should answer.

    Two runs agreeing on an item is evidence it is safe to accept. Two runs
    disagreeing is the system admitting uncertainty — surface those, worst
    (largest) first, as explicit questions rather than burying them.
    """
    d = diff_runs(run_a, run_b)
    if not d.get("ok"):
        return d
    questions = []
    for c in d["reclassified"][:10]:
        questions.append({
            "amount": c["amount"],
            "period": c["period"],
            "description": c["description"],
            "question": (f"This was classified '{c['from']}' in run #{run_a} but "
                         f"'{c['to']}' in run #{run_b}. Which is correct?"),
            "options": [c["from"], c["to"], "something else"],
        })
    d["questions"] = questions
    return d

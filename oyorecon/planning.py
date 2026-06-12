"""Reconciliation PLAN generator — facts-driven, AI-discovered, human-approved.

No hardcoded category names or scripted questions anymore. The plan is:
  * FACTS              — code-computed, generic (facts.py)
  * deterministic floor — findings derived straight from the facts (always there)
  * AI findings         — discrepancies the AI spotted, each GROUNDED + verified
  * unverified flags    — things the AI raised but couldn't ground (clearly marked)
  * questions           — AI-written, plus a generic safety-net set

Nothing reconciles until a human approves the plan. The AI proposes, code
verifies every number, the human decides.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .ai import ai_available, run_analysis
from .facts import Facts, _adhoc_period as adhoc_period  # noqa: F401 (re-exported)
from .facts import build_facts


@dataclass
class DraftPlan:
    facts: dict = field(default_factory=dict)
    deterministic_findings: list = field(default_factory=list)
    batch_evidence: list = field(default_factory=list)     # adhoc try-options per month
    ai_findings: list = field(default_factory=list)        # verified AI observations
    unverified_flags: list = field(default_factory=list)   # AI couldn't ground these
    questions: list = field(default_factory=list)
    used_ai: bool = False
    human_feedback: str = ""                # the human's reply this draft answered

    def to_dict(self) -> dict:
        return asdict(self)


def _deterministic_findings(facts: Facts) -> list:
    """Findings derived directly from the facts — generic, no hardcoded names.
    These always appear, with or without AI."""
    out = []
    for c in facts.conflicts:
        out.append({
            "kind": "CONFLICT",
            "text": f"{c['period']} {c['shape']}: conflicting totals "
                    f"{c['differing_totals']} — {c['note']}"})
    for s in facts.sign_flips:
        out.append({
            "kind": "SIGN_FLIP",
            "text": f"'{s['category']}' flows BOTH ways across months "
                    f"(money-in: {s['months_money_in']}, "
                    f"money-out: {s['months_money_out']}). Possible mixed "
                    f"funding/payment in one column — verify."})
    tie = facts.integrity.get("cashbook_tieout")
    if tie and tie["breaks"]:
        out.append({
            "kind": "BALANCE_BREAK",
            "text": f"Cashbook ties on {tie['tied']}/{tie['checkpoints']} "
                    f"checkpoints; {tie['breaks']} genuine break(s) to investigate."})
    if facts.integrity.get("cashbook_checksum_fails"):
        out.append({
            "kind": "CHECKSUM",
            "text": f"{facts.integrity['cashbook_checksum_fails']} cashbook row(s) "
                    f"where category cells don't sum to the TOTAL column."})
    miss = facts.coverage.get("months_missing_adhoc") or []
    if miss:
        out.append({
            "kind": "COVERAGE",
            "text": f"No adhoc/salary backup for {miss} — those months can't be "
                    f"salary-reconciled until the files are provided."})
    return out


def _safety_questions(facts: Facts) -> list:
    """Generic, data-triggered questions — the floor under the AI's questions."""
    qs = [{"question": "Confirm the months to reconcile (the overlap).",
           "why": "Sources cover different ranges."}]
    if facts.conflicts:
        qs.append({"question": "For the periods with conflicting totals, which "
                   "figure is authoritative?",
                   "why": "Two sources disagree; code can't pick the truth."})
    if facts.sign_flips:
        qs.append({"question": "Some categories show money flowing both ways — "
                   "are these mixing funding (in) with payments (out)?",
                   "why": "A column with both flows makes its total misleading."})
    return qs


def build_plan(bundle, with_ai: bool = True,
               feedback: str | None = None) -> DraftPlan:
    facts = build_facts(bundle)
    plan = DraftPlan(facts=facts.to_dict(), human_feedback=feedback or "")
    plan.deterministic_findings = _deterministic_findings(facts)
    plan.questions = _safety_questions(facts)

    # Batch (adhoc) dry-run: try each candidate source against the bank and show
    # the evidence (which total ties to a real bulk transfer). Nothing committed.
    from .batch import try_options
    adhoc_periods = sorted({adhoc_period(t.file) for t in bundle.adhoc_tables
                            if adhoc_period(t.file)})
    for per in adhoc_periods:
        tables = [t for t in bundle.adhoc_tables if adhoc_period(t.file) == per]
        plan.batch_evidence.append(
            try_options(per, tables, bundle.statement_lines))

    if with_ai and ai_available():
        res = run_analysis(facts, human_feedback=feedback)
        plan.used_ai = True
        plan.ai_findings = res.verified
        plan.unverified_flags = [
            {"observation": o, "ungrounded": bad} for o, bad in res.unverified]
        # AI questions first, then the safety-net ones
        plan.questions = (res.questions or []) + plan.questions
    return plan


def render_plan_text(plan: DraftPlan) -> str:
    L = ["=" * 70,
         "RECONCILIATION PLAN  (review & edit, then approve before reconciling)",
         "=" * 70, ""]
    if getattr(plan, "human_feedback", ""):
        L += [f"YOUR INSTRUCTION, APPLIED TO THIS DRAFT: {plan.human_feedback}", ""]
    L.append("INPUTS:")
    for i in plan.facts.get("inputs", []):
        L.append(f"  • {i.get('file')}  [{i.get('kind')}]  "
                 f"months {i.get('months')}")
    cov = plan.facts.get("coverage", {})
    L += ["", "COVERAGE:",
          f"  statement: {cov.get('statement_months')}",
          f"  cashbook:  {cov.get('cashbook_months')}",
          f"  adhoc:     {cov.get('adhoc_months')}"]

    L += ["", "DETERMINISTIC FINDINGS (code-certain):"]
    for f in plan.deterministic_findings:
        L.append(f"  • [{f['kind']}] {f['text']}")

    if plan.batch_evidence:
        L += ["", "SALARY BATCH DRY-RUN (tried each source vs the bank):"]
        for ev in plan.batch_evidence:
            L.append(f"  {ev['period']}:")
            for o in ev["options"]:
                bulk = o["bulk_payment_candidates"]
                near = f"matches bank {bulk[0]['amount']} (off {bulk[0]['off_by']})" \
                    if bulk else "no bulk match found"
                L.append(f"      {o['source']:14} total {o['support_total']:>14} "
                         f"-> {near}")
            L.append(f"      ? {ev['question']}")

    L += ["", f"AI FINDINGS (verified — every number grounded){'' if plan.used_ai else ' [AI off]'}:"]
    for o in plan.ai_findings:
        sev = o.get("severity", "info").upper()
        L.append(f"  • [{sev}] {o.get('title')}: {o.get('detail')}")
    if plan.unverified_flags:
        L += ["", "⚠ AI FLAGS THAT COULD NOT BE GROUNDED (verify manually, NOT trusted):"]
        for u in plan.unverified_flags:
            o = u["observation"]
            L.append(f"  • {o.get('title')}: {o.get('detail')}  "
                     f"(ungrounded: {u['ungrounded']})")

    L += ["", "QUESTIONS FOR YOU (edit/answer before approving):"]
    for q in plan.questions:
        if isinstance(q, dict):
            L.append(f"  ? {q.get('question')}")
            if q.get("why"):
                L.append(f"      ({q['why']})")
        else:
            L.append(f"  ? {q}")
    L += ["", "=" * 70]
    return "\n".join(L)

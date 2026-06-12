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


_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _fmt_month(ym: str) -> str:
    """'2025-03' -> 'Mar 2025' (anything unparseable passes through)."""
    try:
        y, m = ym.split("-")
        return f"{_MONTHS[int(m) - 1]} {y}"
    except (ValueError, IndexError):
        return ym


def months_human(months) -> str:
    """['2025-01','2025-02','2025-03','2025-06'] -> 'Jan–Mar 2025 and Jun 2025'.
    Turns raw period lists into readable ranges so the plan reads like a
    document, not a data dump."""
    keys = sorted(set(months or []))
    if not keys:
        return "none"
    nums = []
    for k in keys:
        try:
            y, m = k.split("-")
            nums.append(int(y) * 12 + int(m) - 1)
        except ValueError:
            return ", ".join(keys)          # unknown shape — show as-is
    runs, start = [], 0
    for i in range(1, len(nums) + 1):
        if i == len(nums) or nums[i] != nums[i - 1] + 1:
            a, b = keys[start], keys[i - 1]
            runs.append(_fmt_month(a) if a == b
                        else f"{_fmt_month(a)}–{_fmt_month(b)}")
            start = i
    if len(runs) == 1:
        return runs[0]
    return ", ".join(runs[:-1]) + " and " + runs[-1]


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
        n_in = len(s["months_money_in"])
        n_out = len(s["months_money_out"])
        out.append({
            "kind": "SIGN_FLIP",
            "text": f"'{s['category']}' carries money BOTH ways — in during "
                    f"{n_in} month(s) ({months_human(s['months_money_in'])}), "
                    f"out during {n_out} month(s) "
                    f"({months_human(s['months_money_out'])}). One column may "
                    f"be mixing funding with payments — verify."})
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
            "text": f"No salary backup files for {len(miss)} month(s) "
                    f"({months_human(miss)}) — those months can't be "
                    f"salary-checked until the files are provided."})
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
    bar = "-" * 70
    L = ["=" * 70,
         "RECONCILIATION PLAN",
         "Review it, reply with any changes, then approve before reconciling.",
         "=" * 70]
    if getattr(plan, "human_feedback", ""):
        L += ["", "YOUR INSTRUCTION, APPLIED TO THIS DRAFT:",
              f"  {plan.human_feedback}"]

    L += ["", "WHAT WAS PROVIDED", bar]
    kind_names = {"bank_statement": "Bank statement", "cashbook_matrix": "Cashbook",
                  "adhoc": "Salary backup"}
    for i in plan.facts.get("inputs", []):
        months = str(i.get("months") or "")
        if ".." in months:
            a, _, b = months.partition("..")
            months = f"{_fmt_month(a)} to {_fmt_month(b)}"
        kind = kind_names.get(str(i.get("kind")), str(i.get("kind")))
        L.append(f"  {kind:14} {i.get('file')}")
        if months:
            L.append(f"  {'':14} covers {months}")
    cov = plan.facts.get("coverage", {})

    def _cov(label, months):
        if not months:
            return f"  {label}: none"
        return f"  {label}: {months_human(months)}  ({len(months)} months)"
    L += ["",
          _cov("Months in the bank statement ", cov.get("statement_months")),
          _cov("Months in the cashbook       ", cov.get("cashbook_months")),
          _cov("Months with salary backup    ", cov.get("adhoc_months"))]

    L += ["", "WHAT THE CODE IS CERTAIN ABOUT", bar]
    if plan.deterministic_findings:
        for f in plan.deterministic_findings:
            L.append(f"  • [{f['kind']}] {f['text']}")
    else:
        L.append("  • nothing flagged")

    if plan.batch_evidence:
        L += ["", "SALARY DRY-RUN (each payroll file tried against the bank)", bar]
        for ev in plan.batch_evidence:
            L.append(f"  {_fmt_month(ev['period'])}:")
            for o in ev["options"]:
                bulk = o["bulk_payment_candidates"]
                near = (f"matches a bank transfer of {bulk[0]['amount']} "
                        f"(off by {bulk[0]['off_by']})"
                        if bulk else "no matching bank transfer found")
                L.append(f"      {o['source']:14} total {o['support_total']:>14}"
                         f"  ->  {near}")
            L.append(f"      ? {ev['question']}")

    L += ["", "WHAT THE AI NOTICED (every number re-checked by the code)"
             + ("" if plan.used_ai else "  [AI off]"), bar]
    if plan.ai_findings:
        for o in plan.ai_findings:
            sev = o.get("severity", "info").upper()
            L.append(f"  • [{sev}] {o.get('title')}: {o.get('detail')}")
    else:
        L.append("  • nothing beyond the code-certain findings above")
    if plan.unverified_flags:
        L += ["", "AI SUSPICIONS THE CODE COULD NOT VERIFY (caution — not proven)", bar]
        for u in plan.unverified_flags:
            o = u["observation"]
            L.append(f"  • {o.get('title')}: {o.get('detail')}")
            L.append("    (figures it could not verify: "
                     f"{', '.join(map(str, u['ungrounded']))})")

    L += ["", "QUESTIONS FOR YOU (answer or reply before approving)", bar]
    for q in plan.questions:
        if isinstance(q, dict):
            L.append(f"  ? {q.get('question')}")
            if q.get("why"):
                L.append(f"      ({q['why']})")
        else:
            L.append(f"  ? {q}")
    L += ["", "=" * 70]
    return "\n".join(L)

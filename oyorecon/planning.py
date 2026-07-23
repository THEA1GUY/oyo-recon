"""Reconciliation PLAN generator — AI as a business analyst.

The AI planner works like this:
  1. It receives raw file samples and computed stats from ALL uploaded files.
  2. It figures out what business this is and what each file represents.
  3. It presents its understanding back to the user for confirmation/correction.
  4. The user approves, corrects, or provides feedback.
  5. Once approved, reconciliation proceeds.

No templates. No hardcoded sections. The AI writes naturally based on what
it actually sees in the data.
"""
from __future__ import annotations

from . import policy

import json
import os
from dataclasses import asdict, dataclass, field
from typing import Optional

from .config import settings
from .facts import Facts, build_facts


@dataclass
class DraftPlan:
    facts: dict = field(default_factory=dict)
    text: str = ""
    used_ai: bool = False
    human_feedback: str = ""
    # The running discussion with the AI (excludes the system prompt): the
    # opening facts message, then alternating assistant drafts / human replies.
    # Carried between rebuilds so each reply builds on the last instead of
    # starting from a blank slate.
    messages: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _fmt_month(ym: str) -> str:
    try:
        y, m = ym.split("-")
        return f"{_MONTHS[int(m) - 1]} {y}"
    except (ValueError, IndexError):
        return ym


def months_human(months) -> str:
    keys = sorted(set(months or []))
    if not keys:
        return "none"
    nums = []
    for k in keys:
        try:
            y, m = k.split("-")
            nums.append(int(y) * 12 + int(m) - 1)
        except ValueError:
            return ", ".join(keys)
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


_PLAN_SYSTEM = """You are a financial analyst reviewing documents that a user uploaded for bank reconciliation. You have NEVER seen this business before. Your job is to study all the files, understand the business, and present your understanding back to the user for review — like an auditor's first-look briefing.

Write a plan that covers:

1. **Business Understanding**: What business is this? What do they do? (Infer from the files — company name, industry, account types, transaction patterns.)

2. **Files Review**: For EACH file uploaded, explain:
   - What you think this file is
   - What period it covers
   - Key stats (transaction count, totals)
   - Anything unusual or noteworthy about the data

3. **Reconciliation Scope**: Based on the files:
   - Which months can be reconciled (where both bank and books overlap)
   - What the opening position is
   - Are there supporting documents that can help explain variances?

4. **Initial Observations**: What stands out from a quick look at the data?
   - Are the opening balances consistent across files?
   - Any months with large discrepancies between bank and books?
   - Any files that seem incomplete or problematic?

5. **Questions**: What do you need clarified before proceeding?
   - Are the file role assignments correct?
   - Is there anything missing?

RULES:
- Write naturally, like an analyst presenting to a manager. No rigid templates.
- Only cite numbers that appear in the data. Never invent figures.
- Be concise but thorough. Under 500 words.
- If the user gave feedback on a previous plan, address it directly.
- End with a clear call-to-action: what should the user confirm or correct before you proceed."""


# The planner only needs to RECOGNISE each file, not read it. Raw `samples` is
# ~99.7% of the facts payload (3.2 MB / ~800k tokens on the real folder — far
# past any model's per-request limit). A handful of trimmed rows conveys the
# same thing. Everything else in facts (figures, monthly_totals, coverage, the
# summaries) is under 7 KB combined and is passed through untouched.
_MAX_FACTS_CHARS = 60_000     # ~15k tokens: leaves room for the growing thread
_MAX_SHEETS = 1
_MAX_SAMPLE_ROWS = 6
_MAX_SAMPLE_COLS = 12
_MAX_CELL_CHARS = 40


def _trim_cell(c) -> str:
    s = "" if c is None else str(c)
    return s[:_MAX_CELL_CHARS]


def _compact_facts(facts: dict) -> dict:
    """Shrink the facts payload to something a model can actually accept.

    Drops the bulk of the spreadsheet cell dump while keeping enough shape
    (headers + a few rows of the first sheet) for the AI to tell a payroll sheet
    from a cashbook. Degrades further if it's still too big, and never lets the
    result exceed `_MAX_FACTS_CHARS`.
    """
    out = {k: v for k, v in facts.items() if k != "files"}
    files = []
    for f in facts.get("files", []):
        slim = {k: f.get(k) for k in ("filename", "role", "extension") if k in f}
        samples = []
        for s in (f.get("samples") or [])[:_MAX_SHEETS]:
            if "error" in s:
                samples.append(s)
                continue
            samples.append({
                "sheet_name": s.get("sheet_name"),
                "total_rows": s.get("total_rows"),
                "total_columns": s.get("total_columns"),
                "metadata": [str(m)[:120] for m in (s.get("metadata") or [])[:3]],
                "column_headers": [_trim_cell(c) for c in
                                   (s.get("column_headers") or [])[:_MAX_SAMPLE_COLS]],
                "sample_data": [[_trim_cell(c) for c in row[:_MAX_SAMPLE_COLS]]
                                for row in (s.get("sample_data") or [])[:_MAX_SAMPLE_ROWS]],
            })
        slim["samples"] = samples
        files.append(slim)
    out["files"] = files

    blob = json.dumps(out, default=str)
    if len(blob) <= _MAX_FACTS_CHARS:
        return out

    # Still too big (very many files): drop the rows, keep the headers.
    for f in out["files"]:
        for s in f.get("samples", []):
            s.pop("sample_data", None)
    blob = json.dumps(out, default=str)
    if len(blob) <= _MAX_FACTS_CHARS:
        return out

    # Last resort: names and roles only. The AI can still ask about a file.
    out["files"] = [{k: f.get(k) for k in ("filename", "role", "extension")}
                    for f in out["files"]]
    out["_note"] = "file samples omitted: payload too large"
    return out


def _facts_user_msg(facts_dict: dict) -> str:
    # Compact (no indent): the model reads JSON fine unindented, and pretty-
    # printing this roughly doubles the token count for zero benefit.
    return ("Here is everything I can see about the uploaded files:\n\n"
            + json.dumps(_compact_facts(facts_dict), default=str))


def _feedback_user_msg(feedback: str) -> str:
    return (f'--- MY REPLY TO THE PLAN ABOVE ---\n"{feedback}"\n'
            "Please address this while keeping everything we already agreed on "
            "earlier in this conversation, then give me the updated plan.")


def _ai_plan(facts_dict: dict, feedback: Optional[str] = None,
             history: Optional[list] = None) -> tuple[str, list]:
    """Generate (or continue) the plan narrative as a real conversation.

    `history` is the running thread from prior rebuilds (no system prompt):
    the opening facts message, then alternating assistant drafts and human
    replies. We append this round's reply, ask the AI, then append its new
    draft — so the thread accumulates and each reply builds on the last.
    Returns the new draft text plus the updated thread to persist.
    """
    api_key = os.getenv(settings.ai.api_key_env)
    if not api_key:
        return "", []

    from openai import OpenAI
    client = OpenAI(api_key=api_key)
    model = os.getenv("OPENAI_MODEL", settings.ai.fast_model)

    if history:
        messages = list(history)
    else:                                    # fresh discussion: open with facts
        messages = [{"role": "user", "content": _facts_user_msg(facts_dict)}]
    if feedback:
        messages.append({"role": "user", "content": _feedback_user_msg(feedback)})

    from .ai import sampling_kwargs
    resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "system",
                   "content": policy.preamble(policy.PLAN) + _PLAN_SYSTEM},
                  *messages],
        **sampling_kwargs(model, 0.3),
    )
    text = resp.choices[0].message.content.strip()
    messages.append({"role": "assistant", "content": text})
    return text, messages


def _fallback_plan(facts: Facts, feedback: Optional[str] = None) -> str:
    """Simple deterministic plan when AI is unavailable.

    A human's reply is echoed back at the top: if someone takes the trouble to
    say "focus on March", the draft must visibly acknowledge it, even when the
    AI is off and cannot act on it. Silently swallowing the reply reads as the
    system ignoring them.
    """
    lines = [
        "═" * 60,
        "  RECONCILIATION PLAN",
        "═" * 60,
        "",
    ]
    if feedback:
        lines += ["YOUR REPLY (noted — the AI is off, so it is recorded but not",
                  "acted on automatically):", f"  “{feedback}”", ""]
    lines += ["FILES UPLOADED:"]
    for f in facts.files:
        role = f.get("role", "unknown")
        lines.append(f"  • {f['filename']} — detected as: {role}")
        for s in f.get("samples", []):
            if "metadata" in s:
                for m in s["metadata"]:
                    lines.append(f"    {m}")
            if "total_rows" in s:
                lines.append(f"    Sheet '{s['sheet_name']}': {s['total_rows']} rows")

    if facts.statement_summary:
        ss = facts.statement_summary
        lines += [
            "",
            "BANK STATEMENT:",
            f"  File: {ss.get('file')}",
            f"  Transactions: {ss.get('transaction_count')}",
            f"  Period: {ss.get('period')}",
            f"  Opening: {ss.get('opening_balance')}",
            f"  Closing: {ss.get('closing_balance')}",
        ]

    if facts.cashbook_summary:
        cs = facts.cashbook_summary
        lines += [
            "",
            "CASHBOOK:",
            f"  File: {cs.get('file')}",
            f"  Entries: {cs.get('entry_count')}",
            f"  Period: {cs.get('period')}",
            f"  Opening: {cs.get('opening_balance')}",
        ]

    cov = facts.coverage
    lines += [
        "",
        "COVERAGE:",
        f"  Statement months: {months_human(cov.get('statement_months'))}",
        f"  Cashbook months:  {months_human(cov.get('cashbook_months'))}",
        f"  Overlap:          {months_human(cov.get('overlap_months'))}",
    ]

    if cov.get("bank_only_months"):
        lines.append(f"  ⚠ Bank only (no cashbook): {months_human(cov['bank_only_months'])}")
    if cov.get("cashbook_only_months"):
        lines.append(f"  ⚠ Cashbook only (no bank): {months_human(cov['cashbook_only_months'])}")

    lines += [
        "",
        "NEXT STEPS:",
        "  1. Confirm the file roles above are correct.",
        "  2. Approve to start month-by-month reconciliation.",
        "",
        "═" * 60,
    ]
    return "\n".join(lines)


def build_plan(bundle, with_ai: bool = True,
               feedback: str | None = None,
               history: list | None = None) -> DraftPlan:
    facts = build_facts(bundle)
    plan = DraftPlan(facts=facts.to_dict(), human_feedback=feedback or "")

    if with_ai and os.getenv(settings.ai.api_key_env):
        try:
            plan.text, plan.messages = _ai_plan(facts.to_dict(), feedback, history)
            plan.used_ai = True
        except Exception as e:
            plan.text = _fallback_plan(facts, feedback)
            plan.text += f"\n\n[AI unavailable: {type(e).__name__}: {e}]"
            # keep the prior thread so a transient error doesn't wipe the discussion
            plan.messages = list(history or [])
    else:
        plan.text = _fallback_plan(facts, feedback)

    return plan


def render_plan_text(plan: DraftPlan) -> str:
    return plan.text

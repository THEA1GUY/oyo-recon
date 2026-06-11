"""The AI ACCOUNTANT — the model is the accountant; this codebase is its office.

An agentic tool-calling loop: the AI plans the engagement, investigates, and
explains like a forensic accountant, but it CANNOT calculate. Every tool wraps
the deterministic exact-Decimal code (parsers, proofs, matching, tie-out), and
every number the AI reports is checked against the figures the tools actually
emitted this session — a finding citing a number no tool produced is stamped
UNVERIFIED, never trusted.

The full tool log is kept as the audit trail: an auditor can replay exactly
what the accountant looked at and what the code answered.

Safe-by-default: injectable chat_fn for tests; no key -> clean error, the
deterministic pipeline (cli reconcile) is unaffected.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Callable, Optional

from .config import settings

MAX_TURNS = 40
_TOOL_OUTPUT_CAP = 6000          # chars per tool result fed back to the model

_SYSTEM = """You are a SENIOR FORENSIC ACCOUNTANT engaged to perform a bank \
reconciliation for a Nigerian state revenue service. The records: a bank \
statement (PDF), the office cashbook (an Excel category matrix), and payroll \
support files (Excel). Sheets are messy and layouts change — judge by evidence, \
not by assumption.

Work exactly like a careful accountant:
1. Survey the records (list_files, ingest_summary). Note corrupt/unreadable files.
2. Propose your engagement plan (propose_plan) and take the human's response \
on board BEFORE deep investigation — if they redirect you, follow them.
3. PROVE the readings before trusting them (verify_parsing). A reading whose \
proof fails is unproven — say so; never build conclusions on it silently.
4. Build the reconciliation statement (reconciliation_statement). Examine the \
opening gap, each month's movement gap, and the closing gap.
5. Tie out the payrolls (salary_tieout). For any payroll NOT FOUND in the bank, \
investigate (search_bank) before concluding.
6. Review anomalies (anomalies). Investigate material items with search_bank / \
search_cashbook / preview_sheet.
7. When the records cannot answer something material — what a book's scope is, \
where a missing payroll was paid from — ask_human BEFORE settling on a \
verdict. Exhaust your tools and the human before giving up. If no answer \
comes, record the open question as a finding; never drop it silently.
8. Record every material conclusion with record_finding BEFORE finishing — \
cite each money figure exactly as a tool returned it.
9. End with finish(verdict, summary). verdict is about the RECORDS, one of: \
RELIABLE | RELIABLE WITH CAVEATS | NOT RELIABLE | INCOMPLETE.

IRON RULES:
- You cannot calculate. Every number you state must appear in a tool result \
from this session, copied exactly. Findings citing numbers no tool produced \
are stamped UNVERIFIED.
- A human's answer is TESTIMONY, not proof. Verify any figure a human gives \
you against the records (search_bank / search_cashbook) before citing it, or \
name the human as the source and treat it as unverified.
- Never soften a failed proof or an unexplained gap; never claim agreement you \
have not proven.
- Plain language — the reader is not an accountant. Naira amounts, full dates.
- Be economical: you have a limited number of turns; do not re-call a tool \
whose answer you already have."""

_TOOLS = [
    {"type": "function", "function": {
        "name": "list_files",
        "description": "List every file in the data folder with its size; "
                       "zero-byte files are corrupt and unreadable.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "ingest_summary",
        "description": "Parse all records with the deterministic readers and "
                       "summarize: statement lines + stated balances, cashbook "
                       "entries/opening, every payroll table found "
                       "(file, sheet, shape, staff count, exact total), and "
                       "any files that could not be read.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "verify_parsing",
        "description": "Run the hard proofs on the parsed records: (a) bank "
                       "statement — opening + every line must reproduce the "
                       "bank's own running balance and closing; (b) cashbook — "
                       "reconstructed balance vs its own checkpoint rows; "
                       "(c) payrolls — GROSS - PAYE = NET integrity.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "preview_sheet",
        "description": "See the raw first rows of one Excel sheet (layout "
                       "inspection). Statement PDF is not previewable here.",
        "parameters": {"type": "object", "properties": {
            "file": {"type": "string", "description": "file name or path"},
            "sheet": {"type": "string", "description": "sheet name (optional)"},
            "rows": {"type": "integer", "description": "rows to show (default 10)"}},
            "required": ["file"]}}},
    {"type": "function", "function": {
        "name": "reconciliation_statement",
        "description": "The books-vs-bank tie-out: opening/closing balances and "
                       "gaps, month-by-month bank net vs books net vs gap with "
                       "status, the arithmetic-consistency proof, and any "
                       "disclosed date corrections.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "salary_tieout",
        "description": "Payroll vs bank for every support month: exact support "
                       "total, closest bulk transfer and how far off, % of "
                       "staff individually matched, and an honest verdict "
                       "(EXACT / NEAR / INDIVIDUAL / NOT_FOUND).",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "anomalies",
        "description": "Run the anomaly detectors (duplicates, reversals, "
                       "implausible dates, cashbook breaks, stale outstanding) "
                       "— highest risk first.",
        "parameters": {"type": "object", "properties": {
            "limit": {"type": "integer", "description": "max items (default 15)"}}}}},
    {"type": "function", "function": {
        "name": "search_bank",
        "description": "Search the bank statement lines. Returns matching lines "
                       "AND their exact total (code-computed).",
        "parameters": {"type": "object", "properties": {
            "narration_contains": {"type": "string"},
            "amount": {"type": "string", "description":
                       "exact amount; sign ignored (a payment of 100 matches "
                       "both 100 and -100)"},
            "min_abs_amount": {"type": "string", "description": "only lines at least this big"},
            "date_from": {"type": "string", "description": "YYYY-MM-DD"},
            "date_to": {"type": "string", "description": "YYYY-MM-DD"},
            "limit": {"type": "integer", "description": "default 15"}}}}},
    {"type": "function", "function": {
        "name": "search_cashbook",
        "description": "Search the cashbook entries. Returns matching entries "
                       "AND their exact total (code-computed).",
        "parameters": {"type": "object", "properties": {
            "description_contains": {"type": "string"},
            "amount": {"type": "string",
                       "description": "exact amount; sign ignored"},
            "period": {"type": "string", "description": "YYYY-MM"},
            "limit": {"type": "integer", "description": "default 15"}}}}},
    {"type": "function", "function": {
        "name": "propose_plan",
        "description": "Propose your engagement plan (ordered steps) to the "
                       "human BEFORE deep investigation. Returns the human's "
                       "response — adjust your plan if they redirect you.",
        "parameters": {"type": "object", "properties": {
            "steps": {"type": "array", "items": {"type": "string"},
                      "description": "the investigation steps, in order"},
            "note": {"type": "string", "description":
                     "anything the human should know before you start"}},
            "required": ["steps"]}}},
    {"type": "function", "function": {
        "name": "ask_human",
        "description": "Ask the human ONE clear question when the records "
                       "cannot answer something material (a book's scope, "
                       "missing context, where to look next). Their answer is "
                       "testimony, not proof — verify any figure in it before "
                       "citing it.",
        "parameters": {"type": "object", "properties": {
            "question": {"type": "string"}},
            "required": ["question"]}}},
    {"type": "function", "function": {
        "name": "record_finding",
        "description": "Record one material conclusion of the engagement. Cite "
                       "every money figure exactly as a tool returned it; "
                       "uncited or invented figures mark the finding UNVERIFIED.",
        "parameters": {"type": "object", "properties": {
            "severity": {"type": "string", "enum": ["info", "warn", "high"]},
            "title": {"type": "string"},
            "detail": {"type": "string"},
            "figures": {"type": "array", "items": {"type": "string"},
                        "description": "each money figure cited in detail"}},
            "required": ["severity", "title", "detail", "figures"]}}},
    {"type": "function", "function": {
        "name": "finish",
        "description": "End the engagement with the overall verdict and a "
                       "plain-language summary for a non-accountant.",
        "parameters": {"type": "object", "properties": {
            "verdict": {"type": "string", "enum": [
                "RELIABLE", "RELIABLE WITH CAVEATS", "NOT RELIABLE",
                "INCOMPLETE", "ANSWERED"]},
            "summary": {"type": "string"}},
            "required": ["verdict", "summary"]}}},
]


@dataclass
class Finding:
    severity: str
    title: str
    detail: str
    figures: list
    grounded: bool                  # every cited figure came from a tool result


@dataclass
class AccountantReport:
    verdict: str = ""
    summary: str = ""
    findings: list = field(default_factory=list)
    tool_log: list = field(default_factory=list)    # [{"tool", "args"}] audit trail
    turns: int = 0
    finished: bool = False
    error: Optional[str] = None
    plan: list = field(default_factory=list)        # engagement plan as proposed
    plan_response: str = ""                         # what the human said to it
    questions: list = field(default_factory=list)   # [{"question", "answer"}]
    unverified_summary_figures: list = field(default_factory=list)


_NUM_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


def _norm_fig(s: str) -> str:
    """'₦16,494,677.10' -> '16494677.10' so citation checks ignore dressing."""
    m = _NUM_RE.search(str(s))
    return m.group(0).replace(",", "") if m else str(s).strip()


def _material_figs(text: str) -> list[str]:
    """Money-like numbers in prose: has decimals or 4+ digits. Small counts
    ('19 of 28 files') are not money and don't need grounding."""
    out = []
    for raw in _NUM_RE.findall(str(text)):
        n = raw.replace(",", "").rstrip(".")
        if "." in n or len(n.lstrip("-")) >= 4:
            out.append(n)
    return out


class _Office:
    """The accountant's office: every tool, all deterministic, heavy artifacts
    cached across calls. Every figure a tool emits is registered so findings
    can be ground-checked against what the code actually said."""

    def __init__(self, ask_fn: Optional[Callable[[str], str]] = None):
        self._bundle = None
        self._rows = None
        self._emitted: set[str] = set()
        self.findings: list[Finding] = []
        self.ask_fn = ask_fn               # how to reach the human; None = absent
        self.plan: list[str] = []
        self.plan_response: str = ""
        self.questions: list[dict] = []

    # ---- plumbing ----------------------------------------------------------
    def _j(self, obj) -> str:
        """Serialize a tool result, registering every number it contains."""
        s = json.dumps(obj, default=str)
        for num in _NUM_RE.findall(s):
            self._emitted.add(num.replace(",", ""))
        return s[:_TOOL_OUTPUT_CAP]

    def _get_bundle(self):
        if self._bundle is None:
            from .pipeline import ingest
            self._bundle = ingest(settings.data_dir)
        return self._bundle

    def _get_rows(self):
        if self._rows is None:
            from .matching import cashbook_rows
            b = self._get_bundle()
            self._rows = cashbook_rows(b.cashbook.entries) if b.cashbook else []
        return self._rows

    def dispatch(self, name: str, args: dict) -> str:
        fn = getattr(self, f"t_{name}", None)
        if fn is None:
            return self._j({"error": f"unknown tool '{name}'"})
        try:
            out = fn(**args)
        except TypeError as e:
            return self._j({"error": f"bad arguments for {name}: {e}"})
        except Exception as e:  # noqa: BLE001 — a tool error must not kill the session
            return self._j({"error": f"{type(e).__name__}: {e}"})
        if name in ("ask_human", "propose_plan"):
            # a human's words are testimony, not computation — numbers in them
            # must NOT become "grounded" figures
            return json.dumps(out, default=str)[:_TOOL_OUTPUT_CAP]
        return self._j(out)

    # ---- tools -------------------------------------------------------------
    def t_list_files(self):
        out = []
        for p in sorted(settings.data_dir.glob("*")):
            if p.is_file():
                size = p.stat().st_size
                out.append({"file": p.name, "bytes": size,
                            "note": "ZERO BYTES — corrupt, unreadable" if size == 0 else ""})
        return {"data_dir": str(settings.data_dir), "files": out}

    def t_ingest_summary(self):
        b = self._get_bundle()
        cb = b.cashbook
        return {
            "statement": {
                "file": b.statement_file, "lines": len(b.statement_lines),
                "stated_opening": b.statement_header.get("opening"),
                "stated_closing": b.statement_header.get("closing"),
            },
            "cashbook": None if cb is None else {
                "file": b.cashbook_file, "entries": len(cb.entries),
                "opening": cb.opening, "categories": cb.categories,
                "balance_checkpoint_rows": cb.balance_rows,
                "subtotal_rows_skipped": cb.subtotal_rows,
            },
            "payroll_tables": [
                {"file": t.file, "sheet": t.sheet, "shape": t.shape,
                 "staff": len(t.entries), "exact_total": t.total,
                 "gross_minus_paye_equals_net": t.integrity_ok, "notes": t.notes}
                for t in b.adhoc_tables],
            "unreadable_files": b.unknown_files,
            "read_errors": b.read_errors,
        }

    def t_verify_parsing(self):
        from .parsers.statement import verify_running_balance as bank_proof
        from .parsers.cashbook import verify_running_balance as cash_proof
        b = self._get_bundle()
        opening = b.statement_header.get("opening")
        bank = bank_proof(b.statement_lines, opening) if opening is not None else None
        out = {"bank_statement": None if bank is None else {
            "proof": "opening + every line must reproduce the bank's own running balance",
            "lines_checked": bank.checked, "mismatches": len(bank.mismatches),
            "computed_closing": bank.computed_close,
            "stated_closing": b.statement_header.get("closing"),
            "passed": bank.ok and bank.computed_close == b.statement_header.get("closing"),
        }}
        if b.cashbook:
            tie = cash_proof(b.cashbook)
            out["cashbook"] = {
                "proof": "reconstructed running balance vs the book's own checkpoint rows",
                "checkpoints": tie.checked, "mismatches": tie.mismatches,
                "computed_closing": tie.computed_close,
                "note": ("any constant drift across consecutive checkpoints is a "
                         "break in the book itself, not in the reading"),
            }
        out["payrolls"] = [
            {"file": t.file, "sheet": t.sheet, "shape": t.shape,
             "gross_minus_paye_equals_net": t.integrity_ok}
            for t in self._get_bundle().adhoc_tables if t.shape == "WAGES"]
        return out

    def t_preview_sheet(self, file: str, sheet: Optional[str] = None,
                        rows: int = 10):
        import openpyxl
        path = settings.data_dir / file if not file.startswith(str(settings.base_dir)) \
            else file
        wb = openpyxl.load_workbook(str(path), data_only=True, read_only=True)
        name = sheet or wb.sheetnames[0]
        grid = []
        for i, r in enumerate(wb[name].iter_rows(values_only=True)):
            if i >= max(1, min(rows, 25)):
                break
            grid.append([str(c)[:28] if c is not None else None for c in r])
        return {"file": str(path), "sheets": wb.sheetnames, "sheet": name,
                "first_rows": grid}

    def t_reconciliation_statement(self):
        from .tieout import build_tieout
        rep = build_tieout(self._get_bundle())
        return {
            "opening": {"bank": rep.bank_opening, "books": rep.cashbook_opening,
                        "gap": rep.opening_difference},
            "closing": {"bank": rep.bank_closing, "books": rep.cashbook_closing,
                        "gap": rep.closing_difference},
            "months": [{"period": m.period, "bank_net": m.bank_net,
                        "books_net": m.cashbook_net, "gap": m.difference,
                        "running_gap": m.cumulative_difference, "status": m.status}
                       for m in rep.months],
            "proof_opening_gap_plus_movements_equals_closing_gap": rep.consistent,
            "months_needing_review": rep.months_to_review,
            "date_corrections_disclosed": rep.redated,
        }

    def t_salary_tieout(self):
        from .batch import salary_section
        out = []
        for sec in salary_section(self._get_bundle()):
            for o in sec["options"]:
                out.append({"period": sec["period"], "source": o["source"],
                            "support_total": o["support_total"],
                            "closest_bulk_transfer": o["bulk_amount"],
                            "off_by": o["bulk_off_by"],
                            "staff": o["staff_total"], "matched": o["matched_n"],
                            "pct_matched": o["pct_matched"],
                            "verdict": o["verdict_code"],
                            "verdict_text": o["verdict"]})
        return {"payroll_vs_bank": out}

    def t_anomalies(self, limit: int = 15):
        from datetime import date as _date
        from .anomaly import run_all
        from .matching import reconcile
        b = self._get_bundle()
        rows = self._get_rows()
        result = reconcile(b.statement_lines, rows)
        as_of = max((l.date for l in b.statement_lines), default=_date.today())
        ex = run_all(b, result, rows, as_of=as_of)
        return {"total": len(ex), "top": [
            {"risk": e.risk_score, "kind": e.kind, "reason": e.reason_code,
             "detail": e.detail, "blame": e.attribution, "period": e.period}
            for e in ex[:max(1, min(limit, 40))]]}

    def t_search_bank(self, narration_contains: Optional[str] = None,
                      amount: Optional[str] = None,
                      min_abs_amount: Optional[str] = None,
                      date_from: Optional[str] = None,
                      date_to: Optional[str] = None, limit: int = 15):
        from decimal import Decimal as D
        from .money import quantize
        from .dates import parse_date
        lines = self._get_bundle().statement_lines
        amt = D(amount) if amount else None
        floor = abs(D(min_abs_amount)) if min_abs_amount else None
        d0, d1 = parse_date(date_from), parse_date(date_to)
        hits = [ln for ln in lines
                if (narration_contains is None
                    or narration_contains.upper() in ln.narration.upper())
                and (amt is None or abs(ln.amount) == abs(amt))
                and (floor is None or abs(ln.amount) >= floor)
                and (d0 is None or (ln.date and ln.date >= d0))
                and (d1 is None or (ln.date and ln.date <= d1))]
        total = quantize(sum((ln.amount for ln in hits), D("0")))
        return {"matches": len(hits), "exact_total_of_all_matches": total,
                "lines": [{"date": ln.date, "amount": ln.amount,
                           "narration": ln.narration[:60],
                           "is_fee": ln.is_fee, "is_reversal": ln.is_reversal}
                          for ln in hits[:max(1, min(limit, 40))]]}

    def t_search_cashbook(self, description_contains: Optional[str] = None,
                          amount: Optional[str] = None,
                          period: Optional[str] = None, limit: int = 15):
        from decimal import Decimal as D
        from .money import quantize
        from .dates import period_key
        b = self._get_bundle()
        entries = b.cashbook.entries if b.cashbook else []
        amt = D(amount) if amount else None
        hits = [e for e in entries
                if (description_contains is None
                    or description_contains.upper() in e.description.upper())
                and (amt is None or abs(e.amount) == abs(amt))
                and (period is None
                     or (e.date and period_key(e.date) == period))]
        total = quantize(sum((e.amount for e in hits), D("0")))
        return {"matches": len(hits), "exact_total_of_all_matches": total,
                "entries": [{"date": e.date, "amount": e.amount,
                             "description": e.description[:60],
                             "category": e.category}
                            for e in hits[:max(1, min(limit, 40))]]}

    def t_propose_plan(self, steps: list, note: str = ""):
        self.plan = [str(s) for s in steps]
        if self.ask_fn is None:
            self.plan_response = ("(no human is present in this run — plan "
                                  "noted; proceed with it)")
        else:
            text = "I propose this engagement plan:\n" + "\n".join(
                f"  {i}. {s}" for i, s in enumerate(self.plan, 1))
            if note:
                text += f"\nNote: {note}"
            text += "\nApprove, or tell me what to change:"
            self.plan_response = str(self.ask_fn(text))
        return {"human_response": self.plan_response}

    def t_ask_human(self, question: str):
        if self.ask_fn is None:
            answer = ("no human is available in this run — treat this as an "
                      "OPEN QUESTION: record it with record_finding and "
                      "continue with what the records alone can prove")
        else:
            answer = str(self.ask_fn(question))
        self.questions.append({"question": question, "answer": answer})
        return {"human_answer": answer,
                "reminder": "testimony, not proof — verify any figure in it "
                            "before citing it as fact"}

    def t_record_finding(self, severity: str, title: str, detail: str,
                         figures: list):
        # every money figure must be grounded — both the ones the model LISTS
        # and the ones it merely WRITES into the finding's text
        cited = [_norm_fig(f) for f in figures]
        in_text = _material_figs(f"{title} {detail}")
        ungrounded = sorted({n for n in (*cited, *in_text)
                             if n not in self._emitted})
        f = Finding(severity=severity, title=title, detail=detail,
                    figures=figures, grounded=not ungrounded)
        for i, old in enumerate(self.findings):
            if old.title.strip().lower() == title.strip().lower():
                self.findings[i] = f       # re-record replaces, never duplicates
                break
        else:
            self.findings.append(f)
        if ungrounded:
            return {"recorded": True, "grounded": False,
                    "warning": ("these figures appear in the finding but were "
                                "NOT produced by any tool this session: "
                                f"{ungrounded} — the finding is stamped "
                                "UNVERIFIED. Re-check with a tool, then record "
                                "again under the SAME title to replace it, or "
                                "drop the figure.")}
        return {"recorded": True, "grounded": True}

    def t_finish(self, verdict: str, summary: str):
        return {"finished": True, "verdict": verdict}


def _real_chat(messages: list, tools: list) -> dict:
    import time
    from .ai import _client
    from openai import APIConnectionError, APITimeoutError, RateLimitError
    model = os.getenv("OPENAI_ACCOUNTANT_MODEL", settings.ai.accountant_model)
    last_err: Exception = RuntimeError("unreachable")
    # a long engagement must survive a transient network blip mid-session
    for attempt in range(3):
        try:
            resp = _client().chat.completions.create(
                model=model, temperature=0, messages=messages, tools=tools)
            break
        except (APIConnectionError, APITimeoutError, RateLimitError) as e:
            last_err = e
            time.sleep(2 * (attempt + 1))
    else:
        raise last_err
    m = resp.choices[0].message
    return {"content": m.content or "",
            "tool_calls": [{"id": tc.id, "name": tc.function.name,
                            "arguments": tc.function.arguments}
                           for tc in (m.tool_calls or [])]}


def run_accountant(chat_fn: Optional[Callable] = None,
                   max_turns: int = MAX_TURNS,
                   ask_fn: Optional[Callable[[str], str]] = None,
                   question: Optional[str] = None) -> AccountantReport:
    """Run one full engagement, or answer one `question` about the records.
    `chat_fn(messages, tools) -> {"content", "tool_calls"}` is injectable for
    tests; defaults to OpenAI. `ask_fn(question) -> answer` is how the AI
    reaches the human mid-work (None = no human present)."""
    from .ai import ai_available
    report = AccountantReport()
    if chat_fn is None and not ai_available():
        report.error = "no OPENAI_API_KEY — the AI accountant needs a key " \
                       "(the deterministic `reconcile` works without one)"
        return report
    chat = chat_fn or _real_chat
    office = _Office(ask_fn=ask_fn)
    if question:
        task = (f"The human asks: {question.strip()}\n"
                "Investigate with your tools until you can answer with proven "
                "figures — do not guess, and do not give up while a tool or "
                "ask_human could still tell you more. No propose_plan needed "
                "for a question. Then call finish(verdict='ANSWERED', "
                "summary=<the answer, in plain language>).")
    else:
        task = ("Carry out the reconciliation engagement on the records in "
                "the data folder now. Propose your plan first; investigate "
                "before concluding; record findings; then finish.")
    messages = [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": task},
    ]
    nudged = False
    for turn in range(1, max_turns + 1):
        report.turns = turn
        try:
            msg = chat(messages, _TOOLS)
        except Exception as e:  # noqa: BLE001 — network/model failure ends honestly
            report.error = f"{type(e).__name__}: {e}"
            break
        calls = msg.get("tool_calls") or []
        assistant: dict = {"role": "assistant", "content": msg.get("content") or ""}
        if calls:
            assistant["tool_calls"] = [
                {"id": c["id"], "type": "function",
                 "function": {"name": c["name"], "arguments": c["arguments"]}}
                for c in calls]
        messages.append(assistant)

        if not calls:
            if nudged:                 # spoke twice with no finish -> accept as summary
                report.summary = msg.get("content") or ""
                break
            nudged = True
            messages.append({"role": "user", "content":
                             "Use record_finding for your conclusions and end "
                             "with the finish tool."})
            continue

        for c in calls:
            try:
                args = json.loads(c["arguments"]) if c["arguments"] else {}
            except json.JSONDecodeError as e:
                out = json.dumps({"error": f"unreadable arguments: {e}"})
            else:
                report.tool_log.append({"tool": c["name"], "args": args})
                out = office.dispatch(c["name"], args)
                if c["name"] == "finish":
                    report.finished = True
                    report.verdict = args.get("verdict", "")
                    report.summary = args.get("summary", "")
            messages.append({"role": "tool", "tool_call_id": c["id"],
                             "content": out})
        if report.finished:
            break

    report.findings = office.findings
    report.plan = office.plan
    report.plan_response = office.plan_response
    report.questions = office.questions
    # the final summary is held to the same standard as a finding
    report.unverified_summary_figures = sorted(
        {n for n in _material_figs(report.summary) if n not in office._emitted})
    if not report.finished and not report.error and not report.summary:
        report.error = f"turn budget ({max_turns}) exhausted before finish"
    return report


def render_report_text(rep: AccountantReport) -> str:
    L = ["=" * 72, "AI ACCOUNTANT — ENGAGEMENT REPORT", "=" * 72]
    if rep.error:
        L.append(f"ERROR: {rep.error}")
    if rep.verdict:
        L.append(f"VERDICT: {rep.verdict}")
    if rep.summary:
        L += ["", rep.summary.strip()]
        if rep.unverified_summary_figures:
            L.append("  [CAUTION] figures in this summary NOT produced by any "
                     "tool: " + ", ".join(rep.unverified_summary_figures))
    if rep.plan:
        L += ["", "-" * 72, "ENGAGEMENT PLAN (as proposed to the human)"]
        L += [f"  {i}. {s}" for i, s in enumerate(rep.plan, 1)]
        if rep.plan_response:
            L.append(f"  human's response: {rep.plan_response}")
    if rep.questions:
        L += ["", "-" * 72, "QUESTIONS ASKED OF THE HUMAN"]
        for q in rep.questions:
            L.append(f"  Q: {q['question']}")
            L.append(f"  A: {q['answer']}")
    if rep.findings:
        L += ["", "-" * 72, "FINDINGS"]
        for f in rep.findings:
            stamp = "" if f.grounded else "  [UNVERIFIED — figure not produced by any tool]"
            L.append(f"  [{f.severity.upper():4}] {f.title}{stamp}")
            L.append(f"         {f.detail}")
    L += ["", "-" * 72,
          f"audit trail: {len(rep.tool_log)} tool calls over {rep.turns} turns"]
    for t in rep.tool_log:
        args = json.dumps(t["args"], default=str)
        L.append(f"  - {t['tool']}({args[:80]})")
    L.append("=" * 72)
    return "\n".join(L)

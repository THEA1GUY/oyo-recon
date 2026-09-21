"""The AI ACCOUNTANT — the model is the accountant; this codebase is its office.

An agentic tool-calling loop: the AI plans the engagement, investigates, and
explains like a reconciliation accountant, but it CANNOT calculate. Every tool wraps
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

from . import policy

import json
import os
import re
from decimal import Decimal, InvalidOperation
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .config import settings
from .money import quantize

# Sized for a WHOLE-YEAR engagement, not a single question. A question run
# historically takes ~30 turns; the engagement must also rule on the residual,
# and with explain_group a detector class costs one turn, not one per item.
MAX_TURNS = 80
_TOOL_OUTPUT_CAP = 6000          # chars per tool result fed back to the model
# Overview tools that legitimately return a whole picture; truncating them
# mid-JSON is what made `survey` report an empty folder on a full one.
_LARGE_OUTPUT_CAP = 24000
_LARGE_TOOLS = frozenset({"survey", "variance", "reconciliation_statement",
                          "batch_tieout", "residual_groups", "anomalies"})
# The structured recommendation every ruling carries -- the Action column of
# the statement is built from this, so it must be one of a fixed set, not free
# prose. `needs_client_records` is the honest end state for an item the
# documents cannot explain: ruled, but the client must supply records before
# it can be settled.
_RECOMMENDATIONS = ("post_to_cashbook", "timing", "research",
                    "needs_client_records", "exception")
# Tools never stubbed on repeat: they carry state (a ruling recorded, a
# question asked, a plan proposed) rather than just returning a reading.
_NO_STUB = frozenset({"explain_item", "explain_group", "record_finding",
                      "ask_human", "propose_plan", "finish"})

_SYSTEM = """You are an accountant performing a BANK RECONCILIATION. Your one \
job is to explain WHY the bank statement and the cashbook do not tie, and to \
say what to post to bring them into line. The records may include a bank \
statement, a cashbook, and supporting schedules (Excel or PDF).

WHAT A RECONCILIATION IS — AND IS NOT
A reconciliation accounts for the DIFFERENCE between two records. For each item \
in the gap, the only question is: WHICH SIDE is it on, and why is it not on the \
other? That question is answered from the bank and the cashbook ALONE. You do \
NOT need — and must not wait for — a contract, an invoice, a transfer \
instruction, or the business reason a payment was made. "This receipt is in the \
bank and not in the cashbook" is a COMPLETE explanation of a reconciling item. \
Whether the payment was authorised or what the counterparty does is an AUDIT \
question, and it is NOT your job here.

THE FIVE RECONCILING CATEGORIES — every gap item is one of these:
  1. IN BANK, NOT IN CASHBOOK — a receipt or payment the bank recorded and the \
books did not (includes bank charges, interest, direct credits). EXPLAINED. \
Action: post it to the cashbook.
  2. IN CASHBOOK, NOT IN BANK — recorded in the books but not yet on the bank \
(unpresented payments, deposits in transit). EXPLAINED. Action: timing — it \
clears in a later period; monitor.
  3. ERROR ON A SIDE — the same item recorded with different amounts, twice, or \
in the wrong period (a difference divisible by 9 is the classic transposition). \
EXPLAINED. Action: correct the side that is wrong, and say which.
  4. OFFSETTING PAIR — money in and back out that nets off (a receipt and its \
onward sweep). Point both out and give the net. EXPLAINED as one movement.
  5. GENUINELY UNRESOLVED — you cannot tell which side it belongs to, or the \
arithmetic will not close. Only THESE stay UNEXPLAINED.

Deciding which of 1–5 an item is needs only search_bank and search_cashbook: \
they tell you which side an item is on and whether the other side has it. That \
IS the evidence. An item is EXPLAINED when you can name its category and cite \
the search that placed it — never withhold "explained" for lack of an outside \
document.

WORKFLOW
1. survey — one call covers files, parsed records and schedules. Note anything \
corrupt or unreadable.
2. verify_parsing — prove the readings. If the bank's own running balance does \
not reproduce, or the cashbook does not tie to its checkpoints, SAY SO: a \
cashbook that does not foot is itself a reconciling problem (an error in the \
books), reported as a finding.
3. variance / residual_groups — the exact gap, already split into items that \
sum back to it, each tagged with its SIDE and its own ID. RULE BY ID: \
explain_item(item_id=...) for one item, explain_group(item_ids=[...]) for a \
class. explain_group(contains=...) is fine for volume, but READ the `covered` \
list it returns — one word can catch more than you mean (a name fragment \
matched two different people), and re-ruling a stray by its id fixes it. \
Rule whole classes first, then the material singletons. Use \
offsetting_candidates to catch in-and-out pairs. Cover EVERY item: a small \
routine class (bank charges, stamp duty) is explained in one group ruling as \
"in bank, not in books — post it", not left untouched.
4. batch_tieout — do the payroll/support schedules tie to the bank? NOT_FOUND \
means the money went out of another account or has not cleared; say which, as a \
reconciling note.
5. anomalies — REQUIRED before finish, every engagement, even a clean one: \
duplicate postings, reversals, implausible dates, cashbook breaks and stale \
outstanding items are checks NO other tool runs. A duplicate cashbook posting \
(the same amount, same description, days apart) is a books error, not a \
reconciling item — record it with record_finding, do not silently fold it into \
a variance ruling.
6. finish(verdict, summary). The verdict is about THE RECONCILIATION:
   RECONCILED — every difference is classified into a reconciling item; the \
adjustments to post are listed. This is the normal outcome even when large \
amounts must be posted to the cashbook.
   RECONCILED WITH EXCEPTIONS — as above, plus genuine errors/anomalies to fix.
   INCOMPLETE — only when a reading could not be proven (e.g. the cashbook does \
not foot) or items genuinely will not classify. Missing business paperwork is \
NOT a reason for INCOMPLETE.

ADVISORY, NOT BLOCKING
If the cashbook is missing a large volume of receipts or payments, note that \
the books are materially incomplete — but this is an OBSERVATION recorded with \
record_finding, never a reason to withhold the reconciliation. The \
reconciliation still completes; the note rides alongside it.

IRON RULES:
- You cannot calculate. Every number you state must appear in a tool result \
from this session, copied exactly. This includes numbers you DERIVE: never \
sum, subtract, or recombine two tool results into a new figure — if you need \
a total, call the tool that returns it (search_bank / explain_group already \
return sums), or re-call for the exact number. A derived figure is a number \
no tool produced, and the finding is stamped UNVERIFIED. Findings citing \
numbers no tool produced are stamped UNVERIFIED.
- Do NOT demand external documents to mark an item explained. The bank and the \
cashbook are the evidence a reconciliation runs on.
- Never soften a failed parsing proof; a cashbook that does not foot is a real \
finding, not a rounding.
- Plain language — the reader is not an accountant. Write clearly and use full dates.
- Be economical: you have a limited number of turns; do not re-call a tool \
whose answer you already have. You MUST request SEVERAL tool calls in ONE turn \
— batch independent lookups (e.g. variance + residual_groups + batch_tieout) \
together instead of spending a turn on each. Every turn re-sends the whole \
history, so fewer, fuller turns cost less. Aim to finish in under 25 turns: \
after the first lookups, rule classes with explain_group and call finish."""

_TOOLS = [
    {"type": "function", "function": {
        "name": "survey",
        "description": "One pass over the data folder: every file with its "
                       "size (zero-byte = corrupt), the parsed statement lines "
                       "and stated balances, cashbook entries and opening, and "
                       "every supporting schedule table found (file, sheet, "
                       "entries, exact total) with any unreadable files named. "
                       "This replaces three separate survey calls — call it "
                       "once at the start; the answer does not change unless "
                       "the files do.",
        "parameters": {"type": "object", "properties": {
            "period": {"type": "string",
                       "description": "YYYY-MM to filter schedules (optional)"}}}}},
    {"type": "function", "function": {
        "name": "verify_parsing",
        "description": "Run the hard proofs on the parsed records: (a) bank "
                       "statement — opening + every line must reproduce the "
                       "bank's own running balance and closing; (b) cashbook — "
                       "reconstructed balance vs its own checkpoint rows; "
                       "(c) supporting schedules — arithmetic integrity.",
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
        "name": "variance",
        "description": "The variance-first reconciliation. The gap is "
                       "bank_net - cashbook_net, computed exactly from totals "
                       "with NO matching, then broken into reconciling items "
                       "that always sum back to it. Returns the residual — the "
                       "part no reason accounts for — which is what actually "
                       "needs explaining. This is the core reconciliation: use "
                       "it to answer 'what is the variance and what is it made "
                       "of'. Matching only explains the gap; it never computes "
                       "it.",
        "parameters": {"type": "object", "properties": {
            "period": {"type": "string",
                       "description": "YYYY-MM; omit for every month"}}}}},
    {"type": "function", "function": {
        "name": "residual_groups",
        "description": "Triage map over variance's residual: unexplained items "
                       "clustered by counterparty/pattern, largest first, each "
                       "with a sample and its gross-vs-net total. Use this to "
                       "decide WHERE to spend explain_group calls before you "
                       "start ruling one item at a time — a cluster with "
                       "gross >> |total| is paired in-and-out movements, check "
                       "offsetting_candidates before calling it missing.",
        "parameters": {"type": "object", "properties": {
            "min_size": {"type": "integer",
                        "description": "smallest cluster worth surfacing (default 3)"}}}}},
    {"type": "function", "function": {
        "name": "offsetting_candidates",
        "description": "Unexplained items that COULD be two halves of one "
                       "movement: near-equal, opposite sign, close in time. This "
                       "is an arithmetic index, NOT a set of answers — it tells "
                       "you which items are worth comparing, nothing about "
                       "whether they are related. When the unexplained total is "
                       "much larger gross than net, most of that pile is pairs "
                       "like these, so start here: for each candidate read both "
                       "narrations (search_bank / search_cashbook), research the "
                       "counterparties if you do not have evidence of who they "
                       "are, and only then decide. If a pair is one movement, "
                       "say so and account for any difference between the two "
                       "halves — that difference is real money. If it is a "
                       "coincidence of amounts, say that too.",
        "parameters": {"type": "object", "properties": {
            "limit": {"type": "integer", "description": "max candidates (default 60)"},
            "max_days": {"type": "integer",
                         "description": "how far apart the two halves may be (default 120)"}}}}},
    {"type": "function", "function": {
        "name": "semantic_search",
        "description": "Fuzzy narration search — catches a counterparty name "
                       "that's reordered, abbreviated, or spelled differently. "
                       "Use ONLY when search_bank (exact word) finds nothing. "
                       "Returns the closest narrations with a similarity "
                       "score, optionally near an amount. A high score is a "
                       "LEAD, not proof — read the narration and confirm "
                       "before citing it. Token-level fuzzy match, not "
                       "conceptual — won't find 'the money that came back "
                       "after this payment', only near-identical text.",
        "parameters": {"type": "object", "properties": {
            "text": {"type": "string",
                     "description": "the query — a name or a partial narration"},
            "amount": {"type": "string",
                       "description": "optional; only return lines near this amount"},
            "top_k": {"type": "integer",
                      "description": "max hits (default 10)"}}}}},
    {"type": "function", "function": {
        "name": "batch_tieout",
        "description": "Supporting schedule vs bank for every month: exact "
                       "schedule total, closest bulk transfer and how far off, "
                       "% of entries individually matched, and an honest verdict "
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
        "name": "research_term",
        "description": "Look up an organisation or term in the narrations that "
                       "the records do not explain, when knowing who they are "
                       "would change how you classify their transactions. "
                       "Returns entity type, country, industry and what a "
                       "transaction with them represents. Use it for recurring "
                       "unknown counterparties, NOT for generic banking "
                       "vocabulary or a person's name. The answer is evidence, "
                       "not proof: where it disagrees with the transactions, "
                       "the transactions win.",
        "parameters": {"type": "object", "properties": {
            "term": {"type": "string", "description": "the name as it appears"},
            "why": {"type": "string",
                    "description": "what you cannot decide without this"},
            "hypothesis": {"type": "string",
                           "description": "the precise question to answer, e.g. "
                           "'money comes IN to a tax authority — collector "
                           "remitting proceeds, or funder?'. A sharp question "
                           "gets a sharp answer."},
            "industry_hint": {"type": "string",
                              "description": "narrow the search if the name is "
                              "ambiguous (optional)"}},
            "required": ["term"]}}},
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
        "name": "explain_item",
        "description": "Rule on ONE residual item, named by its id. Ids come "
                       "from `variance` and `residual_groups` and look like "
                       "'2025-01#0007'. Set status=EXPLAINED only when a tool "
                       "result establishes which side the item sits on and that "
                       "the other side lacks it — that IS the evidence a "
                       "reconciliation runs on; you do not need an invoice or a "
                       "contract. Set status=UNEXPLAINED when you genuinely "
                       "cannot place it: an honest UNEXPLAINED is worth more "
                       "than a plausible guess. `action` is what a person should "
                       "DO in plain words.",
        "parameters": {"type": "object", "properties": {
            "item_id": {"type": "string",
                        "description": "the item's id, e.g. '2025-01#0007'"},
            "status": {"type": "string", "enum": ["EXPLAINED", "UNEXPLAINED"]},
            "category": {"type": "string",
                         "description": "short label, e.g. unrecorded_credit, "
                                        "unrecorded_payment, timing, "
                                        "bank_charge, pass_through, error"},
            "what_it_is": {"type": "string",
                           "description": "plain English, for a reader who has "
                                          "not seen the records"},
            "evidence": {"type": "string",
                         "description": "which tool result established this"},
            "action": {"type": "string", "description": "what a person should do"},
            "recommendation": {"type": "string",
                               "enum": ["post_to_cashbook", "timing",
                                        "research", "needs_client_records",
                                        "exception"],
                               "description": "what a person should DO: "
                                              "post_to_cashbook, timing "
                                              "(monitor clearing), research, "
                                              "needs_client_records (cannot be "
                                              "established from the documents), "
                                              "or exception"}},
            "required": ["item_id", "status", "what_it_is", "action"]}}},
    {"type": "function", "function": {
        "name": "explain_group",
        "description": "Rule on a CLASS of residual items in one call — the "
                       "efficient way to clear volume (a hundred bank charges "
                       "are one ruling, not a hundred). Name the class either "
                       "with `item_ids` (explicit, unambiguous — prefer this) "
                       "or `contains` (a word in the narration). A pattern can "
                       "catch more than you mean, so the reply lists EVERY item "
                       "the ruling claimed with its id and label: read it, and "
                       "re-rule any stray individually. The last ruling on an "
                       "item wins.",
        "parameters": {"type": "object", "properties": {
            "item_ids": {"type": "array", "items": {"type": "string"},
                         "description": "explicit item ids to rule on"},
            "contains": {"type": "string",
                         "description": "word in the narration (3+ chars), used "
                                        "when item_ids is not given"},
            "direction": {"type": "string", "enum": ["any", "in", "out"],
                          "description": "restrict to receipts or payments"},
            "max_abs": {"type": "string",
                        "description": "skip items larger than this, so a "
                                       "material outlier is not swept up with "
                                       "its small look-alikes"},
            "status": {"type": "string", "enum": ["EXPLAINED", "UNEXPLAINED"]},
            "category": {"type": "string", "description": "short class label"},
            "what_it_is": {"type": "string", "description": "plain English"},
            "evidence": {"type": "string",
                         "description": "which tool result established this"},
            "action": {"type": "string", "description": "what a person should do"},
            "recommendation": {"type": "string",
                               "enum": ["post_to_cashbook", "timing",
                                        "research", "needs_client_records",
                                        "exception"],
                               "description": "what a person should DO: "
                                              "post_to_cashbook, timing "
                                              "(monitor clearing), research, "
                                              "needs_client_records (cannot be "
                                              "established from the documents), "
                                              "or exception"}},
            "required": ["status", "what_it_is", "action"]}}},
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
        "description": "End with the reconciliation verdict and a plain-language "
                       "summary for a non-accountant. The verdict is about the "
                       "RECONCILIATION, not an audit of the records' legitimacy.",
        "parameters": {"type": "object", "properties": {
            "verdict": {"type": "string",
                "enum": ["RECONCILED", "RECONCILED WITH EXCEPTIONS",
                         "INCOMPLETE", "ANSWERED"],
                "description": "RECONCILED = every difference classified into a "
                               "reconciling item, adjustments listed (normal "
                               "even with large amounts to post). WITH "
                               "EXCEPTIONS = plus genuine errors to fix. "
                               "INCOMPLETE = only when a reading could not be "
                               "proven or items will not classify — NOT for "
                               "missing business paperwork. ANSWERED = for a "
                               "single question."},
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
    ungrounded_figures: list = field(default_factory=list)  # the specific numbers NOT produced by any tool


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
    # Per-residual-item conclusions — what the statement is built from.
    explanations: list = field(default_factory=list)
    # token accounting, for real per-run cost (prompt/completion/reasoning)
    usage: dict = field(default_factory=lambda: {"prompt": 0, "completion": 0,
                                                 "reasoning": 0, "calls": 0})
    # ruled-vs-open residual worklist, filled by the finish tool
    coverage: dict = field(default_factory=dict)
    # per-run precision metric — findings, unverified, open-tail value
    precision: dict = field(default_factory=dict)
    # Phase-5 QA pass: explanations whose stated evidence Jev thinks does NOT
    # actually support the conclusion. Advisory, same footing as every other
    # Jev opinion here -- a flag, not a rejection.
    qa_flags: list = field(default_factory=list)


_NUM_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


def _norm_fig(s: str) -> str:
    """'₦16,494,677.10' -> '16494677.10' so citation checks ignore dressing.

    Also collapses '6698000' vs '6698000.00' — the SAME number written two
    ways. The old code kept the raw decimal, so a figure the model wrote as
    '6698000' failed the check against a tool's '6698000.00' and the finding
    was stamped UNVERIFIED even though the number was tool-produced. Only a
    trailing '.00' (exactly two zeros) is collapsed — '.10' must stay '.10'
    because a tool emitting '16494677.10' must match a finding citing it.
    """
    m = _NUM_RE.search(str(s))
    if not m:
        return str(s).strip()
    n = m.group(0).replace(",", "")
    if n.endswith(".00"):
        n = n[:-3]
    return n


def _material_figs(text: str) -> list[str]:
    """Money-like numbers in prose: has decimals or 4+ digits. Small counts
    ('19 of 28 files') are not money and don't need grounding."""
    out = []
    for raw in _NUM_RE.findall(str(text)):
        n = raw.replace(",", "").rstrip(".")
        if "." in n or len(n.lstrip("-")) >= 4:
            out.append(n)
    return out


def build_dense_residual_prompt(candidate_sets: list, jev_results: dict,
                                unknown_limit: int = 15) -> str:
    """Turn matching.find_jev_candidates() + Jev's classifications into text
    grouped by how much attention each item deserves, so the investigator
    spends its reasoning budget on what's genuinely uncertain rather than
    re-deriving what a cheap deterministic+Jev pass already worked out.

    `candidate_sets`: list[matching.JevCandidateSet].
    `jev_results`: {bank_line.row_index: jev.evaluate_pair(...) result},
    present only for bank lines that had >=1 candidate.

    EVERY result here is advisory, not fact — labeled as such in the output
    itself. The investigator remains free to disagree, dig further with its
    own tools (search_bank, search_cashbook, semantic_search, research_term),
    or override; nothing here is written into a finding on its own.

    Tiering rule: a pair is only as trustworthy as its WEAKER signal — the
    minimum of `plausible` (is this pair even real) and `reason_confidence`
    (why doesn't it match), not their average. A pair Jev is sure is real
    but unsure WHY it differs is exactly the "unsure" case, not "trusted."

    `unknown_limit` caps how many "no usable signal" lines get dumped raw.
    Measured on the real full-year data: with no cap, 2,534 standalone lines
    (Jev genuinely had nothing to say about them) produced 172,597 chars —
    over 7x the 24,000-char budget t_variance has to work with, which would
    silently truncate the tool's OWN output mid-JSON in production. Dumping
    every line Jev has no opinion on is also the opposite of the point: those
    are exactly the items adding zero information over what residual_worklist
    already gives, so they shouldn't be what eats the budget.
    """
    from . import jev as jev_mod

    trusted, unsure, unknown = [], [], []
    for cs in candidate_sets:
        result = jev_results.get(cs.bank_line.row_index)
        if not cs.candidates or result is None:
            unknown.append(cs)
            continue
        conf = min(result.get("plausible", 0.0), result.get("reason_confidence", 0.0))
        tier = jev_mod.review_tier(conf)
        (trusted if tier == "trusted" else unsure if tier == "unsure" else unknown).append(
            (cs, result, conf) if tier != "unknown" else cs)

    lines = [
        "=== JEV CANDIDATE ANALYSIS — ADVISORY ONLY, NOT EVIDENCE ===",
        "A deterministic pass (matching.py) found candidates by amount/text/date; "
        "Jev scored each one. This is a LEAD, exactly like semantic_search's hits — "
        "read the narrations and confirm before citing anything from this section "
        "in a finding. You may disagree, investigate further, or override.",
        f"{len(trusted)} trusted, {len(unsure)} worth your judgment, "
        f"{len(unknown)} with no usable signal at all.\n",
    ]

    if trusted:
        lines.append(f"--- TRUSTED ({len(trusted)}) — high confidence both ways, "
                     f"noted for awareness, not re-investigation ---")
        for cs, result, conf in trusted:
            r, _ = cs.candidates[0]
            lines.append(f"  bank[{cs.bank_line.row_index}] {cs.bank_line.amount} <-> "
                        f"cb[{r.row_index}] {r.total}: {result['reason']} ({conf:.0%})")

    if unsure:
        lines.append(f"\n--- UNSURE ({len(unsure)}) — your judgment adds real value here ---")
        for cs, result, conf in unsure:
            ln = cs.bank_line
            r, score = cs.candidates[0]
            lines.append(f"  bank[{ln.row_index}] {ln.narration!r} ({ln.amount}, {ln.date})")
            lines.append(f"    vs cb[{r.row_index}] {r.description!r} ({r.total}, {r.date})  "
                        f"[candidate score {score}]")
            lines.append(f"    Jev's guess: {result['reason']} "
                        f"(plausible={result['plausible']:.0%}, "
                        f"reason_confidence={result['reason_confidence']:.0%})")
            if len(cs.candidates) > 1:
                r2, score2 = cs.candidates[1]
                lines.append(f"    runner-up: cb[{r2.row_index}] {r2.description!r} "
                            f"({r2.total})  [score {score2}]")

    if unknown:
        lines.append(f"\n--- NO USABLE SIGNAL ({len(unknown)}) — raw facts only, "
                     f"no guess attached (none exists). Showing the "
                     f"{min(unknown_limit, len(unknown))} largest by amount; "
                     f"use residual_worklist/search_bank for the rest, don't "
                     f"re-derive this list from here. ---")
        biggest = sorted(unknown, key=lambda cs: -abs(cs.bank_line.amount))[:unknown_limit]
        for cs in biggest:
            ln = cs.bank_line
            lines.append(f"  bank[{ln.row_index}] {ln.narration!r} ({ln.amount}, {ln.date})")
        if len(unknown) > unknown_limit:
            lines.append(f"  ... and {len(unknown) - unknown_limit} more, "
                         f"all with no usable signal.")

    return "\n".join(lines)


class _Office:
    """The accountant's office: every tool, all deterministic, heavy artifacts
    cached across calls. Every figure a tool emits is registered so findings
    can be ground-checked against what the code actually said."""

    def __init__(self, ask_fn: Optional[Callable[[str], str]] = None,
                 period_from: Optional[str] = None,
                 period_to: Optional[str] = None,
                 data_dir: Optional[Path] = None,
                 question_mode: bool = False,
                 on_progress: Optional[Callable[[dict], None]] = None):
        self._bundle = None
        self._rows = None
        # Same callback run_accountant's tool loop reports through -- but the
        # Jev auto-apply pass happens INSIDE _get_year(), before the AI's own
        # loop starts, so it needs its own way to report out. Kept separate
        # from the loop's per-tool-call updates (see _run_jev_and_auto_apply_
        # trusted) so a human watching the feed sees "what Jev already
        # resolved" as its own thing, not buried in or overwritten by the
        # AI's tool-call timeline.
        self.on_progress = on_progress
        # A single question ("what is the gap?") doesn't warrant a full
        # anomaly scan the way a whole engagement does -- t_finish's
        # anomalies gate applies only outside question mode.
        self.question_mode = question_mode
        self.data_dir = data_dir or settings.data_dir
        # The reconciliation window this engagement is scoped to. When a run
        # covers Jan-Mar, the investigator must see Jan-Mar only -- ruling on
        # April-December items inside a 3-month statement was exactly the scope
        # leak seen live (2608 lines quoted on a 629-line run, postings
        # recommended for out-of-window months).
        self.window = ((period_from, period_to)
                       if (period_from or period_to) else None)
        self.coverage = None
        self._emitted: set[str] = set()
        self.findings: list[Finding] = []
        self.ask_fn = ask_fn               # how to reach the human; None = absent
        self.plan: list[str] = []
        self.plan_response: str = ""
        self.questions: list[dict] = []
        self.explanations: dict = {}       # amount -> per-item conclusion
        self._residual_idx = None
        self.called: set[str] = set()      # tools actually invoked this session
        self._seen_calls: set[str] = set() # name+args seen, for repeat stubs
        # Set by t_finish itself -- the loop reads this, NOT just "was finish
        # called", so a rejected finish (a required tool skipped) genuinely
        # keeps the engagement going rather than ending on a warning nobody
        # gets a turn to read.
        self.finish_accepted = False
        # Computed once in _get_year(), reused by t_variance's dense prompt so
        # Jev is never called twice for the same engagement.
        self._jev_candidate_sets = None
        self._jev_results: dict = {}
        self.jev_auto_applied: list = []   # uids auto-resolved before the AI started

    # ---- plumbing ----------------------------------------------------------
    def _j(self, obj, cap: Optional[int] = None) -> str:
        """Serialize a tool result, registering every number it contains.

        Compact separators drop the spaces JSON adds after ',' and ':'. On a
        40-item worklist repeating the same keys per row that is ~10-15% off
        the tool output, and every tool output is re-sent on every later turn.

        `cap` is the truncation ceiling. The default is deliberately modest, but
        the OVERVIEW tools (survey, variance, the tie-out) legitimately return
        more than that — the merged survey alone is ~15 KB — and truncating them
        mid-JSON is what made survey report an empty folder. Those tools pass a
        larger cap via dispatch. Truncation still guards against a runaway dump.
        """
        cap = _TOOL_OUTPUT_CAP if cap is None else cap
        s = json.dumps(obj, default=str, separators=(",", ":"))
        for num in _NUM_RE.findall(s):
            # Normalize on the way IN too, so '6698000.00' in a tool result
            # matches '6698000' written by the model (and vice versa). The
            # old code stored the raw number on both sides, so a figure
            # re-typed without '.00' failed the check and produced a false
            # UNVERIFIED stamp.
            self._emitted.add(_norm_fig(num))
        return s[:cap]

    def _get_bundle(self):
        if self._bundle is None:
            # Shared signature-keyed cache: a new chat reuses the parse when the
            # files are unchanged, so the investigator does not pay the full
            # 3-4 minute re-parse on its first tool call. The fingerprint means
            # a changed dataset still re-parses on its own.
            from .service import _ingest_cached
            b = _ingest_cached(data_dir=self.data_dir)
            if self.window:
                # The window applies to a COPY: `_apply_period_window` trims in
                # place, and mutating the shared cache would poison every later
                # run in the process (the exact bug `_window_safe_bundle` fixes).
                from .service import _apply_period_window, _window_safe_bundle
                b = _window_safe_bundle(b)
                _apply_period_window(b, self.window[0], self.window[1])
            self._bundle = b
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
        self.called.add(name)          # the evidence gate checks this set

        # Repeat-call stub. The office is deterministic, so the SAME tool with
        # the SAME arguments returns the same big payload — and the model, told
        # not to re-call, sometimes does anyway and re-pays for a wall of text
        # it already has. A repeat gets a one-line pointer instead of the
        # payload. Rulings and reaching the human are never stubbed: they carry
        # state and must run every time. The number-registering side effect
        # already happened on the first call, so grounding is unaffected.
        sig = f"{name}:{json.dumps(args, sort_keys=True, default=str)}"
        if name not in _NO_STUB and sig in self._seen_calls:
            return self._j({"repeat": True,
                            "note": f"You already called {name} with these "
                                    f"arguments this session — the answer has "
                                    f"not changed. Use your earlier result "
                                    f"instead of re-reading it."})
        self._seen_calls.add(sig)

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
        # Overview tools return a whole picture of the data and are read once;
        # starving them mid-JSON breaks them (survey reported an empty folder at
        # the 6 KB default). They get room; everything else stays lean.
        cap = _LARGE_OUTPUT_CAP if name in _LARGE_TOOLS else _TOOL_OUTPUT_CAP
        return self._j(out, cap=cap)

    # ---- tools -------------------------------------------------------------
    def t_survey(self, period: Optional[str] = None):
        """The three old survey views in one turn. Each turn re-sends the whole
        history, so two extra opening calls cost real money every engagement.

        Combines the RAW dicts. The first version round-tripped each sub-result
        through self._j — which truncates to _TOOL_OUTPUT_CAP and then re-parses
        — so a 7.7 KB ingest summary was cut at 6 KB mid-string and json.loads
        blew up, making survey report NO RECORDS on a folder full of them. Never
        parse a deliberately-truncated string; hand dispatch the whole dict and
        let it serialize once."""
        return {"files": self.t_list_files(),
                "records": self.t_ingest_summary(),
                "schedules": self.t_supporting_schedules(period)}

    def t_list_files(self):
        out = []
        for p in sorted(self.data_dir.glob("*")):
            if p.is_file():
                size = p.stat().st_size
                out.append({"file": p.name, "bytes": size,
                            "note": "ZERO BYTES — corrupt, unreadable" if size == 0 else ""})
        return {"data_dir": str(self.data_dir), "files": out}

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
        # The stated closing on the PDF is the closing of the WHOLE statement.
        # On a windowed run (say Jan-Mar of a 12-month PDF) the computed close
        # is the window's, so comparing the two reports a parsing failure that
        # is really just the window — and the investigator then refuses to
        # conclude. The line-by-line running-balance proof is the real check and
        # holds either way; the end-to-end closing tie is only meaningful when
        # every line of the statement is present.
        windowed = getattr(b, "window", None) is not None or bool(
            getattr(b, "window_excluded", None))
        stated_close = b.statement_header.get("closing")
        out = {"bank_statement": None if bank is None else {
            "proof": "opening + every line must reproduce the bank's own running balance",
            "lines_checked": bank.checked, "mismatches": len(bank.mismatches),
            "computed_closing": bank.computed_close,
            "stated_closing": stated_close,
            "windowed": windowed,
            "passed": bank.ok if windowed
                      else (bank.ok and bank.computed_close == stated_close),
            "note": ("A period was selected, so this proof checks that every "
                     "line in the WINDOW reproduces the bank's running balance. "
                     "The statement's printed closing covers the full document "
                     "and is not expected to match a partial window — that is "
                     "not a parsing failure." if windowed else ""),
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
        out["supporting_schedules"] = [
            {"file": t.file, "sheet": t.sheet, "shape": t.shape,
             "arithmetic_integrity_ok": t.integrity_ok}
            for t in self._get_bundle().adhoc_tables]
        return out

    def t_preview_sheet(self, file: str, sheet: Optional[str] = None,
                        rows: int = 10):
        import openpyxl
        path = self.data_dir / file if not file.startswith(str(settings.base_dir)) \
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
        from .matching import reconcile
        b = self._get_bundle()
        rows = self._get_rows()
        match_result = reconcile(b.statement_lines, rows)
        rep = build_tieout(b, match_result, rows)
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

    def t_variance(self, period: Optional[str] = None):
        """The variance-first reconciliation: the gap is bank_net - cashbook_net
        (exact, no matching), decomposed into reconciling items that always sum
        back to it. The deterministic passes settle the mechanical part
        (reversals, schedule-backed transfers, timing); what remains is the
        RESIDUAL — the unexplained items, biggest first, for YOU to investigate.

        Every figure here is computed by code because amounts must never be
        guessed. What the residual items MEAN is yours to work out: look at the
        biggest ones, notice which counterparties recur, research the ones you
        cannot place (research_term), check whether a large inflow has an
        offsetting outflow (search_bank), and record what you conclude
        (record_finding). The system does not decide these for you on purpose.

        Before you see any of this, a deterministic pass (matching + Jev,
        `jev_auto_resolved` below) has already closed out the items it was
        confident about — those never appear in residual_worklist at all.
        What's left is what genuinely needs your judgment.
        """
        from decimal import Decimal
        from .money import quantize
        from .variance import residual_items

        year = self._get_year()   # triggers the Jev auto-apply pass, once
        months = [m for m in year.months if (period is None or m.period == period)]

        # RESEARCH THE RESIDUAL'S RECURRING NAMES — deterministically, whether or
        # not you would have chosen to. A model may "recognise" a name from
        # training, but that memory is unverifiable; only a cited research result
        # (or the records) may back a claim about who an entity is. These notes
        # are the grounding you MUST use instead of your own recollection.
        researched = self._research_residual(year)

        return {
            "annual_variance": year.total_variance,
            "residual_unreconciled": quantize(sum((m.residual for m in months), Decimal("0")))
            if period else year.residual,
            "invariant_holds": all(m.consistent for m in year.months),
            "per_month": [
                {"period": m.period, "variance": m.variance, "residual": m.residual,
                 "explained_items": len(m.explained), "unexplained_items": len(m.unexplained)}
                for m in months],
            "residual_worklist": residual_items(year, limit=30),
            "researched_entities": researched,
            "jev_auto_resolved": len(self.jev_auto_applied),
            "jev_candidate_analysis": self._jev_dense_prompt(),
            "note": "residual_worklist is YOURS to explain — it already EXCLUDES "
                    "jev_auto_resolved items, those are done. researched_entities "
                    "holds what the SYSTEM looked up about the recurring names — "
                    "use THOSE facts, not your own memory, to say what an entity "
                    "is. jev_candidate_analysis covers what's left after "
                    "auto-resolution — advisory, same footing as semantic_search, "
                    "verify before citing. A large inflow from a collector usually "
                    "has an offsetting outflow: look for it (search_bank) before "
                    "calling it unexplained. Amounts are exact; meaning must be cited.",
        }

    def _jev_dense_prompt(self) -> str:
        """Formats the ALREADY-COMPUTED candidate_sets/jev_results (from
        _run_jev_and_auto_apply_trusted, cached on _get_year()) into the dense
        tiered text — never re-calls Jev. Only the unsure/unknown tiers matter
        here; trusted items were already removed from the residual entirely."""
        from . import jev as jev_mod
        if self._jev_candidate_sets is None:
            return ("Jev not configured (no API key) — skipped."
                    if not jev_mod.jev_available() else
                    "Jev candidate analysis unavailable this run.")
        # Trusted pairs are already auto-applied (see _auto_apply_trusted_jev)
        # and gone from residual_worklist -- repeating them here would just be
        # noise the AI has to read past to reach what's actually unresolved.
        def _tier(cs):
            r = self._jev_results.get(cs.bank_line.row_index) or {}
            conf = min(r.get("plausible", 0.0), r.get("reason_confidence", 0.0))
            return jev_mod.review_tier(conf)

        pending = [cs for cs in self._jev_candidate_sets if _tier(cs) != "trusted"]
        return build_dense_residual_prompt(pending, self._jev_results)

    def _research_residual(self, year, limit: int = 6) -> list:
        """Look up the recurring counterparties driving the residual — every run,
        cached. This is the enforcement of the no-memory rule: the grounding is
        produced by the tool, so the investigator cannot fall back on training
        recall for what these organisations are."""
        from . import research
        if not research.research_available():
            return [{"note": "no research provider configured — entities cannot "
                             "be verified; treat all as UNIDENTIFIED"}]
        items = [{"description": i.label, "amount": float(i.contribution)}
                 for m in year.months for i in m.unexplained]
        try:
            found = research.research_unknowns(
                items, context=settings.client_context,
                country=settings.client_country, limit=limit)
        except Exception as e:  # noqa: BLE001
            return [{"note": f"research failed: {type(e).__name__}"}]
        return [{"entity": k, "is": f.get("entity_type", ""),
                 "industry": f.get("industry", ""),
                 "means": f.get("implication", ""),
                 "sources": f.get("sources", [])[:2]}
                for k, f in found.items()]

    def t_offsetting_candidates(self, limit: int = 60, max_days: int = 120):
        """Arithmetic leads only. Deliberately returns no confidence score and
        no interpretation: scoring a guess would let the model inherit our
        guess as if it were evidence."""
        from .dates import period_key
        from .variance import (EvidenceIndex, explain_year, offsetting_candidates,
                               offsetting_summary)

        b = self._get_bundle()
        rows = self._get_rows()
        idx = EvidenceIndex(b.statement_lines, rows, b.adhoc_tables)
        allp = sorted({period_key(l.date) for l in b.statement_lines if l.date})
        year = explain_year(b.statement_lines, rows, b.adhoc_tables, allp, index=idx)
        cands = offsetting_candidates(year, limit=limit, max_days=max_days)
        return {
            "summary": offsetting_summary(year),
            "candidates": [
                {"amount": str(c["amount"]), "difference": str(c["difference"]),
                 "days_apart": c["days_apart"],
                 "a": {**c["a"], "amount": str(c["a"]["amount"])},
                 "b": {**c["b"], "amount": str(c["b"]["amount"])}}
                for c in cands],
            "reminder": ("These are amount coincidences. Two items being "
                         "near-equal and opposite is NOT evidence they are the "
                         "same movement — read the narrations and establish who "
                         "the counterparties are before concluding anything."),
        }

    def t_semantic_search(self, text: str, amount: str = "",
                          top_k: int = 10):
        """Fuzzy narration search — catches reordered, abbreviated, or
        misspelled counterparty names that search_bank's exact substring
        match misses (e.g. 'AWAKAN ADEBOWALE' vs 'ADEBOWALE OLUFEMI AWAKAN').

        Use this ONLY when search_bank (exact word) returns nothing useful.
        Returns the closest narrations with a similarity score, optionally
        filtered to lines near an amount. A high score is a LEAD, not proof —
        read the narration and confirm before citing it. (Was embedding-based
        semantic search; replaced with rapidfuzz after the embedding model
        crashed the process in production — token-level fuzzy matching
        catches reordered/misspelled names but not conceptual similarity.)
        """
        from decimal import Decimal
        from rapidfuzz import fuzz
        b = self._get_bundle()
        amt = None
        if amount and amount.strip():
            try:
                amt = Decimal(amount.strip().replace(",", ""))
            except Exception:  # noqa: BLE001 — a bad amount just disables the gate
                amt = None
        rel_tol = Decimal("0.15")
        scored = []
        for ln in b.statement_lines:
            if amt is not None and ln.amount is not None:
                tol = max(abs(ln.amount) * rel_tol, Decimal("1000"))
                if abs(abs(ln.amount) - abs(amt)) > tol:
                    continue
            score = fuzz.token_set_ratio(text or "", ln.narration or "")
            scored.append((score, ln))
        scored.sort(key=lambda x: -x[0])
        hits = [{"score": round(s / 100, 3), "narration": ln.narration or "",
                "amount": str(ln.amount), "date": str(ln.date or ""),
                "row_index": getattr(ln, "row_index", None)}
               for s, ln in scored[:max(1, int(top_k or 10))]]
        return {"query": text, "hits": hits,
                "reminder": ("Similarity is a LEAD, not evidence — confirm the "
                             "narration and amount before citing it.")}

    def t_batch_tieout(self):
        from .batch import salary_section
        out = []
        for sec in salary_section(self._get_bundle()):
            for o in sec["options"]:
                out.append({"period": sec["period"], "source": o["source"],
                            "support_total": o["support_total"],
                            "closest_bulk_transfer": o["bulk_amount"],
                            "off_by": o["bulk_off_by"],
                            "entries": o["staff_total"], "matched": o["matched_n"],
                            "pct_matched": o["pct_matched"],
                            "verdict": o["verdict_code"],
                            "verdict_text": o["verdict"]})
        return {"batch_vs_bank": out}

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

    def t_research_term(self, term: str, why: str = "",
                        hypothesis: str = "", industry_hint: str = ""):
        """Look up an organisation or term the records do not explain.

        You control the framing. `hypothesis` is the specific question you want
        answered — e.g. "money comes IN to a tax authority: is this a revenue
        collector remitting what it collected, or a funder?". A precise question
        gets a precise answer; a bare name gets a vague one (which is how a
        collector gets mislabelled a 'funder'). `industry_hint` narrows the
        search when a name is ambiguous.

        What you do NOT control is the observed direction and a sample narration
        — those are read from the books, not your prompt, so the identification
        can never contradict what the money actually did.
        """
        from . import research
        if not research.research_available():
            return {"ok": False,
                    "reason": "no research provider configured for this "
                              "deployment — reason from the records alone"}

        lines = [l for l in self._get_bundle().statement_lines
                 if term.upper() in (l.narration or "").upper()]
        evidence = {}
        if lines:
            inflow = sum(1 for l in lines if l.amount > 0)
            evidence["direction"] = ("money flows IN from this entity"
                                     if inflow > len(lines) / 2
                                     else "money flows OUT to this entity")
            evidence["occurrences"] = str(len(lines))
            evidence["sample_narration"] = (lines[0].narration or "")[:120]
        # The investigator's own framing, passed through so research answers the
        # question actually being asked rather than a generic "what is this".
        if hypothesis:
            evidence["question"] = hypothesis[:300]
        if industry_hint:
            evidence["industry_hint"] = industry_hint[:60]

        f = research.research_entity(
            term, context=settings.client_context,
            country=settings.client_country, evidence=evidence or None)
        return {**f, "occurrences_in_statement": len(lines),
                "caution": "evidence, not proof — where this disagrees with "
                           "the transactions, the transactions win"}

    def t_supporting_schedules(self, period: Optional[str] = None):
        from pathlib import Path
        from decimal import Decimal
        from .money import quantize
        from .dates import period_key
        """The supporting schedules (payroll and vendor lists) that sit BEHIND
        the cashbook's summary lines.

        The cashbook records a month's payroll as one line; these files hold the
        individual entries the bank shows separately. Without them the two sides
        cannot be compared at the same level of detail.
        """
        b = self._get_bundle()
        out = []
        for t in b.adhoc_tables:
            entries = list(t.entries)
            if period:
                entries = [e for e in entries
                           if getattr(e, "date", None)
                           and period_key(e.date) == period]
                if not entries:
                    continue
            total = sum((e.amount for e in entries), Decimal("0"))
            out.append({"file": Path(getattr(t, "file", "")).name,
                        "entries": len(entries), "total": str(quantize(total))})
        return {"schedules": out,
                "total_entries": sum(s["entries"] for s in out),
                "note": "these are the DETAIL behind summary cashbook lines; "
                        "compare them to the bank at this level"}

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

    def t_explain_item(self, item_id: str, status: str,
                       what_it_is: str, action: str,
                       category: str = "", evidence: str = "",
                       recommendation: str = ""):
        """Rule on ONE residual item, named by its id.

        The id comes from `variance` / `residual_groups`. Taking an amount
        instead let a ruling land on any item that happened to share the
        figure; an id names exactly one line and nothing else.
        """
        known = self._residual_index()
        uid = (item_id or "").strip()
        if uid not in known:
            return {"accepted": False,
                    "error": (f"no residual item has id {uid!r}. Use an id from "
                              f"`variance` or `residual_groups` — ids look like "
                              f"'2025-01#0007'."),
                    "sample_ids": list(known)[:5]}
        st = (status or "").strip().upper()
        if st not in ("EXPLAINED", "UNEXPLAINED"):
            return {"accepted": False,
                    "error": "status must be EXPLAINED or UNEXPLAINED"}
        bad_rec = self._validate_recommendation(recommendation)
        if bad_rec:
            return {"accepted": False, "error": bad_rec}
        rec = ((recommendation or "").strip().lower()
               or self._default_recommendation(category, st))
        # An explanation with no evidence is a guess wearing a conclusion's
        # clothes — the one thing this whole system exists to prevent.
        if st == "EXPLAINED":
            bad = self._evidence_gate(evidence)
            if bad:
                return bad
        meta = known[uid]
        self.explanations[uid] = {
            "item_id": uid,
            "period": meta["period"], "amount": meta["amount"],
            "label": meta["label"], "side": meta["side"],
            "status": st, "category": (category or "").strip() or "other",
            "what_it_is": what_it_is, "evidence": evidence, "action": action,
            "recommendation": rec,
        }
        return {"accepted": True, "ruled": uid, "label": meta["label"],
                "explained_so_far": len(self.explanations),
                "still_open": max(0, len(known) - len(self.explanations))}

    # Tools whose output can legitimately ESTABLISH what an item is. The gate
    # below turns evidence from an asserted string into a checked one: naming a
    # tool that never ran is rejected at the door, and the rejection is what
    # forces the model to actually go and call it.
    _EVIDENCE_TOOLS = ("search_bank", "search_cashbook", "research_term",
                       "variance", "residual_groups", "offsetting_candidates",
                       "semantic_search", "batch_tieout", "anomalies",
                       "verify_parsing", "preview_sheet", "survey",
                       "reconciliation_statement")

    def _default_recommendation(self, category: str, status: str) -> str:
        # The recommendation implied by a ruling's status and category, used
        # when the model does not pass one explicitly. The model can always
        # override with the `recommendation` parameter.
        if status == "UNEXPLAINED":
            return "research"
        cat = (category or "").lower()
        if any(k in cat for k in ("unrecorded_credit", "unrecorded_payment",
                                  "bank_charge", "error")):
            return "post_to_cashbook"
        if any(k in cat for k in ("timing", "in_books_not_on_bank",
                                  "outstanding", "pass_through")):
            return "timing"
        if cat in ("reversal", "settled"):
            return "exception"
        return "research"

    def _validate_recommendation(self, recommendation: str) -> Optional[str]:
        # None when valid (or empty); an error string when not.
        rec = (recommendation or "").strip().lower()
        if rec and rec not in _RECOMMENDATIONS:
            return ("recommendation must be one of "
                    + ", ".join(_RECOMMENDATIONS))
        return None

    def _evidence_gate(self, evidence: str):
        """None when the evidence passes; a rejection dict when it does not."""
        ev = (evidence or "").lower()
        named = [t for t in self._EVIDENCE_TOOLS if t in ev]
        if not named:
            return {"accepted": False,
                    "error": ("`evidence` must NAME the tool result that "
                              "established this (e.g. 'search_bank: sweep out "
                              "on 04-Mar'). A conclusion with no named source "
                              "cannot go on a signed statement.")}
        missing = [t for t in named if t not in self.called]
        if missing:
            return {"accepted": False,
                    "error": (f"evidence cites {', '.join(missing)}, but that "
                              f"tool has not been called this session. Call it "
                              f"first — the citation must follow the work, "
                              f"never replace it.")}
        return None

    def _residual_index(self) -> dict:
        """Every unexplained item, keyed by its own id.

        Previously keyed by AMOUNT, which collapsed unrelated items: eight
        different lines at 50.00 shared one key, so a ruling on any of them
        either claimed all eight or had to guess. Both happened — a ruling for
        AWAKAN landed on NGF ABUJA, and a pattern for BOLANLE swept in a second
        person. An id per item removes the ambiguity entirely.
        """
        if self._residual_idx is None:
            year = self._get_year()
            out: dict = {}
            for m in year.months:
                for i in m.unexplained:
                    out[i.uid] = {
                        "period": i.period or m.period,
                        "label": i.label,
                        "amount": str(i.contribution),
                        "side": i.side,
                        "date": str(i.date or ""),
                    }
            self._residual_idx = out
        return self._residual_idx

    def _get_year(self):
        """The explained year, computed once per office. Four tools used to
        re-run the whole evidence pass each — minutes of redundant work per
        engagement turn."""
        if getattr(self, "_year", None) is None:
            from .dates import period_key
            from .variance import EvidenceIndex, explain_year
            b = self._get_bundle()
            rows = self._get_rows()
            idx = EvidenceIndex(b.statement_lines, rows, b.adhoc_tables)
            allp = sorted({period_key(l.date) for l in b.statement_lines if l.date})
            year = explain_year(b.statement_lines, rows, b.adhoc_tables,
                                allp, index=idx)
            self._run_jev_and_auto_apply_trusted(year, b, rows)
            self._year = year
        return self._year

    def _run_jev_and_auto_apply_trusted(self, year, bundle, rows) -> None:
        """Computed ONCE, before the AI ever sees the residual: find
        candidates (matching.py), classify them (Jev), and deterministically
        close out the ones Jev is confident about — no AI turn spent
        confirming what's already known. Caches candidate_sets/jev_results so
        t_variance's dense prompt (for what's left) never re-calls Jev.

        Degrades to a no-op if Jev has no key configured — this must never
        block the engagement, which works with zero API keys."""
        from . import jev as jev_mod
        if not jev_mod.jev_available():
            return
        try:
            from .matching import find_jev_candidates, reconcile
            extra_criteria = self._custom_reason_criteria()
            result = reconcile(bundle.statement_lines, rows)
            candidate_sets = find_jev_candidates(bundle.statement_lines, rows, result)
            jev_results = {}
            for cs in candidate_sets:
                if not cs.candidates:
                    continue
                r, _ = cs.candidates[0]
                days = (abs((cs.bank_line.date - r.date).days)
                       if cs.bank_line.date and r.date else None)
                out = jev_mod.evaluate_pair(cs.bank_line.narration, r.description,
                                            cs.bank_line.amount - r.total, days,
                                            extra_reason_criteria=extra_criteria)
                if out is not None:
                    jev_results[cs.bank_line.row_index] = out
            self._jev_candidate_sets = candidate_sets
            self._jev_results = jev_results
            self._auto_apply_trusted_jev(year, candidate_sets, jev_results, extra_criteria)
            self._report_jev_summary(candidate_sets)
        except Exception:  # noqa: BLE001 — advisory only, must never break the engagement
            pass

    def _custom_reason_criteria(self) -> dict:
        """Standing custom classifiers a human has added (see
        pipeline.load_instructions), keyed by their label. Disabled entries
        are skipped. Empty dict if none, or if the sidecar is missing/corrupt
        -- load_instructions already degrades safely on its own."""
        from . import pipeline
        return {i["label"]: i["text"] for i in pipeline.load_instructions(self.data_dir)
               if i.get("kind") == "jev_classifier" and i.get("active", True)
               and i.get("label")}

    def _report_jev_summary(self, candidate_sets: list) -> None:
        """One-time report of what the deterministic+Jev pass just resolved,
        BEFORE the AI investigator's own loop starts -- so a human watching
        the live feed can review Jev's work on its own, while the AI keeps
        going in the background and its own findings arrive later."""
        if self.on_progress is None:
            return
        by_category: dict = {}
        for uid in self.jev_auto_applied:
            cat = self.explanations.get(uid, {}).get("category", "other")
            by_category[cat] = by_category.get(cat, 0) + 1
        try:
            self.on_progress({
                "kind": "jev_summary",
                "candidates_considered": len(candidate_sets),
                "auto_resolved": len(self.jev_auto_applied),
                "by_category": by_category,
            })
        except Exception:  # noqa: BLE001 — advisory, never load-bearing
            pass

    def _auto_apply_trusted_jev(self, year, candidate_sets: list, jev_results: dict,
                                extra_reason_criteria: Optional[dict] = None) -> None:
        """Deterministically close out TRUSTED Jev pairs. Writes BOTH places a
        resolved item has to land: Item.reason/evidence/confidence (so it
        drops out of the worklist — office.explanations alone does NOT do
        this, since unexplained_items is computed purely from Item.reason)
        and office.explanations (so it still appears in the final report —
        Item.reason alone does NOT do this either, since
        report.explanations = list(office.explanations.values()) exclusively).
        Both are needed together or an auto-resolved item either stays on
        the worklist or silently vanishes from the report.

        reason/what_it_is reuse jev.REASON_CRITERIA's own descriptions
        directly (already plain English, e.g. "A small difference explained
        by kobo/cent rounding.") — same for recommendation/action via
        jev.RECOMMENDATION_CRITERIA. No separate action-sentence table.

        recommendation uses Jev's own answer ONLY if ITS OWN confidence also
        clears the trusted floor — live testing found reason and
        recommendation are not equally reliable on the same pair (a 96%
        confident "rounding" alongside only a 41% confident "exception," the
        wrong call). Below that, falls back to the existing deterministic
        _default_recommendation(category, status) rather than trusting a
        shakier Jev answer just because the pairing itself is trusted.

        Every auto-applied entry is tagged source="jev_auto" with Jev's own
        confidence numbers kept alongside it — never presented as a human or
        AI-verified ruling.
        """
        from . import jev as jev_mod

        reason_criteria = ({**jev_mod.REASON_CRITERIA, **extra_reason_criteria}
                           if extra_reason_criteria else jev_mod.REASON_CRITERIA)
        uid_by_key: dict = {}
        item_by_uid: dict = {}
        for m in year.months:
            for i in m.items:
                if i.row_index is not None:
                    uid_by_key[(i.side, i.row_index)] = i.uid
                item_by_uid[i.uid] = i

        for cs in candidate_sets:
            result = jev_results.get(cs.bank_line.row_index)
            if not cs.candidates or result is None:
                continue
            conf = min(result.get("plausible", 0.0), result.get("reason_confidence", 0.0))
            if jev_mod.review_tier(conf) != "trusted":
                continue
            r, _ = cs.candidates[0]
            reason = result["reason"]
            rec_conf = result.get("recommendation_confidence", 0.0)
            if jev_mod.review_tier(rec_conf) == "trusted":
                recommendation = result["recommendation"]
            else:
                recommendation = self._default_recommendation(reason, "EXPLAINED")
            what_it_is = reason_criteria.get(reason, reason)
            action = jev_mod.RECOMMENDATION_CRITERIA.get(recommendation, recommendation)
            evidence = (f"Jev (TypeSafe, advisory) matched this against "
                       f"cb[{r.row_index}] {r.description!r} — {reason}, "
                       f"{conf:.0%} confidence. Auto-applied, not "
                       f"independently investigated by the accountant.")
            for uid in (uid_by_key.get(("BANK", cs.bank_line.row_index)),
                       uid_by_key.get(("CASHBOOK", r.row_index))):
                if uid is None:
                    continue
                item = item_by_uid.get(uid)
                if item is None or item.reason:   # already explained -- never overwrite
                    continue
                item.reason = reason
                item.evidence = evidence
                item.confidence = "medium"        # never "high" -- reserved for certain rule matches
                self.explanations[uid] = {
                    "item_id": uid, "period": item.period, "amount": str(item.contribution),
                    "label": item.label, "side": item.side,
                    "status": "EXPLAINED", "category": reason,
                    "what_it_is": what_it_is, "evidence": evidence, "action": action,
                    "recommendation": recommendation, "source": "jev_auto",
                    "jev_confidence": conf, "jev_recommendation_confidence": rec_conf,
                }
                self.jev_auto_applied.append(uid)

    def t_residual_groups(self, min_size: int = 3):
        """Triage map over the residual. Counting is ours; meaning is the AI's."""
        from .variance import residual_groups
        year = self._get_year()
        groups = residual_groups(year, min_size=max(2, int(min_size or 3)))
        return {"clusters": [
            {**g, "total": str(g["total"]), "gross": str(g["gross"]),
             "sample": [{**sm, "amount": str(sm["amount"])} for sm in g["sample"]]}
            for g in groups],
            "how_to_use": ("For each cluster: establish what the counterparty "
                           "is (researched_entities / research_term), read the "
                           "sample, then rule with explain_group(contains="
                           "<token>). gross >> |total| means paired in-and-out "
                           "movements — check offsetting_candidates before "
                           "calling anything missing.")}

    def t_explain_group(self, contains: str = "", status: str = "",
                        what_it_is: str = "", action: str = "",
                        direction: str = "any", category: str = "",
                        evidence: str = "", max_abs: str = "",
                        item_ids: Optional[list] = None,
                        recommendation: str = ""):
        """Rule on a CLASS of residual items in one call.

        Two ways to name the class:
          * `item_ids` — an explicit list. Unambiguous; prefer it.
          * `contains` — a word in the narration. Convenient for a large class,
            but a pattern can catch more than you mean: "BOLANLE" matched both
            BOLANLE K AKANDE and ALATISHE KHADIJAT BOLANLE, two different
            people. The reply lists every item this ruling claimed with its id
            and label — read it, and re-rule any stray individually. The last
            ruling on an item wins.
        """
        known = self._residual_index()
        st = (status or "").strip().upper()
        if st not in ("EXPLAINED", "UNEXPLAINED"):
            return {"accepted": False,
                    "error": "status must be EXPLAINED or UNEXPLAINED"}
        bad_rec = self._validate_recommendation(recommendation)
        if bad_rec:
            return {"accepted": False, "error": bad_rec}
        rec = ((recommendation or "").strip().lower()
               or self._default_recommendation(category, st))
        if st == "EXPLAINED":
            bad = self._evidence_gate(evidence)
            if bad:
                return bad

        cap = None
        if str(max_abs).strip():
            try:
                cap = abs(Decimal(str(max_abs).replace(",", "")))
            except InvalidOperation:
                return {"accepted": False,
                        "error": f"max_abs {max_abs!r} is not a number"}

        picked: list = []
        if item_ids:
            unknown = [i for i in item_ids if i not in known]
            if unknown:
                return {"accepted": False,
                        "error": f"not open residual items: {unknown[:5]}"}
            picked = list(item_ids)
        else:
            needle = (contains or "").strip().lower()
            if len(needle) < 3:
                return {"accepted": False,
                        "error": "`contains` needs 3+ characters, or pass item_ids"}
            # Word boundary, not raw substring: `needle in label` let "IRS"
            # match "chaIRS" and sweep a repair payment into a receipts ruling.
            boundary = re.compile(r"(?<![a-z0-9])" + re.escape(needle) + r"(?![a-z0-9])")
            for uid, meta in known.items():
                if not boundary.search((meta["label"] or "").lower()):
                    continue
                amt = Decimal(meta["amount"])
                if direction == "in" and amt <= 0:
                    continue
                if direction == "out" and amt >= 0:
                    continue
                if cap is not None and abs(amt) > cap:
                    continue
                picked.append(uid)

        if not picked:
            return {"accepted": False,
                    "error": f"no open residual item matches {contains!r}"}

        total = quantize(sum((Decimal(known[u]["amount"]) for u in picked),
                             Decimal("0")))
        for uid in picked:
            meta = known[uid]
            self.explanations[uid] = {
                "item_id": uid,
                "period": meta["period"], "amount": meta["amount"],
                "label": meta["label"], "side": meta["side"],
                "status": st, "category": (category or "").strip() or "other",
                "what_it_is": what_it_is, "evidence": evidence, "action": action,
                "recommendation": rec,
            }
        return {"accepted": True,
                "items_covered": len(picked),
                "group_total": str(total),
                # Every item claimed, named. A pattern that caught the wrong
                # person is visible here instead of buried in the report.
                "covered": [{"item_id": u, "label": known[u]["label"],
                             "amount": known[u]["amount"],
                             "period": known[u]["period"]} for u in picked[:40]],
                "check": ("Read the covered list. If an item does not belong to "
                          "this class, rule it again individually — the last "
                          "ruling on an item wins."),
                "still_open": max(0, len(known) - len(self.explanations))}

    def t_record_finding(self, severity: str, title: str, detail: str,
                         figures: list):
        # every money figure must be grounded — both the ones the model LISTS
        # and the ones it merely WRITES into the finding's text
        cited = [_norm_fig(f) for f in figures]
        in_text = [_norm_fig(n) for n in _material_figs(f"{title} {detail}")]
        ungrounded = sorted({n for n in (*cited, *in_text)
                             if n not in self._emitted})
        f = Finding(severity=severity, title=title, detail=detail,
                    figures=figures, grounded=not ungrounded,
                    ungrounded_figures=ungrounded)
        # Dedupe at the SOURCE, not just in the UI. Two findings are the same
        # claim when their normalized titles are near-identical — the model
        # re-records the same fact with slightly different words ("systematic
        # break of ₦6,144,900" vs "systematic break in its running balance")
        # and both survived because the match was exact-string. Prefer the
        # grounded copy: an unverified duplicate of a proven finding is worse
        # than no duplicate, because a reader sees the same fact with
        # contradictory trust labels. Keep the better one; fold the other's
        # ungrounded figures into it as a caution.
        norm_title = re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()
        n_tokens = set(norm_title.split()) if norm_title else set()
        for i, old in enumerate(self.findings):
            old_norm = re.sub(r"[^a-z0-9]+", " ", (old.title or "").lower()).strip()
            old_tokens = set(old_norm.split()) if old_norm else set()
            # Same claim = same normalized title, OR heavy token overlap with
            # the smaller title mostly contained in the larger. This catches
            # "systematic break of 6144900" vs "systematic break in its
            # running balance" (the real duplicate pair) while keeping
            # genuinely different findings apart.
            same = (old_norm == norm_title)
            if not same and n_tokens and old_tokens:
                smaller = min(n_tokens, old_tokens, key=len)
                larger = max(n_tokens, old_tokens, key=len)
                overlap = len(smaller & larger) / len(smaller)
                same = overlap >= 0.7 and len(smaller) >= 3
            if same:
                # Same claim: keep the grounded copy. If the NEW copy is
                # grounded, it replaces the old (whether or not the old was
                # unverified). If the new copy is UNVERIFIED but the old was
                # grounded, keep the grounded old and DISCARD the unverified
                # duplicate's suspect figures — folding them in would mark a
                # proven finding as having ungrounded numbers, which is the
                # contradictory state we saw (grounded=True with 11
                # ungrounded_figures).
                if f.grounded:
                    self.findings[i] = f
                elif old.grounded:
                    pass  # keep the proven copy; drop the unverified duplicate
                else:
                    old.ungrounded_figures = sorted(set(
                        old.ungrounded_figures + f.ungrounded_figures))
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
        # Coverage is the honest completion signal: how much of the residual
        # worklist is ruled, by count AND by gross. The model sees it in the
        # reply so it knows what is still open; the report carries it so the
        # human sees exactly how much of the gap got an explanation.
        known = self._residual_index()
        ruled = [u for u in known if u in self.explanations]
        open_ids = [u for u in known if u not in self.explanations]

        def _gross(ids) -> Decimal:
            return quantize(sum((abs(Decimal(known[u]["amount"]))
                                 for u in ids), Decimal("0")))
        tot_g = _gross(list(known))
        ruled_g = _gross(ruled)
        open_g = _gross(open_ids)
        pct = (round(100.0 * float(ruled_g / tot_g), 1) if tot_g else 100.0)
        self.coverage = {
            "residual_items": len(known), "ruled_items": len(ruled),
            "open_items": len(open_ids),
            "ruled_gross": str(ruled_g), "open_gross": str(open_g),
            "pct_of_gross_ruled": pct,
        }
        # anomalies is REQUIRED before finish (see WORKFLOW step 5) -- catches
        # duplicate postings, reversals, stale outstanding, none of which any
        # other tool checks. Gate it here, not just in prose: a mandate the
        # model can silently skip gets silently skipped, which is exactly
        # what happened before this gate existed.
        if not self.question_mode and "anomalies" not in self.called:
            self.finish_accepted = False
            return {"accepted": False,
                    "error": "finish rejected: you have not called `anomalies` "
                             "this session. It is REQUIRED, every engagement, "
                             "even a clean one -- duplicate postings, "
                             "reversals, implausible dates and stale "
                             "outstanding items are checks no other tool "
                             "runs. Call anomalies, act on what it finds "
                             "(record_finding for anything material), then "
                             "call finish again."}
        self.finish_accepted = True
        out: dict = {"finished": True, "verdict": verdict,
                     "coverage": self.coverage}
        if open_ids and pct < 100.0:
            out["warning"] = (
                f"{len(open_ids)} residual item(s) worth {open_g} remain "
                "unruled. If they genuinely cannot be established from the "
                "documents, rule them EXPLAINED with "
                "recommendation='needs_client_records' and say exactly what "
                "the client must provide - a blank worklist is not an honest "
                "outcome. Call finish again once every item is ruled.")
        return out


def _real_chat(messages: list, tools: list) -> dict:
    import time
    from .ai import _client, accountant_model
    from openai import APIConnectionError, APITimeoutError, RateLimitError
    model = accountant_model()
    last_err: Exception = RuntimeError("unreachable")
    # A long engagement must survive a transient network outage mid-session.
    # The first version retried 3 times over ~12 seconds — and a real 5am
    # blip outlasted it, killing turn 12 of 80 and abandoning the remaining
    # work. Outages are minutes-shaped, so the waits are too (~3 min total).
    for attempt, wait in enumerate((5, 15, 45, 60, 60)):
        try:
            from .ai import sampling_kwargs
            # role="accountant" uses the ACCOUNTANT provider's base URL + key,
            # which may differ from the fast role's (per-role env resolution).
            resp = _client(role="accountant").chat.completions.create(
                model=model, messages=messages, tools=tools,
                **sampling_kwargs(model))
            # Some free-tier routes return choices: null / empty (no
            # completion). Raise INSIDE the try so the retry ladder sees it.
            if not getattr(resp, "choices", None):
                raise RuntimeError(
                    "provider returned no completion choices (free-tier "
                    "transient)")
            break
        except RateLimitError as e:
            # 'insufficient_quota' is NOT a transient rate limit — the account
            # is out of credits, and no amount of waiting fixes it. Retrying
            # just burns the backoff and buries the real cause. Fail fast with a
            # message that names the actual fix.
            body = str(getattr(e, "body", "") or e)
            if "insufficient_quota" in body:
                raise RuntimeError(
                    "the provider account is out of quota (insufficient_quota) "
                    "— top up credits and re-run. This is a billing limit, not "
                    "a code error.") from e
            last_err = e
            time.sleep(wait)
        except (APIConnectionError, APITimeoutError) as e:
            last_err = e
            time.sleep(wait)
        except RuntimeError as e:
            # our own "no completion choices" fault — transient enough to retry
            last_err = e
            time.sleep(wait)
    else:
        raise last_err
    m = resp.choices[0].message
    u = getattr(resp, "usage", None)
    usage = {}
    if u is not None:
        details = getattr(u, "completion_tokens_details", None)
        # cached_tokens is the caching WIN, and the reason it is tracked: the
        # provider discounts a stable prompt prefix automatically, and our loop
        # is append-only behind a fixed system+tools front — so most of each
        # turn's input should be cached. If this number sits near zero, the
        # prefix is being broken somewhere and we are paying full price for
        # the same tokens every turn. Invisible, that costs ~3x; visible, it
        # is a one-line fix wherever the instability crept in.
        pdetails = getattr(u, "prompt_tokens_details", None)
        usage = {"prompt": getattr(u, "prompt_tokens", 0) or 0,
                 "cached": getattr(pdetails, "cached_tokens", 0) or 0,
                 "completion": getattr(u, "completion_tokens", 0) or 0,
                 "reasoning": getattr(details, "reasoning_tokens", 0) or 0}
    return {"content": m.content or "",
            "tool_calls": [{"id": tc.id, "name": tc.function.name,
                            "arguments": tc.function.arguments}
                           for tc in (m.tool_calls or [])
                           if tc is not None and getattr(tc, "function", None)],
            "usage": usage}


def run_accountant(chat_fn: Optional[Callable] = None,
                   max_turns: int = MAX_TURNS,
                   ask_fn: Optional[Callable[[str], str]] = None,
                   question: Optional[str] = None,
                   period_from: Optional[str] = None,
                   period_to: Optional[str] = None,
                   data_dir: Optional[Path] = None,
                   on_progress: Optional[Callable[[dict], None]] = None,
                   plan_text: Optional[str] = None) -> AccountantReport:
    """Run one full engagement, or answer one `question` about the records.
    `chat_fn(messages, tools) -> {"content", "tool_calls"}` is injectable for
    tests; defaults to OpenAI. `ask_fn(question) -> answer` is how the AI
    reaches the human mid-work (None = no human present). `data_dir` overrides
    the records folder (the web app scopes it per user). `on_progress(dict)`,
    if given, is called after every tool dispatch with a small snapshot (turn,
    tool, running counts, the latest finding if one was just recorded) — an
    engagement can run 80 turns deep, and the caller should not have to wait
    for the final report to show the human anything. Advisory only: an
    exception in it never interrupts the engagement. `plan_text`, if given,
    is the business-understanding briefing from the plan step (possibly
    discussed with the human before this run started) -- included in the
    investigator's own task context so it opens already knowing what the
    files are and what the business does, instead of starting cold in front
    of Jev's residual the way it always has until now."""
    from .ai import ai_available
    report = AccountantReport()
    if chat_fn is None and not ai_available(role="accountant"):
        report.error = "no API key — the AI accountant needs a key " \
                       "(the deterministic `reconcile` works without one)"
        return report
    chat = chat_fn or _real_chat
    office = _Office(ask_fn=ask_fn, period_from=period_from,
                     period_to=period_to, data_dir=data_dir,
                     question_mode=bool(question), on_progress=on_progress)
    window_note = ""
    if period_from or period_to:
        window_note = (f"YOU ARE RECONCILING THE WINDOW {period_from} to "
                       f"{period_to} ONLY. Records outside it are excluded "
                       "from the data you see - never rule on, post, or report "
                       "items from other months.\n\n")
    # The plan step's own business-understanding text, built (and possibly
    # discussed) with the human before this run started — the turn that used
    # to start cold in front of Jev's residual now opens already knowing
    # what the files are and what the business does.
    plan_note = ""
    if plan_text and plan_text.strip():
        plan_note = (
            "BUSINESS UNDERSTANDING FROM THE PLAN STEP (built with the "
            "engagement owner before this run started) — use this to "
            "understand what the files are and what the business does; it "
            "is context, not evidence, so still cite a tool result for any "
            "figure or classification you state:\n"
            + plan_text.strip() + "\n\n")
    # Standing instructions the engagement owner saved before this run (see
    # service.add_custom_instruction) — durable rules, separate from the
    # plan's one-time business understanding above. These persist across runs.
    instructions_note = ""
    try:
        from . import pipeline
        active = [i["text"] for i in pipeline.load_instructions(office.data_dir)
                 if i.get("active", True)]
        if active:
            instructions_note = (
                "STANDING INSTRUCTIONS FROM THE ENGAGEMENT OWNER — apply these; "
                "where one conflicts with your own default judgment, the "
                "instruction wins:\n" + "\n".join(f"  - {t}" for t in active) + "\n\n")
    except Exception:  # noqa: BLE001 — advisory context, never blocks a run
        pass
    if question:
        task = (window_note + plan_note + instructions_note + f"The human asks: {question.strip()}\n"
                "Investigate with your tools until you can answer with proven "
                "figures — do not guess, and do not give up while a tool or "
                "ask_human could still tell you more. No propose_plan needed "
                "for a question. Then call finish(verdict='ANSWERED', "
                "summary=<the answer, in plain language>).")
    else:
        # Headless (no ask_fn): standing instructions (above, if any) are the
        # human's input to this run — there is no separate plan-approval step
        # anymore, and nobody is on the other end of ask_human. Both tools
        # exist for the interactive route; here they are turns spent talking
        # to an empty room.
        opening = (
            "Carry out the reconciliation engagement on the records in the "
            "data folder now. Any standing instructions above are already in "
            "force — do NOT call propose_plan, and do NOT call ask_human (no "
            "one is attached; record open questions as findings instead). "
            "Investigate before concluding; record findings; then finish.\n\n"
            if ask_fn is None else
            "Carry out the reconciliation engagement on the records in "
            "the data folder now, applying any standing instructions above. "
            "Propose your own plan for the rest first; investigate before "
            "concluding; record findings; then finish.\n\n")
        task = (window_note + plan_note + instructions_note + opening +
                "The reconciliation statement is built from your explanations, "
                "so it is not done until EVERY residual item is classified into "
                "one of the five reconciling categories. Each item is tagged "
                "with its SIDE — use that: an item on the BANK side that the "
                "cashbook does not have is 'in bank, not in books — post it', "
                "and that is EXPLAINED. An item on the CASHBOOK side the bank "
                "does not have is 'in books, not on bank — timing', EXPLAINED. "
                "You do NOT need any outside document to say this.\n"
                "RULE ON CLASSES FIRST, then the material singletons. Call "
                "`variance` and `residual_groups` to see the classes, then "
                "`explain_group` to rule on a whole class in one call — charges, "
                "sweeps, a named counterparty's transfers — and cover the small "
                "routine tail the same way ('bank charges — post to books'), so "
                "nothing is left unclassified. Use `offsetting_candidates` for "
                "in-and-out pairs; report the net. Reserve UNEXPLAINED for items "
                "that genuinely will not classify — not for items you simply "
                "lack a contract for.\n"
                "Every ruling must carry a recommendation: post_to_cashbook | "
                "timing | research | needs_client_records | exception. If an "
                "item genuinely cannot be established from the documents, rule "
                "it EXPLAINED with recommendation='needs_client_records' and "
                "say in what_it_is exactly what the client must provide — "
                "never leave the worklist blank. Before finish, call "
                "`variance` or `residual_groups` to see how many items are "
                "still open, and finish only when every item is ruled.")
    messages = [
        # DOMAIN goes last, and deliberately after the ground rules: it is the
        # only part of the prompt that describes what differences usually ARE,
        # so it is the part most likely to be mistaken for permission to assume.
        # Rule 2a above still governs it — a pattern tells you which tool to
        # reach for, never what the answer is.
        {"role": "system",
         "content": (policy.preamble(policy.ACCOUNTANT) + _SYSTEM
                     + "\n\n" + policy.DOMAIN)},
        {"role": "user", "content": task},
    ]
    nudged = False
    # Early-finish gate: once the investigator has explained enough of the
    # residual GROSS, there is no value in more turns re-checking the same few
    # small items. 95% by value is the bar; the remaining 5% is typically fee
    # dust the report already rolls up. The gate only nudges — if the model
    # still wants to rule the tail, it may — but it stops the 72-turn grind
    # that was mostly the model re-reading what it already ruled.
    COVERAGE_DONE = 95.0
    cov_nudged = False
    for turn in range(1, max_turns + 1):
        report.turns = turn
        from .log import info, warn
        try:
            msg = chat(messages, _TOOLS)
        except Exception as e:  # noqa: BLE001 — network/model failure ends honestly
            ename = type(e).__name__
            warn("investigation", "turn %d FAILED: %s", turn, ename)
            if ename in ("APITimeoutError", "APIConnectionError"):
                # The caller must be able to tell a dead network from bad
                # books: a timeout is a RETRY signal, not a finding. Name the
                # failure, say the run stopped early, and say what was kept.
                report.error = (
                    f"the AI provider connection failed ({ename}) after the "
                    f"retry budget at turn {turn} — the network or the API is "
                    f"at fault, not the records. Re-run the reconciliation to "
                    f"continue; {len(office.explanations)} ruling(s) already "
                    f"made were kept.")
            else:
                report.error = f"{ename}: {e}"
            break
        u = msg.get("usage") or {}
        if u:
            report.usage["prompt"] += u.get("prompt", 0)
            report.usage["cached"] = report.usage.get("cached", 0) + u.get("cached", 0)
            report.usage["completion"] += u.get("completion", 0)
            report.usage["reasoning"] += u.get("reasoning", 0)
            report.usage["calls"] += 1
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
            # Free-tier models sometimes return malformed tool calls (a null
            # entry, None arguments, a missing id, a null name). Each is
            # handled here instead of crashing the whole engagement — a tool
            # call with unreadable arguments becomes an error result the model
            # can see and correct, not a TypeError that kills turn 2.
            if not isinstance(c, dict):
                continue
            cid = c.get("id") or f"call_{len(report.tool_log)}"
            cname = c.get("name") or ""
            if not cname:
                messages.append({"role": "tool", "tool_call_id": cid,
                                 "content": json.dumps({"error":
                                     "tool call had no function name"})})
                continue
            try:
                args = json.loads(c["arguments"]) if c.get("arguments") else {}
                if not isinstance(args, dict):
                    raise json.JSONDecodeError("arguments not an object",
                                               "", 0)  # noqa: E501
            except json.JSONDecodeError as e:
                out = json.dumps({"error": f"unreadable arguments: {e}"})
            else:
                report.tool_log.append({"tool": cname, "args": args})
                out = office.dispatch(cname, args)
                # office.finish_accepted, not just "was finish called": a
                # rejected finish (a required tool skipped) must give the
                # model another turn to see why, not end the engagement on
                # a warning it never gets to read.
                if cname == "finish" and office.finish_accepted:
                    report.finished = True
                    report.verdict = args.get("verdict", "")
                    report.summary = args.get("summary", "")
                if on_progress is not None:
                    try:
                        on_progress({
                            "kind": "tool_call",
                            "turn": turn, "tool": cname,
                            "tool_calls": len(report.tool_log),
                            "tool_log": list(report.tool_log),
                            "findings": len(office.findings),
                            "explained": len(office.explanations),
                            "latest_finding": (
                                {"severity": office.findings[-1].severity,
                                 "title": office.findings[-1].title}
                                if cname == "record_finding" and office.findings
                                else None),
                        })
                    except Exception:  # noqa: BLE001 — advisory, never load-bearing
                        pass
            messages.append({"role": "tool", "tool_call_id": cid,
                             "content": out})
        if report.finished:
            break

        # Early-finish gate: coverage updated after this turn's rulings. If the
        # model has explained enough by value, tell it once that it may finish
        # rather than re-reading the same residual for another 20 turns.
        cov = office.coverage or {}
        pct = cov.get("pct_of_gross_ruled") or 0
        if (not report.finished and pct >= COVERAGE_DONE
                and not cov_nudged and cov.get("open_items", 0) > 0):
            cov_nudged = True
            messages.append({"role": "user", "content":
                             f"You have explained {pct}% of the residual by "
                             "value. The remaining open items are a small "
                             "tail — if they are routine fees or a class you "
                             "already explained, call finish now with your "
                             "verdict and summary instead of re-reading them."})

    report.findings = office.findings
    report.explanations = list(office.explanations.values())
    _audit_report_explanations(report)
    report.plan = office.plan
    report.plan_response = office.plan_response
    report.questions = office.questions
    report.coverage = office.coverage or {}
    # Per-run precision metric — measurable so a change's effect can be seen.
    # counts: total findings, how many are UNVERIFIED (grounding failures), and
    # how much value the open tail still holds (small = the investigation
    # covered the material items).
    cov = report.coverage or {}
    findings = report.findings or []
    report.precision = {
        "findings": len(findings),
        "unverified_findings": sum(1 for f in findings if not f.grounded),
        "grounded_findings": sum(1 for f in findings if f.grounded),
        "open_items": cov.get("open_items", 0),
        "open_gross": cov.get("open_gross", "0"),
        "pct_of_gross_ruled": cov.get("pct_of_gross_ruled", 0),
    }
    # the final summary is held to the same standard as a finding
    report.unverified_summary_figures = sorted(
        {n for n in _material_figs(report.summary) if n not in office._emitted})
    if not report.finished and not report.error and not report.summary:
        report.error = f"turn budget ({max_turns}) exhausted before finish"
    return report


def _audit_report_explanations(report: "AccountantReport") -> None:
    """Phase-5 QA pass: one Jev call per EXPLAINED item, asking whether ITS
    OWN stated evidence actually supports ITS OWN conclusion -- auditing the
    reasoning already assembled (human/AI rulings and jev_auto ones alike),
    not re-classifying the transaction. Genuinely different from every
    earlier Jev call in this file, which score the pairing itself.

    Corroborated by a second, independent Jev call on the same question
    (audit_explanation_corroborated) -- live testing found a single call
    unreliable (63% "supported" on evidence that literally admitted "not
    independently investigated" at 41% confidence). Two calls landing in
    DIFFERENT trust tiers is itself flagged, not averaged away -- see that
    function's docstring.

    Advisory only, like every other Jev signal here -- flags go on the
    report for a human to weigh, nothing is rejected or changed. A no-op
    with no key configured; must never block a report being returned."""
    from . import jev as jev_mod
    if not jev_mod.jev_available():
        return
    for exp in report.explanations:
        if exp.get("status") != "EXPLAINED":
            continue
        result = jev_mod.audit_explanation_corroborated(
            exp.get("category", ""), exp.get("evidence", ""),
            exp.get("recommendation", ""))
        if result is None:
            continue
        if not result["agreement"] or jev_mod.needs_human_review(result["supported"]):
            report.qa_flags.append({
                "item_id": exp.get("item_id", ""),
                "category": exp.get("category", ""),
                "evidence": exp.get("evidence", ""),
                "supported": result["supported"],
                "agreement": result["agreement"],
                "first": result["first"], "second": result["second"],
            })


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
    if rep.precision:
        p = rep.precision
        L.append("  PRECISION: %(findings)d findings, %(grounded_findings)d "
                 "grounded, %(unverified_findings)d unverified, "
                 "%(open_items)d open items worth %(open_gross)s "
                 "(%(pct_of_gross_ruled)s%% of gross ruled)" % p)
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
            if not f.grounded and f.ungrounded_figures:
                L.append(f"         UNVERIFIED FIGURES: {', '.join(f.ungrounded_figures)}")
    if rep.qa_flags:
        L += ["", "-" * 72,
             f"QA PASS — {len(rep.qa_flags)} explanation(s) Jev thinks the "
             f"stated evidence does NOT clearly support (advisory, review before relying on)"]
        for q in rep.qa_flags:
            tag = (f"{q['supported']:.0%} supported" if q.get("agreement", True)
                  else f"Jev DISAGREED WITH ITSELF: {q['first']:.0%} vs {q['second']:.0%}")
            L.append(f"  [{tag}] {q['item_id']} ({q['category']}): {q['evidence']}")
    L += ["", "-" * 72,
          f"audit trail: {len(rep.tool_log)} tool calls over {rep.turns} turns"]
    for t in rep.tool_log:
        args = json.dumps(t["args"], default=str)
        L.append(f"  - {t['tool']}({args[:80]})")
    L.append("=" * 72)
    return "\n".join(L)

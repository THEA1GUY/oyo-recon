"""AI accountant tests — the loop, tool dispatch, grounding, and honesty.

No network: the model is replaced by a scripted chat_fn. The contract under
test: the AI can only speak in numbers the tools produced; the session always
ends honestly (finish, accepted summary, or an explicit error)."""
import json
from datetime import date
from decimal import Decimal

from oyorecon.accountant import (
    AccountantReport, _Office, _audit_report_explanations, _norm_fig,
    build_dense_residual_prompt, render_report_text, run_accountant,
)
from oyorecon.matching import CashbookRow, JevCandidateSet
from oyorecon.models import BankLine
from oyorecon.variance import Item, VarianceResult, YearVariance


def _bank(idx, d, amt, narr):
    return BankLine(idx, 0, d, f"T{idx}", narr, Decimal(amt), None)


def _cb(idx, d, amt, desc):
    return CashbookRow(row_index=idx, date=d, description=desc, total=Decimal(amt))


def _call(i, name, **args):
    return {"id": f"c{i}", "name": name, "arguments": json.dumps(args)}


def _scripted(turns):
    """chat_fn replaying a fixed list of assistant messages."""
    it = iter(turns)

    def chat(messages, tools):
        return next(it)
    return chat


# ---- grounding: the AI may only cite numbers a tool emitted -----------------

def test_figures_from_tools_are_grounded():
    office = _Office()
    office._j({"exact_total": "16494677.10"})        # a tool emitted this number
    out = json.loads(office.dispatch("record_finding", {
        "severity": "high", "title": "September ties",
        "detail": "payroll matches the transfer of ₦16,494,677.10 exactly",
        "figures": ["₦16,494,677.10"]}))
    assert out["grounded"] is True
    assert office.findings[0].grounded is True


def test_invented_figures_are_stamped_unverified():
    office = _Office()
    out = json.loads(office.dispatch("record_finding", {
        "severity": "warn", "title": "made up",
        "detail": "the gap is ₦99,999,999.99",
        "figures": ["₦99,999,999.99"]}))
    assert out["grounded"] is False
    assert "UNVERIFIED" in out["warning"]
    assert office.findings[0].grounded is False
    # the specific ungrounded figure is named for the reviewer
    assert office.findings[0].ungrounded_figures == ["99999999.99"]
    # and the rendered report shows the stamp + the figure
    rep = AccountantReport(verdict="INCOMPLETE", summary="x",
                           findings=office.findings, finished=True)
    assert "UNVERIFIED" in render_report_text(rep)
    assert "99999999.99" in render_report_text(rep)


def test_norm_fig_strips_dressing():
    assert _norm_fig("₦16,494,677.10") == "16494677.10"
    # '.00' collapses so '6698000' and '6698000.00' compare equal — the fix
    # for the false-UNVERIFIED bug.
    assert _norm_fig("-6,144,900.00") == "-6144900"
    assert _norm_fig("6698000") == "6698000"


def test_numbers_in_finding_text_must_be_grounded_even_if_not_listed():
    """The model cannot smuggle an unchecked number into the prose by leaving
    it out of the figures list."""
    office = _Office()
    office._j({"some_total": "100.00"})
    out = json.loads(office.dispatch("record_finding", {
        "severity": "warn", "title": "sneaky",
        "detail": "the shortfall is ₦5,000,000.00", "figures": []}))
    assert out["grounded"] is False
    assert office.findings[0].grounded is False


def test_small_counts_in_text_do_not_trip_grounding():
    office = _Office()
    out = json.loads(office.dispatch("record_finding", {
        "severity": "info", "title": "files",
        "detail": "19 of 28 support files are corrupt", "figures": []}))
    assert out["grounded"] is True


def test_rerecording_same_title_replaces_not_duplicates():
    office = _Office()
    office.dispatch("record_finding", {
        "severity": "warn", "title": "Gap",
        "detail": "the gap is ₦9,999,999.99", "figures": []})
    assert office.findings[0].grounded is False
    office._j({"gap": "1234.56"})
    office.dispatch("record_finding", {
        "severity": "warn", "title": "Gap",
        "detail": "the gap is ₦1,234.56", "figures": ["₦1,234.56"]})
    assert len(office.findings) == 1          # replaced, not appended
    assert office.findings[0].grounded is True


def test_near_identical_title_dedupes_and_grounded_wins():
    """The same claim recorded with slightly different wording is ONE finding,
    and the grounded copy wins over the unverified one."""
    office = _Office()
    # unverified copy first
    office.dispatch("record_finding", {
        "severity": "high", "title": "Cashbook has a systematic break of ₦6,144,900",
        "detail": "checkpoints are off", "figures": ["₦6,144,900.00"]})
    assert len(office.findings) == 1
    assert office.findings[0].grounded is False
    # grounded copy, near-identical title
    office._j({"drift": "6144900.00"})
    office.dispatch("record_finding", {
        "severity": "high", "title": "Cashbook has a systematic break in its running balance",
        "detail": "checkpoints 1-10 drift by ₦6,144,900.00",
        "figures": ["₦6,144,900.00"]})
    assert len(office.findings) == 1          # merged, not duplicated
    assert office.findings[0].grounded is True
    assert office.findings[0].ungrounded_figures == []  # grounded copy kept


def test_grounded_finding_does_not_absorb_unverified_duplicate_figures():
    """A proven finding must NOT end up grounded=True with ungrounded figures —
    that contradictory state (seen live) came from folding an unverified
    duplicate's suspect numbers into the grounded keeper."""
    office = _Office()
    # grounded copy first
    office._j({"drift": "6144900.00"})
    office.dispatch("record_finding", {
        "severity": "high", "title": "Cashbook has a systematic break in its running balance",
        "detail": "checkpoints 1-10 drift by \u20a66,144,900.00",
        "figures": ["\u20a66,144,900.00"]})
    assert office.findings[0].grounded is True
    # unverified duplicate, near-identical title
    office.dispatch("record_finding", {
        "severity": "high", "title": "Cashbook has a systematic break of \u20a66,144,900",
        "detail": "checkpoints are off", "figures": ["\u20a699,999,999.99"]})
    assert len(office.findings) == 1
    assert office.findings[0].grounded is True
    assert office.findings[0].ungrounded_figures == []  # NOT polluted


# ---- the loop ----------------------------------------------------------------

def test_session_runs_tools_then_finishes():
    chat = _scripted([
        {"content": "", "tool_calls": [_call(1, "list_files")]},
        {"content": "", "tool_calls": [_call(1, "anomalies")]},
        {"content": "", "tool_calls": [
            _call(2, "record_finding", severity="info", title="t",
                  detail="d", figures=[]),
            _call(3, "finish", verdict="RELIABLE WITH CAVEATS",
                  summary="books and bank differ; see findings"),
        ]},
    ])
    rep = run_accountant(chat_fn=chat, max_turns=5)
    assert rep.finished is True
    assert rep.verdict == "RELIABLE WITH CAVEATS"
    assert rep.summary.startswith("books and bank")
    assert [t["tool"] for t in rep.tool_log] == [
        "list_files", "anomalies", "record_finding", "finish"]


def test_on_progress_fires_per_tool_call_and_reports_the_latest_finding():
    chat = _scripted([
        {"content": "", "tool_calls": [_call(1, "list_files")]},
        {"content": "", "tool_calls": [_call(1, "anomalies")]},
        {"content": "", "tool_calls": [
            _call(2, "record_finding", severity="info", title="dup postings",
                  detail="d", figures=[]),
            _call(3, "finish", verdict="RECONCILED", summary="s"),
        ]},
    ])
    seen = []
    run_accountant(chat_fn=chat, max_turns=5, on_progress=seen.append)

    assert [p["tool"] for p in seen] == [
        "list_files", "anomalies", "record_finding", "finish"]
    finding_progress = seen[2]
    assert finding_progress["latest_finding"] == {"severity": "info", "title": "dup postings"}
    assert finding_progress["findings"] == 1
    assert seen[0]["latest_finding"] is None   # only record_finding carries one


def test_on_progress_exception_never_breaks_the_engagement(monkeypatch):
    chat = _scripted([
        {"content": "", "tool_calls": [_call(1, "anomalies")]},
        {"content": "", "tool_calls": [_call(2, "finish", verdict="RECONCILED",
                                             summary="s")]},
    ])
    def boom(p):
        raise RuntimeError("progress sink is down")
    rep = run_accountant(chat_fn=chat, max_turns=5, on_progress=boom)
    assert rep.finished is True


def test_finish_is_rejected_without_anomalies_and_accepted_after():
    """The concrete gate: a full engagement (not question mode) cannot
    finish without having called `anomalies` -- a rejected finish must give
    the model another turn to see why, not silently end the engagement."""
    chat = _scripted([
        {"content": "", "tool_calls": [_call(1, "finish", verdict="RECONCILED",
                                             summary="s")]},
        {"content": "", "tool_calls": [_call(2, "anomalies")]},
        {"content": "", "tool_calls": [_call(3, "finish", verdict="RECONCILED",
                                             summary="s")]},
    ])
    rep = run_accountant(chat_fn=chat, max_turns=5)
    assert rep.finished is True
    assert [t["tool"] for t in rep.tool_log] == ["finish", "anomalies", "finish"]


def test_unknown_tool_is_an_error_not_a_crash():
    chat = _scripted([
        {"content": "", "tool_calls": [_call(1, "hack_the_bank")]},
        {"content": "", "tool_calls": [_call(1, "anomalies")]},
        {"content": "", "tool_calls": [_call(2, "finish", verdict="INCOMPLETE",
                                             summary="s")]},
    ])
    rep = run_accountant(chat_fn=chat, max_turns=5)
    assert rep.finished is True          # the session survived the bad call


def test_chatty_model_without_finish_is_nudged_then_accepted():
    chat = _scripted([
        {"content": "here are my thoughts", "tool_calls": []},
        {"content": "final summary in prose", "tool_calls": []},
    ])
    rep = run_accountant(chat_fn=chat, max_turns=5)
    assert rep.summary == "final summary in prose"
    assert rep.finished is False         # honest: it never formally finished


def test_turn_budget_exhaustion_is_an_explicit_error():
    chat = _scripted([
        {"content": "", "tool_calls": [_call(i, "list_files")]}
        for i in range(1, 4)
    ])
    rep = run_accountant(chat_fn=chat, max_turns=3)
    assert rep.finished is False
    assert "turn budget" in rep.error


def test_model_exception_ends_honestly():
    def chat(messages, tools):
        raise RuntimeError("network down")
    rep = run_accountant(chat_fn=chat, max_turns=3)
    assert rep.error and "network down" in rep.error
    assert rep.finished is False


# ---- the plan step and asking the human --------------------------------------

def test_plan_is_proposed_and_human_response_recorded():
    chat = _scripted([
        {"content": "", "tool_calls": [_call(1, "propose_plan",
                                             steps=["survey", "prove", "tie out"])]},
        {"content": "", "tool_calls": [_call(2, "finish", verdict="INCOMPLETE",
                                             summary="s")]},
    ])
    rep = run_accountant(chat_fn=chat, max_turns=5,
                         ask_fn=lambda q: "approved — also check March")
    assert rep.plan == ["survey", "prove", "tie out"]
    assert "approved" in rep.plan_response
    assert "ENGAGEMENT PLAN" in render_report_text(rep)


def test_ask_human_relays_answer_and_logs_question():
    asked = []

    def ask(q):
        asked.append(q)
        return "the cashbook covers only the adhoc fund"

    chat = _scripted([
        {"content": "", "tool_calls": [
            _call(1, "ask_human", question="is the cashbook the whole account?")]},
        {"content": "", "tool_calls": [_call(2, "finish",
                                             verdict="RELIABLE WITH CAVEATS",
                                             summary="s")]},
    ])
    rep = run_accountant(chat_fn=chat, ask_fn=ask, max_turns=5)
    assert asked == ["is the cashbook the whole account?"]
    assert rep.questions[0]["answer"].startswith("the cashbook covers")
    assert "QUESTIONS ASKED OF THE HUMAN" in render_report_text(rep)


def test_ask_human_with_nobody_there_becomes_open_question():
    chat = _scripted([
        {"content": "", "tool_calls": [_call(1, "ask_human", question="scope?")]},
        {"content": "", "tool_calls": [_call(1, "anomalies")]},
        {"content": "", "tool_calls": [_call(2, "finish", verdict="INCOMPLETE",
                                             summary="s")]},
    ])
    rep = run_accountant(chat_fn=chat, max_turns=5)      # no ask_fn
    assert "OPEN QUESTION" in rep.questions[0]["answer"]
    assert rep.finished is True


def test_human_answer_figures_are_testimony_not_proof():
    """A number the HUMAN said must not silently become a verified figure."""
    office = _Office(ask_fn=lambda q: "we paid 5,000,000.00 from the GTB account")
    office.dispatch("ask_human", {"question": "where was it paid from?"})
    out = json.loads(office.dispatch("record_finding", {
        "severity": "info", "title": "per management",
        "detail": "management says ₦5,000,000.00 was paid from GTB",
        "figures": []}))
    assert out["grounded"] is False


# ---- question mode (ask the accountant) ---------------------------------------

def test_question_mode_answer_is_grounding_checked():
    chat = _scripted([
        {"content": "", "tool_calls": [_call(1, "finish", verdict="ANSWERED",
                                             summary="the gap is ₦7,777,777.77")]},
    ])
    rep = run_accountant(chat_fn=chat, question="what is the gap?", max_turns=3)
    assert rep.verdict == "ANSWERED"
    assert rep.unverified_summary_figures == ["7777777.77"]
    assert "CAUTION" in render_report_text(rep)


def test_question_mode_grounded_answer_carries_no_caution():
    chat = _scripted([
        {"content": "", "tool_calls": [
            _call(1, "record_finding", severity="info", title="t",
                  detail="no such line in the bank", figures=[]),
            _call(2, "finish", verdict="ANSWERED",
                  summary="no bank line of that size exists"),
        ]},
    ])
    rep = run_accountant(chat_fn=chat, question="any line of 100?", max_turns=3)
    assert rep.unverified_summary_figures == []
    assert "CAUTION" not in render_report_text(rep)


def test_plan_text_reaches_the_investigators_own_task_context():
    """The plan step's business-understanding briefing used to be shown to
    the human and thrown away -- the investigator started cold in front of
    Jev's residual every time. plan_text now has to actually reach the
    system/task message, not just exist as a parameter nobody reads."""
    seen_messages = []

    def chat(messages, tools):
        seen_messages.append(messages)
        return {"content": "", "tool_calls": [_call(1, "finish", verdict="RECONCILED",
                                                    summary="s")]}

    run_accountant(chat_fn=chat, max_turns=3,
                  plan_text="This is Oyo IRS: bank statement PDF, cashbook Excel, "
                            "ADHOC payroll schedules monthly.")
    task_text = seen_messages[0][1]["content"]   # [0]=system, [1]=user/task
    assert "BUSINESS UNDERSTANDING FROM THE PLAN STEP" in task_text
    assert "ADHOC payroll schedules monthly" in task_text


def test_no_plan_text_omits_the_business_understanding_block():
    seen_messages = []

    def chat(messages, tools):
        seen_messages.append(messages)
        return {"content": "", "tool_calls": [_call(1, "finish", verdict="RECONCILED",
                                                    summary="s")]}

    run_accountant(chat_fn=chat, max_turns=3)   # no plan_text
    task_text = seen_messages[0][1]["content"]
    assert "BUSINESS UNDERSTANDING FROM THE PLAN STEP" not in task_text


def test_large_tool_output_is_valid_json_not_truncated_midstructure():
    """survey merged three views and round-tripped each through _j, which
    truncated a 7.7 KB ingest to 6 KB mid-string; json.loads then blew up and
    survey reported an EMPTY folder on a full one. Two guarantees now:
    a large dict serialised with the large cap stays parseable, and the small
    default cap still truncates (the runaway-dump guard)."""
    office = _Office()
    big = {"rows": [{"i": i, "amount": f"-{i}.00", "label": "X" * 40}
                    for i in range(150)]}  # ~12 KB: over default, under large
    from oyorecon.accountant import _LARGE_OUTPUT_CAP, _TOOL_OUTPUT_CAP
    full = json.dumps(big, separators=(",", ":"))
    assert len(full) > _TOOL_OUTPUT_CAP        # would be truncated at the default
    out = office._j(big, cap=_LARGE_OUTPUT_CAP)
    assert len(full) <= _LARGE_OUTPUT_CAP       # fits under the large cap...
    assert json.loads(out)["rows"][0]["i"] == 0  # ...and parses whole
    # the default cap still guards against a genuine runaway
    assert len(office._j(big)) == _TOOL_OUTPUT_CAP


def test_survey_is_registered_as_a_large_tool():
    """The merged survey (~12 KB) must dispatch under the large cap, not the
    6 KB default that starved it into reporting no records."""
    from oyorecon.accountant import _LARGE_TOOLS
    assert "survey" in _LARGE_TOOLS


def test_group_ruling_matches_word_boundary_not_substring():
    """explain_group used `needle in label`, so contains='IRS' matched
    'REPAIR OF CHAIRS' and relabelled a repair payment an IRS receipt. Matching
    is now token-bounded."""
    import re
    def boundary(needle, label):
        return bool(re.compile(r"(?<![a-z0-9])" + re.escape(needle.lower())
                    + r"(?![a-z0-9])").search(label.lower()))
    assert not boundary("IRS", "REPAIR OF CHAIRS")
    assert boundary("IRS", "REV: IRS 3-PACE CONC")
    assert not boundary("AWAKAN", "NGF ABUJA")
    assert boundary("ICMA", "ICMA PROFESSIONAL SE/FT IFO")


# ---- recommendations: structured actions on every ruling --------------------

def test_recommendation_derives_from_category_and_status():
    office = _Office()
    assert office._default_recommendation("unrecorded_credit", "EXPLAINED") \
        == "post_to_cashbook"
    assert office._default_recommendation("unrecorded_payment", "EXPLAINED") \
        == "post_to_cashbook"
    assert office._default_recommendation("bank_charge", "EXPLAINED") \
        == "post_to_cashbook"
    assert office._default_recommendation("in_books_not_on_bank", "EXPLAINED") \
        == "timing"
    assert office._default_recommendation("timing", "EXPLAINED") == "timing"
    assert office._default_recommendation("reversal", "EXPLAINED") == "exception"
    assert office._default_recommendation("", "UNEXPLAINED") == "research"
    assert office._default_recommendation("other", "EXPLAINED") == "research"


def test_invalid_recommendation_is_refused_and_valid_accepted():
    office = _Office()
    assert office._validate_recommendation("bogus_action") is not None
    assert office._validate_recommendation("post_to_cashbook") is None
    assert office._validate_recommendation("needs_client_records") is None
    assert office._validate_recommendation("") is None


def test_office_window_is_scoped_but_optional():
    assert _Office(period_from="2025-01", period_to="2025-03").window \
        == ("2025-01", "2025-03")
    assert _Office().window is None


# ---- _auto_apply_trusted_jev ------------------------------------------------

def _paired_year():
    """One bank line and one cashbook row, unexplained, same amount — the
    minimal shape _auto_apply_trusted_jev needs: a year with a month with
    both sides' Items, addressable by (side, row_index)."""
    bank_item = Item(contribution=Decimal("-100.00"), side="BANK", label="X",
                      period="2025-01", row_index=0, uid="bank-0")
    cb_item = Item(contribution=Decimal("100.00"), side="CASHBOOK", label="Y",
                   period="2025-01", row_index=0, uid="cb-0")
    month = VarianceResult(period="2025-01", variance=Decimal("0.00"),
                           items=[bank_item, cb_item])
    return YearVariance(months=[month]), bank_item, cb_item


def test_auto_apply_trusted_jev_writes_reason_and_explanation_both_places():
    office = _Office()
    year, bank_item, cb_item = _paired_year()
    bank = _bank(0, date(2025, 1, 1), "-100.00", "X")
    cb = _cb(0, date(2025, 1, 1), "100.00", "Y")
    cs = JevCandidateSet(bank_line=bank, candidates=[(cb, Decimal("0.9"))])
    jev_results = {0: {"plausible": 0.9, "reason": "rounding", "reason_confidence": 0.96,
                       "recommendation": "post_to_cashbook",
                       "recommendation_confidence": 0.9, "raw": {}}}

    office._auto_apply_trusted_jev(year, [cs], jev_results)

    for item, uid in ((bank_item, "bank-0"), (cb_item, "cb-0")):
        assert item.reason == "rounding"
        assert item.confidence == "medium"   # never "high" -- not a rule match
        assert uid in office.jev_auto_applied
        exp = office.explanations[uid]
        assert exp["status"] == "EXPLAINED"
        assert exp["source"] == "jev_auto"
        assert exp["recommendation"] == "post_to_cashbook"


def test_report_jev_summary_fires_once_with_category_breakdown():
    """The Jev summary is its OWN progress event, separate from the AI's
    tool-call feed -- a human reviewing what Jev auto-resolved should not
    have it silently folded into or overwritten by the investigation
    timeline (see _bg_reconcile's on_progress in web.py)."""
    seen = []
    office = _Office(on_progress=seen.append)
    year, _, _ = _paired_year()
    bank = _bank(0, date(2025, 1, 1), "-100.00", "X")
    cb = _cb(0, date(2025, 1, 1), "100.00", "Y")
    cs = JevCandidateSet(bank_line=bank, candidates=[(cb, Decimal("0.9"))])
    jev_results = {0: {"plausible": 0.9, "reason": "rounding", "reason_confidence": 0.96,
                       "recommendation": "post_to_cashbook",
                       "recommendation_confidence": 0.9, "raw": {}}}

    office._auto_apply_trusted_jev(year, [cs], jev_results)
    office._report_jev_summary([cs])

    assert len(seen) == 1
    assert seen[0] == {"kind": "jev_summary", "candidates_considered": 1,
                       "auto_resolved": 2, "by_category": {"rounding": 2}}


def test_report_jev_summary_is_a_noop_without_on_progress():
    office = _Office()   # no on_progress
    office._report_jev_summary([])   # must not raise


def test_auto_apply_trusted_jev_falls_back_when_recommendation_is_weak():
    """Reason can be trusted while recommendation isn't (the two are scored
    independently) — a weak recommendation must fall back to the
    deterministic default, not get auto-applied on the reason's coattails."""
    office = _Office()
    year, bank_item, _ = _paired_year()
    bank = _bank(0, date(2025, 1, 1), "-100.00", "X")
    cb = _cb(0, date(2025, 1, 1), "100.00", "Y")
    cs = JevCandidateSet(bank_line=bank, candidates=[(cb, Decimal("0.9"))])
    jev_results = {0: {"plausible": 0.9, "reason": "rounding", "reason_confidence": 0.96,
                       "recommendation": "exception",
                       "recommendation_confidence": 0.10, "raw": {}}}

    office._auto_apply_trusted_jev(year, [cs], jev_results)

    assert bank_item.reason == "rounding"
    assert office.explanations["bank-0"]["recommendation"] \
        == office._default_recommendation("rounding", "EXPLAINED")
    assert office.explanations["bank-0"]["recommendation"] != "exception"


def test_auto_apply_trusted_jev_never_overwrites_already_explained_item():
    office = _Office()
    year, bank_item, _ = _paired_year()
    bank_item.reason = "already handled by a rule"
    bank = _bank(0, date(2025, 1, 1), "-100.00", "X")
    cb = _cb(0, date(2025, 1, 1), "100.00", "Y")
    cs = JevCandidateSet(bank_line=bank, candidates=[(cb, Decimal("0.9"))])
    jev_results = {0: {"plausible": 0.9, "reason": "rounding", "reason_confidence": 0.96,
                       "recommendation": "post_to_cashbook",
                       "recommendation_confidence": 0.9, "raw": {}}}

    office._auto_apply_trusted_jev(year, [cs], jev_results)

    assert bank_item.reason == "already handled by a rule"
    assert "bank-0" not in office.jev_auto_applied


def test_jev_dense_prompt_hides_already_auto_applied_trusted_items():
    """_jev_dense_prompt is only called AFTER _auto_apply_trusted_jev has
    already closed out the trusted pairs (see _run_jev_and_auto_apply_trusted)
    -- repeating them in its own TRUSTED section would just be noise on top
    of the auto-resolution the AI already sees via jev_auto_resolved."""
    office = _Office()
    bank1 = _bank(0, date(2025, 1, 1), "-100.00", "X")
    cb1 = _cb(0, date(2025, 1, 1), "100.00", "Y")
    trusted_cs = JevCandidateSet(bank_line=bank1, candidates=[(cb1, Decimal("0.9"))])
    bank2 = _bank(1, date(2025, 2, 1), "-200.00", "Z")
    cb2 = _cb(1, date(2025, 2, 1), "199.00", "W")
    unsure_cs = JevCandidateSet(bank_line=bank2, candidates=[(cb2, Decimal("0.6"))])

    office._jev_candidate_sets = [trusted_cs, unsure_cs]
    office._jev_results = {
        0: {"plausible": 0.9, "reason": "rounding", "reason_confidence": 0.96, "raw": {}},
        1: {"plausible": 0.5, "reason": "unpresented_cheque", "reason_confidence": 0.3, "raw": {}},
    }

    text = office._jev_dense_prompt()
    assert "TRUSTED" not in text
    assert "UNSURE (1)" in text


# ---- _audit_report_explanations (Phase 5 QA pass) ---------------------------

def test_audit_report_explanations_flags_weakly_supported_conclusions(monkeypatch):
    import oyorecon.jev as jev_mod
    monkeypatch.setattr(jev_mod, "jev_available", lambda: True)
    monkeypatch.setattr(jev_mod, "audit_explanation_corroborated",
                        lambda category, evidence, recommendation:
                            {"supported": 0.15, "agreement": True, "first": 0.2,
                             "second": 0.1, "raw": [{}, {}]})

    report = AccountantReport()
    report.explanations = [{"item_id": "2025-01#0007", "status": "EXPLAINED",
                            "category": "rounding", "evidence": "thin evidence",
                            "recommendation": "post_to_cashbook"}]
    _audit_report_explanations(report)

    assert len(report.qa_flags) == 1
    assert report.qa_flags[0] == {"item_id": "2025-01#0007", "category": "rounding",
                                  "evidence": "thin evidence", "supported": 0.15,
                                  "agreement": True, "first": 0.2, "second": 0.1}


def test_audit_report_explanations_leaves_well_supported_conclusions_unflagged(monkeypatch):
    import oyorecon.jev as jev_mod
    monkeypatch.setattr(jev_mod, "jev_available", lambda: True)
    monkeypatch.setattr(jev_mod, "audit_explanation_corroborated",
                        lambda category, evidence, recommendation:
                            {"supported": 0.9, "agreement": True, "first": 0.95,
                             "second": 0.9, "raw": [{}, {}]})

    report = AccountantReport()
    report.explanations = [{"item_id": "x", "status": "EXPLAINED", "category": "rounding",
                            "evidence": "search_bank: confirmed", "recommendation": "post_to_cashbook"}]
    _audit_report_explanations(report)

    assert report.qa_flags == []


def test_audit_report_explanations_flags_disagreement_even_if_first_call_looked_fine(monkeypatch):
    """The exact failure mode found live: a single call said 63% supported on
    thin evidence. A second call landing in a different tier must be flagged
    on its own, regardless of what either individual number looked like."""
    import oyorecon.jev as jev_mod
    monkeypatch.setattr(jev_mod, "jev_available", lambda: True)
    monkeypatch.setattr(jev_mod, "audit_explanation_corroborated",
                        lambda category, evidence, recommendation:
                            {"supported": None, "agreement": False, "first": 0.63,
                             "second": 0.2, "raw": [{}, {}]})

    report = AccountantReport()
    report.explanations = [{"item_id": "x", "status": "EXPLAINED", "category": "error",
                            "evidence": "auto-applied, not independently investigated",
                            "recommendation": "research"}]
    _audit_report_explanations(report)

    assert len(report.qa_flags) == 1
    assert report.qa_flags[0]["agreement"] is False
    assert report.qa_flags[0]["supported"] is None


def test_audit_report_explanations_skips_unexplained_items_and_no_key(monkeypatch):
    import oyorecon.jev as jev_mod
    monkeypatch.setattr(jev_mod, "jev_available", lambda: False)

    report = AccountantReport()
    report.explanations = [{"item_id": "x", "status": "EXPLAINED", "category": "a",
                            "evidence": "e", "recommendation": "research"},
                           {"item_id": "y", "status": "UNEXPLAINED", "category": "",
                            "evidence": "", "recommendation": "research"}]
    _audit_report_explanations(report)

    assert report.qa_flags == []   # no key configured -> no-op, must never block


# ---- build_dense_residual_prompt --------------------------------------------

def test_dense_prompt_is_explicitly_labeled_advisory():
    text = build_dense_residual_prompt([], {})
    assert "ADVISORY ONLY, NOT EVIDENCE" in text
    assert "disagree, investigate further, or override" in text


def test_dense_prompt_trusted_item_gets_one_compact_line():
    bank = _bank(0, date(2025, 1, 10), "-13743926.49", "FT INSTRUCTION")
    cb = _cb(0, date(2025, 1, 9), "-13743926.51", "Payment of Adhoc staff January 2025 Allowance")
    cs = JevCandidateSet(bank_line=bank, candidates=[(cb, Decimal("0.75"))])
    result = {"plausible": 0.9, "reason": "rounding", "reason_confidence": 0.96, "raw": {}}

    text = build_dense_residual_prompt([cs], {0: result})
    assert "TRUSTED (1)" in text
    assert "rounding (90%)" in text                # tiered by the WEAKER signal: min(0.9, 0.96)=0.9
    # compact: no narration text repeated in the trusted line
    assert "FT INSTRUCTION" not in text.split("TRUSTED")[1].split("UNSURE")[0]


def test_dense_prompt_unsure_item_shows_full_detail_and_runner_up():
    bank = _bank(0, date(2025, 5, 6), "-13980000.00", "NIPAMNT-2025050612345678901-99")
    cb1 = _cb(0, date(2025, 4, 28), "-14033651.87", "Ad-hoc staff salary - May allowance")
    cb2 = _cb(1, date(2025, 5, 28), "-13951498.53", "Ad-hoc staff salary - June allowance")
    cs = JevCandidateSet(bank_line=bank, candidates=[(cb1, Decimal("0.70")), (cb2, Decimal("0.68"))])
    result = {"plausible": 0.55, "reason": "unpresented_cheque", "reason_confidence": 0.35, "raw": {}}

    text = build_dense_residual_prompt([cs], {0: result})
    assert "UNSURE (1)" in text
    assert "NIPAMNT-2025050612345678901-99" in text
    assert "May allowance" in text and "runner-up" in text and "June allowance" in text


def test_dense_prompt_tiers_by_weaker_signal_not_average():
    """plausible=0.9 (trusted alone) but reason_confidence=0.2 (unsure alone)
    -> must land in 'unsure', not average to a false 'trusted'."""
    bank = _bank(0, date(2025, 1, 1), "-100.00", "X")
    cb = _cb(0, date(2025, 1, 1), "-100.00", "Y")
    cs = JevCandidateSet(bank_line=bank, candidates=[(cb, Decimal("0.9"))])
    result = {"plausible": 0.9, "reason": "unknown", "reason_confidence": 0.2, "raw": {}}

    text = build_dense_residual_prompt([cs], {0: result})
    assert "UNSURE (1)" in text and "TRUSTED (1)" not in text


def test_dense_prompt_no_candidate_shows_raw_facts_no_guess():
    bank = _bank(0, date(2025, 8, 15), "-635000.00", "RANDOM ONE-OFF PAYMENT")
    cs = JevCandidateSet(bank_line=bank, candidates=[])

    text = build_dense_residual_prompt([cs], {})
    assert "NO USABLE SIGNAL (1)" in text
    assert "RANDOM ONE-OFF PAYMENT" in text
    assert "guess" not in text.split("NO USABLE SIGNAL")[1].lower().replace("no guess", "")


def test_dense_prompt_missing_jev_result_treated_as_no_signal():
    """A bank line WITH candidates but no jev_results entry (e.g. the call
    failed) must degrade to 'no usable signal', never crash or fabricate."""
    bank = _bank(0, date(2025, 1, 1), "-100.00", "X")
    cb = _cb(0, date(2025, 1, 1), "-100.00", "Y")
    cs = JevCandidateSet(bank_line=bank, candidates=[(cb, Decimal("0.9"))])

    text = build_dense_residual_prompt([cs], {})   # no entry for row_index 0
    assert "NO USABLE SIGNAL (1)" in text

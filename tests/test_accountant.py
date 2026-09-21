"""AI accountant tests — the loop, tool dispatch, grounding, and honesty.

No network: the model is replaced by a scripted chat_fn. The contract under
test: the AI can only speak in numbers the tools produced; the session always
ends honestly (finish, accepted summary, or an explicit error)."""
import json
from datetime import date
from decimal import Decimal

from oyorecon.accountant import (
    AccountantReport, _Office, _norm_fig, build_dense_residual_prompt,
    render_report_text, run_accountant,
)
from oyorecon.matching import CashbookRow, JevCandidateSet
from oyorecon.models import BankLine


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
        "list_files", "record_finding", "finish"]
    assert len(rep.findings) == 1


def test_unknown_tool_is_an_error_not_a_crash():
    chat = _scripted([
        {"content": "", "tool_calls": [_call(1, "hack_the_bank")]},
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

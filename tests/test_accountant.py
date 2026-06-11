"""AI accountant tests — the loop, tool dispatch, grounding, and honesty.

No network: the model is replaced by a scripted chat_fn. The contract under
test: the AI can only speak in numbers the tools produced; the session always
ends honestly (finish, accepted summary, or an explicit error)."""
import json

from oyorecon.accountant import (
    AccountantReport, _Office, _norm_fig, render_report_text, run_accountant,
)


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
    # and the rendered report shows the stamp
    rep = AccountantReport(verdict="INCOMPLETE", summary="x",
                           findings=office.findings, finished=True)
    assert "UNVERIFIED" in render_report_text(rep)


def test_norm_fig_strips_dressing():
    assert _norm_fig("₦16,494,677.10") == "16494677.10"
    assert _norm_fig("-6,144,900.00") == "-6144900.00"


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

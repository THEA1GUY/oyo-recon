"""Web screen smoke tests — the page renders and the workflow gate holds.

These don't touch real data or the network: service calls are monkeypatched so
we test the SCREEN (routing, gating, what it shows), not the engine (covered by
the other suites).
"""
from fastapi.testclient import TestClient

from oyorecon import service, web


def _client():
    return TestClient(web.app)


def test_home_renders(monkeypatch):
    monkeypatch.setattr(service, "list_inputs", lambda: {
        "statement_file": "STATEMENT.pdf", "statement_present": True,
        "cashbook_present": True, "cashbook_file": "CASHBOOK.xlsx",
        "adhoc_files": ["ADHOC JANUARY WAGES.xlsx"], "unknown_files": []})
    monkeypatch.setattr(service, "plan_status",
                        lambda: {"exists": False, "approved": False, "plan_id": None})
    r = _client().get("/")
    assert r.status_code == 200
    assert "OYO Recon" in r.text
    assert "Step 1" in r.text and "Step 4" in r.text
    assert "STATEMENT.pdf" in r.text


def test_reconcile_refused_without_approval(monkeypatch):
    monkeypatch.setattr(service, "run_reconcile",
                        lambda: {"ok": False, "error": "No approved plan."})
    monkeypatch.setattr(service, "list_inputs", lambda: {
        "statement_file": "S.pdf", "statement_present": True,
        "cashbook_present": True, "cashbook_file": "C.xlsx",
        "adhoc_files": [], "unknown_files": []})
    monkeypatch.setattr(service, "plan_status",
                        lambda: {"exists": True, "approved": False, "plan_id": 1})
    c = _client()
    # follow the redirect back to home; the refusal should be shown
    c.post("/reconcile", follow_redirects=False)
    r = c.get("/")
    assert "No approved plan." in r.text


def test_plan_then_approve_flow(monkeypatch):
    state = {"approved": False}
    monkeypatch.setattr(service, "make_plan",
                        lambda with_ai=True: {"plan_id": 7, "text": "PLAN BODY",
                                              "approved": False})

    def _approve():
        state["approved"] = True
        return {"plan_id": 7, "approved": True}
    monkeypatch.setattr(service, "approve_plan", _approve)
    monkeypatch.setattr(service, "list_inputs", lambda: {
        "statement_file": "S.pdf", "statement_present": True,
        "cashbook_present": True, "cashbook_file": "C.xlsx",
        "adhoc_files": [], "unknown_files": []})
    monkeypatch.setattr(service, "plan_status",
                        lambda: {"exists": True, "approved": state["approved"],
                                 "plan_id": 7})
    c = _client()
    c.post("/plan", follow_redirects=False)
    r = c.get("/")
    assert "PLAN BODY" in r.text                 # the draft plan is shown
    c.post("/approve", follow_redirects=False)
    r = c.get("/")
    assert "APPROVED" in r.text                  # gate flipped


def _patch_home(monkeypatch):
    monkeypatch.setattr(service, "list_inputs", lambda: {
        "statement_file": "S.pdf", "statement_present": True,
        "cashbook_present": True, "cashbook_file": "C.xlsx",
        "adhoc_files": [], "unknown_files": []})
    monkeypatch.setattr(service, "plan_status",
                        lambda: {"exists": False, "approved": False,
                                 "plan_id": None})


def test_ask_the_accountant_shows_checked_answer(monkeypatch):
    from oyorecon import accountant
    rep = accountant.AccountantReport(
        verdict="ANSWERED", summary="the closing gap is ₦30,590,523.20",
        finished=True,
        tool_log=[{"tool": "reconciliation_statement", "args": {}}])
    monkeypatch.setattr(accountant, "run_accountant",
                        lambda question=None, **kw: rep)
    _patch_home(monkeypatch)
    c = _client()
    c.post("/ask", data={"question": "what is the gap?"},
           follow_redirects=False)
    r = c.get("/")
    assert "what is the gap?" in r.text
    assert "30,590,523.20" in r.text
    assert "Careful" not in r.text               # everything was tool-proven
    assert "reconciliation_statement" in r.text  # the audit trail is shown


def test_ask_answer_with_unproven_figure_is_flagged(monkeypatch):
    from oyorecon import accountant
    rep = accountant.AccountantReport(
        verdict="ANSWERED", summary="the gap is ₦7,777,777.77", finished=True,
        unverified_summary_figures=["7777777.77"])
    monkeypatch.setattr(accountant, "run_accountant",
                        lambda question=None, **kw: rep)
    _patch_home(monkeypatch)
    c = _client()
    c.post("/ask", data={"question": "gap?"}, follow_redirects=False)
    r = c.get("/")
    assert "Careful" in r.text and "7777777.77" in r.text

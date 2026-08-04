"""Web app tests — the JSON API the frontend talks to, and the static shell.

These don't touch real data or the network: service calls are monkeypatched so
we test the API contract (what the screen consumes), not the engine (covered
by the other suites).
"""
import dataclasses
import json

from fastapi.testclient import TestClient

from oyorecon import service, storage, web


def _client():
    return TestClient(web.app)


def _tmp_output(monkeypatch, tmp_path):
    monkeypatch.setattr(web, "settings",
                        dataclasses.replace(web.settings, output_dir=tmp_path))
    # storage.py holds its OWN reference to the settings singleton
    # (`from .config import settings`), so patching web.settings never
    # touched it — every test using this fixture was writing real
    # ruling_decision / run / plan rows into production's oyorecon.db.
    # Confirmed live: a test's payload ("-100.00", period 2025-03) turned up
    # in the real database, timestamped to the exact second the suite ran.
    monkeypatch.setattr(storage, "settings",
                        dataclasses.replace(storage.settings,
                                            db_path=tmp_path / "test.db"))


def _patch_state(monkeypatch, plan=None):
    monkeypatch.setattr(service, "list_inputs", lambda: {
        "statement_file": "S.pdf", "statement_present": True,
        "cashbook_present": True, "cashbook_file": "C.xlsx",
        "adhoc_files": [], "unknown_files": []})
    monkeypatch.setattr(service, "plan_status",
                        lambda: plan or {"exists": False, "approved": False,
                                         "plan_id": None})


# ---- the shell and static assets ---------------------------------------------

def test_home_serves_the_app_shell():
    r = _client().get("/")
    assert r.status_code == 200
    # The front door is the conversation now; assert on what must always be
    # there (the product name and its scripts), not on a passing headline.
    assert "Luxeron" in r.text
    assert "/static/app.js" in r.text and "/static/chat.js" in r.text


def test_static_assets_are_served_locally():
    c = _client()
    assert "Chart" in c.get("/static/chart.js").text[:4000]
    assert ":root" in c.get("/static/app.css").text[:2000]
    assert "OYO Recon" in c.get("/static/app.js").text[:2000]


def test_unknown_static_name_is_not_served():
    r = _client().get("/static/secrets.txt", follow_redirects=False)
    assert r.status_code == 303          # bounced home, nothing leaked


# ---- /api/state ----------------------------------------------------------------

def test_state_reports_inputs_and_plan(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    _patch_state(monkeypatch,
                 plan={"exists": True, "approved": False, "plan_id": 7})
    out = _client().get("/api/state").json()
    assert out["inputs"]["statement_present"] is True
    assert out["plan"]["exists"] is True and out["plan"]["approved"] is False
    assert out["reconcile"] is None          # nothing cached yet
    assert out["report_ready"] is False


def test_state_serves_cached_reconcile_after_restart(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    _patch_state(monkeypatch)
    (tmp_path / "_last_reconcile.json").write_text(
        json.dumps({"ok": True, "run_id": 5}), encoding="utf-8")
    out = _client().get("/api/state").json()
    assert out["reconcile"]["run_id"] == 5


# ---- the workflow gate ----------------------------------------------------------

def _wait_bg(client, tries=100):
    """Poll the ticket until the background run settles."""
    import time
    for _ in range(tries):
        st = client.get("/api/reconcile/status").json()
        if st["state"] != "running":
            return st
        time.sleep(0.05)
    raise AssertionError("background reconcile never settled")


def _reset_bg():
    from oyorecon import web as w
    with w._BG_LOCK:
        w._BG.update(state="idle", error=None, started_at=None,
                     finished_at=None, window=None)


def test_reconcile_refusal_passes_through_and_is_not_cached(monkeypatch, tmp_path):
    # The run is a background job now: POST starts it, the ticket carries the
    # refusal. A refusal must surface on the ticket and never be cached as a
    # result — a refused run that looks like a completed one is the exact
    # failure the refusal exists to prevent.
    _tmp_output(monkeypatch, tmp_path)
    _reset_bg()
    monkeypatch.setattr(service, "run_reconcile",
                        lambda **kw: {"ok": False, "error": "No approved plan."})
    c = _client()
    start = c.post("/api/reconcile").json()
    assert start["ok"] is True and start["started"] is True
    st = _wait_bg(c)
    assert st["state"] == "refused" and "No approved plan" in st["error"]
    assert not (tmp_path / "_last_reconcile.json").exists()


def test_reconcile_success_is_returned_and_cached(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    _reset_bg()
    fake = {"ok": True, "run_id": 9, "matches": 61, "exceptions": 12,
            "salary_lines": [], "salary_months": [], "exceptions_by_kind": {},
            "tieout": {"closing_difference": "30590523.20", "consistent": True,
                       "months_to_review": 12, "months": []},
            "top": [], "report_path": "x.xlsx", "partition_holds": True}
    monkeypatch.setattr(service, "run_reconcile", lambda **kw: fake)
    c = _client()
    start = c.post("/api/reconcile").json()
    assert start["ok"] is True and start["started"] is True
    st = _wait_bg(c)
    assert st["state"] == "done" and st["error"] is None
    cached = json.loads((tmp_path / "_last_reconcile.json").read_text())
    assert cached["tieout"]["closing_difference"] == "30590523.20"


def test_reconcile_rejects_a_second_concurrent_run(monkeypatch, tmp_path):
    # One shared SQLite, one operator: two engagements at once would
    # double-spend on the same books, so the second POST is refused.
    import threading
    _tmp_output(monkeypatch, tmp_path)
    _reset_bg()
    release = threading.Event()

    def slow_run(**kw):
        release.wait(timeout=5)
        return {"ok": False, "error": "stopped by test"}

    monkeypatch.setattr(service, "run_reconcile", slow_run)
    c = _client()
    assert c.post("/api/reconcile").json()["started"] is True
    second = c.post("/api/reconcile").json()
    assert second["ok"] is False and "already running" in second["error"]
    release.set()
    _wait_bg(c)


def test_plan_text_is_persisted_for_the_screen(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    monkeypatch.setattr(service, "make_plan",
                        lambda with_ai=True, feedback=None, **kw: {
                            "plan_id": 7, "text": "PLAN BODY",
                            "approved": False})
    out = _client().post("/api/plan").json()
    assert out["ok"] is True and out["text"] == "PLAN BODY"
    assert (tmp_path / "_last_plan.txt").read_text(encoding="utf-8") == "PLAN BODY"


def test_plan_reply_reaches_the_builder(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    seen = {}

    def fake_make_plan(with_ai=True, feedback=None, **kw):
        seen["feedback"] = feedback
        return {"plan_id": 8, "text": "REVISED DRAFT", "approved": False}
    monkeypatch.setattr(service, "make_plan", fake_make_plan)
    out = _client().post("/api/plan",
                         json={"feedback": "focus on March"}).json()
    assert out["ok"] is True and out["text"] == "REVISED DRAFT"
    assert seen["feedback"] == "focus on March"


def test_approve_without_plan_is_an_error(monkeypatch):
    monkeypatch.setattr(service, "approve_plan",
                        lambda: {"plan_id": None, "approved": False})
    out = _client().post("/api/approve").json()
    assert out["ok"] is False and "No plan" in out["error"]


# ---- the password gate -----------------------------------------------------------

def test_no_password_means_open_local_use(monkeypatch):
    monkeypatch.delenv("OYORECON_PASSWORD", raising=False)
    assert _client().get("/", follow_redirects=False).status_code == 200


def test_no_password_refuses_anything_arriving_over_a_network(monkeypatch):
    """Unset password is tolerated on this machine and NOWHERE else.

    The gate used to be documented as mandatory for a hosted deploy but was not
    enforced, so a .env that lost one line would have served real bank records
    to the internet. A forwarding header means the request came through a proxy,
    which is precisely the deployment that must never be treated as trusted.
    """
    monkeypatch.delenv("OYORECON_PASSWORD", raising=False)
    r = _client().get("/", headers={"X-Forwarded-For": "203.0.113.9"},
                      follow_redirects=False)
    assert r.status_code == 503
    assert "OYORECON_PASSWORD" in r.json()["error"]


def test_password_locks_pages_and_api(monkeypatch):
    monkeypatch.setenv("OYORECON_PASSWORD", "s3cret")
    c = _client()
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert c.get("/api/state").status_code == 401
    assert c.get("/login").status_code == 200          # the door itself is open
    # static assets stay public (no data in them)
    assert c.get("/static/app.css").status_code == 200


def test_wrong_password_rejected_right_password_grants_session(monkeypatch):
    monkeypatch.setenv("OYORECON_PASSWORD", "s3cret")
    _patch_state(monkeypatch)
    c = _client()
    assert c.post("/login", data={"password": "nope"}).status_code == 401
    r = c.post("/login", data={"password": "s3cret"}, follow_redirects=False)
    assert r.status_code == 303
    # the session cookie now opens everything
    assert c.get("/", follow_redirects=False).status_code == 200
    assert c.get("/api/state").status_code == 200


# ---- backup / restore (survive ephemeral hosting) ---------------------------------

def test_backup_zip_roundtrip(monkeypatch, tmp_path):
    from oyorecon import backup
    monkeypatch.setattr(backup, "settings", dataclasses.replace(
        web.settings, db_path=tmp_path / "a" / "oyorecon.db",
        data_dir=tmp_path / "a" / "data", output_dir=tmp_path / "a" / "output"))
    (tmp_path / "a" / "data").mkdir(parents=True)
    (tmp_path / "a" / "output").mkdir(parents=True)
    (tmp_path / "a" / "oyorecon.db").write_bytes(b"DBDATA")
    (tmp_path / "a" / "data" / "CASHBOOK.xlsx").write_bytes(b"XLSX")
    (tmp_path / "a" / "output" / "_last_reconcile.json").write_text('{"ok":true}')
    blob = backup.make_zip()

    # restore onto a second, empty machine
    monkeypatch.setattr(backup, "settings", dataclasses.replace(
        web.settings, db_path=tmp_path / "b" / "oyorecon.db",
        data_dir=tmp_path / "b" / "data", output_dir=tmp_path / "b" / "output"))
    n = backup.apply_zip(blob)
    assert n == 3
    assert (tmp_path / "b" / "oyorecon.db").read_bytes() == b"DBDATA"
    assert (tmp_path / "b" / "data" / "CASHBOOK.xlsx").read_bytes() == b"XLSX"


def test_backup_is_off_without_supabase_env(monkeypatch):
    from oyorecon import backup
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    assert backup.available() is False
    assert backup.backup_now() is False        # no-op, no crash, no network


# ---- the run archive ------------------------------------------------------------

def test_runs_archive_lists_and_serves_past_results(monkeypatch):
    monkeypatch.setattr(service, "list_runs", lambda: [
        {"id": 15, "created_at": "2026-06-12 11:00:00", "label": "reconcile",
         "status": "reconciled", "has_result": 1},
        {"id": 14, "created_at": "2026-06-12 10:00:00", "label": "reconcile",
         "status": "reconciled", "has_result": 0}])
    monkeypatch.setattr(service, "get_run_result",
                        lambda rid: {"ok": True, "run_id": rid} if rid == 15 else None)
    c = _client()
    runs = c.get("/api/runs").json()["runs"]
    assert [r["id"] for r in runs] == [15, 14]
    assert c.get("/api/runs/15").json()["run_id"] == 15
    out = c.get("/api/runs/14").json()
    assert out["ok"] is False and "no stored result" in out["error"]


def test_run_result_roundtrip_through_sqlite(tmp_path):
    from oyorecon import storage
    conn = storage.connect(tmp_path / "t.db")
    rid = storage.create_run(conn, label="reconcile")
    storage.save_run_result(conn, rid, json.dumps({"ok": True, "run_id": rid}))
    runs = storage.list_runs(conn)
    assert runs[0]["id"] == rid and runs[0]["has_result"]
    assert json.loads(storage.get_run_result(conn, rid))["ok"] is True
    assert storage.get_run_result(conn, rid + 99) is None


# ---- /api/remove ---------------------------------------------------------------

def test_remove_deletes_a_data_file(monkeypatch, tmp_path):
    monkeypatch.setattr(web, "settings",
                        dataclasses.replace(web.settings, data_dir=tmp_path))
    f = tmp_path / "CASHBOOK.xlsx"
    f.write_text("x")
    out = _client().post("/api/remove", json={"name": "CASHBOOK.xlsx"}).json()
    assert out["ok"] is True
    assert not f.exists()


def test_remove_rejects_paths_outside_the_data_folder(monkeypatch, tmp_path):
    monkeypatch.setattr(web, "settings",
                        dataclasses.replace(web.settings, data_dir=tmp_path))
    secret = tmp_path.parent / "secret.txt"
    secret.write_text("x")
    out = _client().post("/api/remove", json={"name": "../secret.txt"}).json()
    assert out["ok"] is False
    assert secret.exists()                  # path tricks change nothing


# ---- /api/ask -------------------------------------------------------------------

def test_ask_returns_checked_answer_with_trail(monkeypatch):
    from oyorecon import accountant
    rep = accountant.AccountantReport(
        verdict="ANSWERED", summary="the closing gap is ₦30,590,523.20",
        finished=True,
        tool_log=[{"tool": "reconciliation_statement", "args": {}}])
    monkeypatch.setattr(accountant, "run_accountant",
                        lambda question=None, **kw: rep)
    out = _client().post("/api/ask", json={"question": "gap?"}).json()
    assert out["ok"] is True
    assert "30,590,523.20" in out["answer"]
    assert out["unverified"] == []                      # all figures proven
    assert out["trail"] == ["reconciliation_statement"]


def test_ask_flags_unproven_figures(monkeypatch):
    from oyorecon import accountant
    rep = accountant.AccountantReport(
        verdict="ANSWERED", summary="the gap is ₦7,777,777.77", finished=True,
        unverified_summary_figures=["7777777.77"])
    monkeypatch.setattr(accountant, "run_accountant",
                        lambda question=None, **kw: rep)
    out = _client().post("/api/ask", json={"question": "gap?"}).json()
    assert out["unverified"] == ["7777777.77"]


def test_ask_with_empty_question_is_rejected():
    out = _client().post("/api/ask", json={"question": "  "}).json()
    assert out["ok"] is False


def test_config_reports_effective_settings(monkeypatch):
    # No password -> the loopback testclient passes the gate, as in every other
    # test here. The point is the SHAPE: the config is reported, and the
    # password itself is never in it (only whether one is set).
    monkeypatch.delenv("OYORECON_PASSWORD", raising=False)
    out = _client().get("/api/config").json()
    # env-agnostic: assert the SHAPE, not the ambient password state. The
    # password value must never appear — only the boolean password_set.
    assert isinstance(out.get("password_set"), bool)
    assert not any("password" in k.lower() and k != "password_set" for k in out)
    assert "accountant_model" in out and "materiality_pct" in out
    assert "session_hours" in out


def test_ruling_accept_and_reject_contract(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    c = _client()
    item_id = "2025-03#0007"
    # reject requires a reason
    r = c.post("/api/ruling", json={"item_id": item_id, "period": "2025-03",
                                    "decision": "reject"}).json()
    assert r["ok"] is False and "why" in r["error"].lower()
    # accept needs no note
    r = c.post("/api/ruling", json={"item_id": item_id, "period": "2025-03",
                                    "decision": "accept"}).json()
    assert r["ok"] is True and r["decision"] == "accept"
    # bad decision refused
    r = c.post("/api/ruling", json={"item_id": item_id, "decision": "maybe"}).json()
    assert r["ok"] is False


def test_ruling_refuses_a_bare_amount_as_item_id(monkeypatch, tmp_path):
    """A stale client (or a bug) sending the amount where an item_id belongs
    used to be silently stored AS the item_id — "-100.00" landing in a column
    meant to hold "2025-03#0042", matching nothing and never being cleaned up.
    Confirmed live in production's own database before this fix. It must be
    refused, not miskeyed."""
    _tmp_output(monkeypatch, tmp_path)
    c = _client()
    r = c.post("/api/ruling", json={"item_id": "-100.00", "period": "2025-03",
                                    "decision": "accept"}).json()
    assert r["ok"] is False
    assert "valid item id" in r["error"].lower()

    r = c.post("/api/ruling", json={"amount": "-100.00", "period": "2025-03",
                                    "decision": "accept"}).json()
    assert r["ok"] is False   # `amount` alone is no longer accepted at all


def test_spa_client_routes_serve_the_shell():
    c = _client()
    for path in ("/settings", "/item/2025-01/-12064915.44"):
        resp = c.get(path)
        assert resp.status_code == 200
        assert "<div class=\"app\">" in resp.text


def test_login_next_only_accepts_same_origin_paths(monkeypatch):
    # The post-login redirect must never become an open redirect: an absolute
    # or protocol-relative URL is dropped in favour of "/".
    monkeypatch.setenv("OYORECON_PASSWORD", "pw")
    from oyorecon import web as w
    # a good relative path is echoed into the form
    html = w._login_html("/report")
    assert 'value="/report"' in html
    # an open-redirect attempt is neutralised
    for bad in ("//evil.com", "https://evil.com", "javascript:alert(1)"):
        assert f'value="{bad}"' not in w._login_html(bad)

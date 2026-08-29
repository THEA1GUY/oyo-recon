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
    # storage.py AND service.py hold their OWN references to the settings
    # singleton (`from .config import settings`), so patching web.settings
    # alone never touched them — tests were writing real rows into
    # production's oyorecon.db. Patch all three so every test is hermetic.
    monkeypatch.setattr(storage, "settings",
                        dataclasses.replace(storage.settings,
                                            db_path=tmp_path / "test.db"))
    monkeypatch.setattr(service, "settings",
                        dataclasses.replace(service.settings,
                                            db_path=tmp_path / "test.db",
                                            data_dir=tmp_path / "data",
                                            output_dir=tmp_path))
    # the session secret lives next to the app, not inside a test tmp dir
    import oyorecon.auth as auth_mod
    monkeypatch.setattr(auth_mod, "_SECRET_FILE", tmp_path / ".oyorecon_secret")


def _patch_state(monkeypatch, plan=None):
    monkeypatch.setattr(service, "list_inputs",
                        lambda user_id=None: {
                            "statement_file": "S.pdf", "statement_present": True,
                            "cashbook_present": True, "cashbook_file": "C.xlsx",
                            "adhoc_files": [], "unknown_files": []})
    monkeypatch.setattr(service, "plan_status",
                        lambda user_id=None: plan or {"exists": False,
                                                      "approved": False,
                                                      "plan_id": None})


# ---- the shell and static assets ---------------------------------------------

def test_home_serves_the_app_shell(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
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


def test_luxeron_css_is_served_with_tokens():
    """Phase 1: the new design system is on disk and the static route serves
    it. The CSS file must contain the design tokens (custom properties) and
    the shared primitives the multi-page redesign (Phase 4) will rely on."""
    r = _client().get("/static/luxeron.css")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/css")
    body = r.text
    # design tokens
    assert "--bg" in body and "--surface" in body and "--accent" in body
    # shared primitives every new page mounts
    for prim in (".topbar", ".card", ".phase-ticker", ".ruling",
                 ".btn", ".chip", ".banner", ".bubble", ".verdict"):
        assert prim in body, f"luxeron.css missing {prim}"


def test_unknown_static_name_is_not_served(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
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
        w._BG.clear()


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


def test_approve_without_plan_is_an_error(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    monkeypatch.setattr(service, "approve_plan",
                        lambda user_id=None: {"plan_id": None, "approved": False})
    out = _client().post("/api/approve").json()
    assert out["ok"] is False and "No plan" in out["error"]


# ---- the account gate -----------------------------------------------------------

def _add_user(tmp_path, username="admin", password="s3cret", role="admin"):
    from oyorecon import auth
    conn = storage.connect(tmp_path / "test.db")
    pass_hash, salt = auth.hash_password(password)
    return storage.create_user(conn, username, pass_hash, salt, role=role)


def _login(c, username="admin", password="s3cret"):
    return c.post("/login", data={"username": username, "password": password},
                  follow_redirects=False)


def test_no_accounts_means_open_local_use(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    monkeypatch.delenv("OYORECON_PASSWORD", raising=False)
    assert _client().get("/", follow_redirects=False).status_code == 200


def test_no_accounts_refuses_anything_arriving_over_a_network(monkeypatch, tmp_path):
    """No accounts is tolerated on this machine and NOWHERE else.

    A forwarding header means the request came through a proxy, which is
    precisely the deployment that must never be treated as trusted — with no
    user accounts on a remote box there is nobody to hold accountable, so
    remote access is refused outright.
    """
    _tmp_output(monkeypatch, tmp_path)
    monkeypatch.delenv("OYORECON_PASSWORD", raising=False)
    r = _client().get("/", headers={"X-Forwarded-For": "203.0.113.9"},
                      follow_redirects=False)
    assert r.status_code == 503
    assert "no user accounts" in r.json()["error"].lower()


def test_accounts_lock_pages_and_api(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    _add_user(tmp_path)
    c = _client()
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert c.get("/api/state").status_code == 401
    assert c.get("/login").status_code == 200          # the door itself is open
    # static assets stay public (no data in them)
    assert c.get("/static/app.css").status_code == 200


def test_wrong_password_rejected_right_password_grants_session(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    _patch_state(monkeypatch)
    _add_user(tmp_path)
    c = _client()
    assert _login(c, password="nope").status_code == 401
    r = _login(c, password="s3cret")
    assert r.status_code == 303
    # the session cookie now opens everything
    assert c.get("/", follow_redirects=False).status_code == 200
    assert c.get("/api/state").status_code == 200


def test_logout_clears_the_session(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    _add_user(tmp_path)
    c = _client()
    assert _login(c).status_code == 303
    assert c.get("/", follow_redirects=False).status_code == 200
    c.post("/logout", follow_redirects=False)
    assert c.get("/", follow_redirects=False).status_code == 303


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

def test_runs_archive_lists_and_serves_past_results(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    monkeypatch.setattr(service, "list_runs", lambda user_id=None: [
        {"id": 15, "created_at": "2026-06-12 11:00:00", "label": "reconcile",
         "status": "reconciled", "has_result": 1},
        {"id": 14, "created_at": "2026-06-12 10:00:00", "label": "reconcile",
         "status": "reconciled", "has_result": 0}])
    monkeypatch.setattr(service, "get_run_result",
                        lambda rid, user_id=None: {"ok": True, "run_id": rid}
                        if rid == 15 else None)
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
    _tmp_output(monkeypatch, tmp_path)
    data_dir = service.settings.data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    f = data_dir / "CASHBOOK.xlsx"
    f.write_text("x")
    out = _client().post("/api/remove", json={"name": "CASHBOOK.xlsx"}).json()
    assert out["ok"] is True
    assert not f.exists()


def test_remove_rejects_paths_outside_the_data_folder(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    data_dir = service.settings.data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    secret = data_dir.parent / "secret.txt"
    secret.write_text("x")
    out = _client().post("/api/remove", json={"name": "../secret.txt"}).json()
    assert out["ok"] is False
    assert secret.exists()                  # path tricks change nothing


# ---- /api/ask -------------------------------------------------------------------

def test_ask_returns_checked_answer_with_trail(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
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


def test_ask_flags_unproven_figures(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    from oyorecon import accountant
    rep = accountant.AccountantReport(
        verdict="ANSWERED", summary="the gap is ₦7,777,777.77", finished=True,
        unverified_summary_figures=["7777777.77"])
    monkeypatch.setattr(accountant, "run_accountant",
                        lambda question=None, **kw: rep)
    out = _client().post("/api/ask", json={"question": "gap?"}).json()
    assert out["unverified"] == ["7777777.77"]


def test_ask_with_empty_question_is_rejected(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    out = _client().post("/api/ask", json={"question": "  "}).json()
    assert out["ok"] is False


def test_config_reports_effective_settings(monkeypatch, tmp_path):
    # No accounts -> the loopback testclient passes the gate, as in every other
    # test here. The point is the SHAPE: the config is reported, and the
    # password itself is never in it (only whether one is set).
    _tmp_output(monkeypatch, tmp_path)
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


def test_spa_client_routes_serve_the_shell(monkeypatch, tmp_path):
    """The routes still handled by the old SPA render its shell.

    /settings left this list in Phase 4a of the redesign — it is now its own
    server-rendered page. The remaining SPA routes go one at a time as the
    other pages are ported, and this list shrinks with them.
    """
    _tmp_output(monkeypatch, tmp_path)
    c = _client()
    for path in ("/", "/report", "/month/2025-01", "/item/2025-01/-12064915.44"):
        resp = c.get(path)
        assert resp.status_code == 200
        assert "<div class=\"app\">" in resp.text


def test_settings_is_served_from_the_static_file(monkeypatch, tmp_path):
    """/settings is a real server-rendered page, not the SPA shell."""
    _tmp_output(monkeypatch, tmp_path)
    resp = _client().get("/settings")
    assert resp.status_code == 200
    assert "<div class=\"app\">" not in resp.text        # not the SPA shell
    assert "<title>Settings — Luxeron</title>" in resp.text
    assert 'src="/static/luxeron.js"' in resp.text


def test_static_pages_are_never_cached(monkeypatch, tmp_path):
    """A cached page pins the asset markers inside it, so the browser keeps
    running yesterday's JS against today's backend — which looks exactly like
    "the fix did not work"."""
    _tmp_output(monkeypatch, tmp_path)
    resp = _client().get("/settings")
    assert "no-store" in resp.headers.get("cache-control", "")


def test_a_missing_static_page_says_what_is_missing(monkeypatch, tmp_path):
    """A half-finished deploy must state the problem, not raise OSError."""
    _tmp_output(monkeypatch, tmp_path)
    monkeypatch.setattr(web, "_STATIC", tmp_path / "nowhere")
    resp = _client().get("/settings")
    assert resp.status_code == 500
    assert "settings" in resp.text
    assert "static/settings.html" in resp.text
    assert "Traceback" not in resp.text


def test_login_next_only_accepts_same_origin_paths(monkeypatch, tmp_path):
    # The post-login redirect must never become an open redirect: an absolute
    # or protocol-relative URL is dropped in favour of "/".
    _tmp_output(monkeypatch, tmp_path)
    from oyorecon import web as w
    # a good relative path is echoed into the form
    html = w._login_html("/report")
    assert 'value="/report"' in html
    # an open-redirect attempt is neutralised
    for bad in ("//evil.com", "https://evil.com", "javascript:alert(1)"):
        assert f'value="{bad}"' not in w._login_html(bad)


# ---- /api/models (the model picker) ------------------------------------------

def _tmp_runtime(monkeypatch, tmp_path):
    """Point the runtime model store at a temp file so the picker tests never
    write the real (gitignored) output/ and never hit the network."""
    import oyorecon.ai as ai_mod
    import oyorecon.config as cfg_mod
    f = tmp_path / "_ai_runtime.json"
    monkeypatch.setattr(cfg_mod, "AI_RUNTIME_FILE", f)
    # list_models hits the provider over the network — stub it with a catalog
    # so the GET contract is tested without a key or internet.
    monkeypatch.setattr(ai_mod, "list_models", lambda: {
        "ok": True, "provider": "openrouter",
        "models": [
            {"id": "openrouter/auto", "name": "OpenRouter Auto",
             "prompt_price": "0"},
            {"id": "anthropic/claude-sonnet-5", "name": "Claude Sonnet 5",
             "prompt_price": "3"},
            {"id": "openai/gpt-4o", "name": "GPT-4o", "prompt_price": "2.5"},
        ], "error": None})


def test_models_get_returns_catalog(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    _tmp_runtime(monkeypatch, tmp_path)
    out = _client().get("/api/models").json()
    assert out["ok"] is True and out["provider"] == "openrouter"
    ids = [m["id"] for m in out["models"]]
    assert "openrouter/auto" in ids and "anthropic/claude-sonnet-5" in ids
    assert all(isinstance(m.get("name"), str) for m in out["models"])


def test_models_get_degrades_without_key(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    _tmp_runtime(monkeypatch, tmp_path)
    from oyorecon import ai as ai_mod
    monkeypatch.setattr(ai_mod, "list_models", lambda: {
        "ok": False, "models": [], "provider": "openai",
        "error": "No API key set."})
    out = _client().get("/api/models").json()
    assert out["ok"] is False and out["models"] == []
    assert "No API key" in out["error"]


def test_models_post_saves_and_clears_pick(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    _tmp_runtime(monkeypatch, tmp_path)
    import oyorecon.config as cfg_mod
    c = _client()
    # save a pick
    r = c.post("/api/models", json={"role": "accountant",
                                    "model": "anthropic/claude-sonnet-5"}).json()
    assert r["ok"] is True
    assert cfg_mod.runtime_model("accountant") == "anthropic/claude-sonnet-5"
    # clearing with a blank model removes it
    r = c.post("/api/models", json={"role": "accountant", "model": ""}).json()
    assert r["ok"] is True
    assert cfg_mod.runtime_model("accountant") is None
    # bad roles are refused
    r = c.post("/api/models", json={"role": "not-a-role", "model": "x"}).json()
    assert r["ok"] is False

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

def test_home_serves_the_dashboard_on_a_local_install(monkeypatch, tmp_path):
    """Since Phase 4f "/" serves two pages. With no accounts on loopback — a
    developer or a single-user install — it is the dashboard, which is how "/"
    has always behaved locally. The marketing-page half is covered by
    test_root_is_public_and_shows_marketing_to_a_stranger."""
    _tmp_output(monkeypatch, tmp_path)
    r = _client().get("/")
    assert r.status_code == 200
    assert "Luxeron" in r.text
    assert "Reconciliation dashboard" in r.text
    assert "/static/luxeron.js" in r.text


def test_static_assets_are_served_locally():
    """Phase 5 deleted the SPA (app.js/app.css/chat.js/chat.css) and the only
    markup that loaded status.js or the bundled Chart.js. The redesign's two
    served assets are the design system and its client toolkit."""
    c = _client()
    assert ":root" in c.get("/static/luxeron.css").text[:2000]
    assert "Lux" in c.get("/static/luxeron.js").text[:2000]
    # the deleted assets are gone from the allowlist, so the route 303s home
    for gone in ("app.js", "app.css", "chat.js", "chat.css", "status.js",
                 "chart.js"):
        r = c.get(f"/static/{gone}", follow_redirects=False)
        assert r.status_code == 303, gone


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
    r = _client().get("/api/state")
    out = r.json()
    assert out["inputs"]["statement_present"] is True
    assert out["plan"]["exists"] is True and out["plan"]["approved"] is False
    assert out["reconcile"] is None          # nothing cached yet
    assert out["report_ready"] is False
    # never cached: a stale /api/state makes an approved plan look unapproved
    assert "no-store" in r.headers.get("cache-control", "")


def test_every_api_response_is_no_store(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    c = _client()
    for path in ("/api/state", "/api/config", "/api/runs"):
        assert "no-store" in c.get(path).headers.get("cache-control", ""), path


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
    # "/" became public in Phase 4f, and it must NOT have become an exception to
    # this rule: the marketing page is served only once the deployment has
    # accounts. A misconfigured remote box still refuses rather than answering.


def test_accounts_lock_pages_and_api(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    _add_user(tmp_path)
    c = _client()
    # "/" is public since Phase 4f: a stranger gets the marketing page, not a
    # bounce to the login form. Every other page still bounces.
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 200 and "/signup" in r.text
    for guarded in ("/report", "/runs", "/chat", "/settings"):
        g = c.get(guarded, follow_redirects=False)
        # Since Phase 4h the bounce carries where you were going, so signing in
        # returns you there instead of dumping you on the dashboard.
        assert g.status_code == 303
        assert g.headers["location"] == f"/login?next={guarded}", guarded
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
    assert "Reconciliation dashboard" in c.get("/").text
    c.post("/logout", follow_redirects=False)
    # "/" still answers (it is public), but the session is gone, so it is the
    # marketing page now and every guarded page bounces.
    assert "Reconciliation dashboard" not in c.get("/").text
    assert c.get("/settings", follow_redirects=False).status_code == 303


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


def _month(period, unexplained, status="REVIEW"):
    return {"period": period, "status": status,
            "unexplained_gross": unexplained, "bank_closing": "1000.00"}


def _stored_result(months, total, verdict="RECONCILED_WITH_EXCEPTIONS"):
    """An engine-shaped stored result, trimmed to what the archive reads."""
    periods = [m["period"] for m in months]
    return {"ok": True, "verdict": verdict, "monthly_results": months,
            "year_summary": {
                "period_from": periods[0] if periods else "",
                "period_to": periods[-1] if periods else "",
                "total_months": len(months),
                "months_that_tie": sum(1 for m in months
                                       if m["status"] == "RECONCILED"),
                "months_needing_review": sum(1 for m in months
                                             if m["status"] != "RECONCILED"),
                "total_variance": total, "residual_gross": total,
                "residual_items": len(months)}}


def _seed_run(conn, result, label="reconcile", user_id=None):
    rid = storage.create_run(conn, label=label, user_id=user_id)
    if result is not None:
        storage.save_run_result(conn, rid, json.dumps(result))
    return rid


def test_runs_list_carries_the_headline_figures(monkeypatch, tmp_path):
    """The register row alone cannot answer "which run still has money
    unaccounted for", which is the whole point of the history page."""
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    rid = _seed_run(conn, _stored_result(
        [_month("2026-01", "0.00", "RECONCILED"), _month("2026-02", "4500.00")],
        "4500.00"))
    bare = _seed_run(conn, None)          # a run that never finished

    runs = {r["id"]: r for r in _client().get("/api/runs").json()["runs"]}
    assert runs[rid]["total_variance"] == "4500.00"
    assert runs[rid]["months_total"] == 2
    assert runs[rid]["months_tie"] == 1 and runs[rid]["months_review"] == 1
    assert runs[rid]["period_from"] == "2026-01"
    # A run that produced no result and was never certified is an abandoned
    # draft — it is left out of the history so the page isn't flooded with
    # empty rows (one run is created the moment a plan build starts).
    assert bare not in runs


def test_run_result_roundtrip_through_sqlite(tmp_path):
    from oyorecon import storage
    conn = storage.connect(tmp_path / "t.db")
    rid = storage.create_run(conn, label="reconcile")
    storage.save_run_result(conn, rid, json.dumps({"ok": True, "run_id": rid}))
    runs = storage.list_runs(conn)
    assert runs[0]["id"] == rid and runs[0]["has_result"]
    assert json.loads(storage.get_run_result(conn, rid))["ok"] is True
    assert storage.get_run_result(conn, rid + 99) is None


# ---- comparing two runs ---------------------------------------------------------
# Runs are immutable versions, so "what changed between these two, and did it
# get better" is the question a reviewer actually has. The endpoint used to be a
# stub that always answered "temporarily unavailable".

def test_compare_reports_a_month_that_improved(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    a = _seed_run(conn, _stored_result([_month("2026-01", "9000.00")], "9000.00"))
    b = _seed_run(conn, _stored_result(
        [_month("2026-01", "1500.00")], "1500.00"))

    out = _client().get(f"/api/runs/{a}/compare/{b}").json()
    assert out["ok"] is True
    assert out["same_coverage"] is True
    assert out["totals"]["change"] == "improved"
    assert out["totals"]["delta"] == "-7500.00"
    assert out["months"][0]["period"] == "2026-01"
    assert out["months"][0]["change"] == "improved"
    assert out["months"][0]["delta"] == "-7500.00"
    assert "less unreconciled" in out["summary"]


def test_compare_judges_magnitude_not_sign(monkeypatch, tmp_path):
    """A residual moving from -50,000 to -10,000 improved. Comparing the signed
    numbers would call that "worsened" because -10000 > -50000."""
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    a = _seed_run(conn, _stored_result([_month("2026-01", "-50000.00")],
                                       "-50000.00"))
    b = _seed_run(conn, _stored_result([_month("2026-01", "-10000.00")],
                                       "-10000.00"))
    out = _client().get(f"/api/runs/{a}/compare/{b}").json()
    assert out["totals"]["change"] == "improved"
    assert out["months"][0]["change"] == "improved"


def test_compare_notices_a_month_crossing_a_status_rung(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    a = _seed_run(conn, _stored_result(
        [_month("2026-01", "300.00", "REVIEW")], "300.00"))
    b = _seed_run(conn, _stored_result(
        [_month("2026-01", "0.00", "RECONCILED")], "0.00"))
    out = _client().get(f"/api/runs/{a}/compare/{b}").json()
    m = out["months"][0]
    assert m["status_changed"] is True
    assert m["a_status"] == "REVIEW" and m["b_status"] == "RECONCILED"
    assert out["months_changed"] == 1
    assert "1 month changed status" in out["summary"]
    # The sentence carries no raw money figure: the drawer renders the delta
    # right below it, formatted. Two spellings of one number read as two.
    assert "300" not in out["summary"]


def test_compare_identical_runs_says_so(monkeypatch, tmp_path):
    """Reproducing a run exactly is a real, reassuring answer — not an empty
    table the reader has to interpret."""
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    same = _stored_result([_month("2026-01", "250.00")], "250.00")
    a = _seed_run(conn, same)
    b = _seed_run(conn, same)
    out = _client().get(f"/api/runs/{a}/compare/{b}").json()
    assert out["months_changed"] == 0
    assert "reproduced" in out["summary"]
    assert out["months"][0]["change"] == "unchanged"


def test_compare_flags_different_period_coverage(monkeypatch, tmp_path):
    """Two runs over different months have totals that are not comparable
    like-for-like. Saying which is bigger would be a false comparison."""
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    a = _seed_run(conn, _stored_result([_month("2026-01", "100.00")], "100.00"))
    b = _seed_run(conn, _stored_result(
        [_month("2026-01", "100.00"), _month("2026-02", "8000.00")],
        "8100.00"))
    out = _client().get(f"/api/runs/{a}/compare/{b}").json()
    assert out["same_coverage"] is False
    assert "not comparable like-for-like" in out["summary"]
    added = [m for m in out["months"] if m["period"] == "2026-02"][0]
    assert added["change"] == "added"
    assert added["a_status"] is None


def test_compare_refuses_a_run_with_no_stored_result(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    a = _seed_run(conn, _stored_result([_month("2026-01", "1.00")], "1.00"))
    bare = _seed_run(conn, None)
    out = _client().get(f"/api/runs/{a}/compare/{bare}").json()
    assert out["ok"] is False
    assert f"#{bare}" in out["error"]


def test_compare_refuses_a_run_against_itself(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    out = _client().get("/api/runs/7/compare/7").json()
    assert out["ok"] is False
    assert "two different runs" in out["error"]


def test_compare_does_not_reach_another_users_run(monkeypatch, tmp_path):
    """Comparison resolves each side through get_run_result, so it inherits the
    ownership rule. Otherwise it is a side door onto someone else's figures."""
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    u1 = storage.create_user(conn, "mine", "h", "s", role="member")
    u2 = storage.create_user(conn, "theirs", "h", "s", role="member")
    mine = _seed_run(conn, _stored_result([_month("2026-01", "1.00")], "1.00"),
                     user_id=u1)
    theirs = _seed_run(conn, _stored_result([_month("2026-01", "2.00")], "2.00"),
                       user_id=u2)
    out = service.compare_runs(mine, theirs, user_id=u1)
    assert out["ok"] is False
    assert f"#{theirs}" in out["error"]


def test_runs_page_is_server_rendered(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    resp = _client().get("/runs")
    assert resp.status_code == 200
    assert "<div class=\"app\">" not in resp.text
    assert "<title>Run history — Luxeron</title>" in resp.text
    assert "no-store" in resp.headers.get("cache-control", "")


# ---- provenance: the source rows behind an amount --------------------------------

def _bank_row(conn, run_id, period, amount, narration="TRF", row=1, page=1):
    conn.execute("""INSERT INTO bank_line
                    (run_id,row_index,page,date,period,tran_id,narration,amount,
                     running_balance,is_fee,is_reversal)
                    VALUES (?,?,?,?,?,?,?,?,?,0,0)""",
                 (run_id, row, page, period + "-14", period, "T" + str(row),
                  narration, amount, "999.00"))
    conn.commit()


def _cash_row(conn, run_id, period, amount, desc="Salary", row=1):
    conn.execute("""INSERT INTO cashbook_entry
                    (run_id,row_index,date,period,description,category,amount,
                     sheet_ref,row_total)
                    VALUES (?,?,?,?,?,?,?,?,?)""",
                 (run_id, row, period + "-14", period, desc, "payroll",
                  amount, "Sheet1!A" + str(row), amount))
    conn.commit()


def test_lines_at_amount_matches_regardless_of_sign(monkeypatch, tmp_path):
    """A residual's contribution and the line behind it routinely carry
    opposite signs — the bank shows money out as negative while the cashbook
    records the same payment positive. Matching signed strings would find
    nothing exactly when there is something to find."""
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    rid = _seed_run(conn, _stored_result([_month("2026-02", "681500.00")],
                                         "681500.00"))
    _bank_row(conn, rid, "2026-02", "-681500.00", narration="TRF TO VENDOR")
    _cash_row(conn, rid, "2026-02", "681500.00", desc="Vendor payment")

    out = _client().get(f"/api/runs/{rid}/lines?amount=681500.00").json()
    assert out["ok"] is True
    assert [b["narration"] for b in out["bank"]] == ["TRF TO VENDOR"]
    assert [c["description"] for c in out["cashbook"]] == ["Vendor payment"]
    # and the negative form of the same request finds the same rows
    same = _client().get(f"/api/runs/{rid}/lines?amount=-681500.00").json()
    assert len(same["bank"]) == 1 and len(same["cashbook"]) == 1


def test_lines_at_amount_can_be_narrowed_to_one_period(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    rid = _seed_run(conn, _stored_result([_month("2026-02", "500.00")], "500.00"))
    _bank_row(conn, rid, "2026-02", "500.00", narration="FEB", row=1)
    _bank_row(conn, rid, "2026-03", "500.00", narration="MAR", row=2)

    both = _client().get(f"/api/runs/{rid}/lines?amount=500").json()
    assert [b["narration"] for b in both["bank"]] == ["FEB", "MAR"]
    feb = _client().get(f"/api/runs/{rid}/lines?amount=500&period=2026-02").json()
    assert [b["narration"] for b in feb["bank"]] == ["FEB"]


def test_lines_at_amount_needs_an_amount(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    rid = _seed_run(conn, _stored_result([_month("2026-02", "1.00")], "1.00"))
    out = _client().get(f"/api/runs/{rid}/lines").json()
    assert out["ok"] is False and "amount is required" in out["error"]


def test_lines_at_amount_rejects_a_non_amount(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    rid = _seed_run(conn, _stored_result([_month("2026-02", "1.00")], "1.00"))
    out = _client().get(f"/api/runs/{rid}/lines?amount=not-money").json()
    assert out["ok"] is False and "not an amount" in out["error"]


def test_lines_at_amount_does_not_read_another_users_statement(monkeypatch,
                                                              tmp_path):
    """These are raw bank narrations. "Not yours" and "no such run" answer
    identically, so the reply cannot confirm that someone else's run exists."""
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    u1 = storage.create_user(conn, "a", "h", "s")
    u2 = storage.create_user(conn, "b", "h", "s")
    theirs = _seed_run(conn, _stored_result([_month("2026-02", "9.00")], "9.00"),
                       user_id=u2)
    _bank_row(conn, theirs, "2026-02", "9.00", narration="PRIVATE")

    out = service.lines_at_amount(theirs, "9.00", "", user_id=u1)
    assert out["ok"] is False and "PRIVATE" not in json.dumps(out)
    # Identical wording to a run that does not exist at all, so the reply never
    # confirms that someone else's run #N is real.
    absent = service.lines_at_amount(9999, "9.00", "", user_id=u1)
    assert out["error"] == f"No run #{theirs}."
    assert absent["error"] == "No run #9999."


def test_a_ruling_shows_up_on_an_item_the_ai_never_annotated(monkeypatch,
                                                            tmp_path):
    """/api/ruling accepts a verdict on any well-formed item_id, so every such
    verdict has to be visible when the run is read back.

    It used to be dropped for any item without a `status` — i.e. every item the
    investigation had not annotated. The reviewer's rejection was stored,
    silently ignored on read, and the residual never went back on the worklist.
    """
    _tmp_output(monkeypatch, tmp_path)
    item = {"item_id": "2026-02#0001", "category": "unrecorded_payment",
            "side": "BANK", "date": "2026-02-14", "description": "TRF OUT",
            "amount": "-681500.00",
            "root_cause": "no explanation yet — needs review",
            "action": "Investigate"}          # note: no "status" key
    month = {"period": "2026-02", "status": "REVIEW", "severity": "attention",
             "unexplained_gross": "681500.00", "materiality": "1000.00",
             "adds_up": True, "reconciling_items": [item]}
    result = {"ok": True, "verdict": "REVIEW", "monthly_results": [month],
              "year_summary": {"period_from": "2026-02", "period_to": "2026-02",
                               "total_months": 1, "months_that_tie": 0,
                               "months_needing_review": 1,
                               "total_variance": "681500.00",
                               "residual_gross": "681500.00"}}
    conn = storage.connect()
    rid = _seed_run(conn, result)

    c = _client()
    posted = c.post("/api/ruling", json={"item_id": "2026-02#0001",
                                        "period": "2026-02",
                                        "decision": "reject",
                                        "note": "voucher was produced"}).json()
    assert posted["ok"] is True

    back = c.get(f"/api/runs/{rid}").json()
    got = back["monthly_results"][0]["reconciling_items"][0]
    assert got["review"]["decision"] == "reject"
    assert got["review"]["note"] == "voucher was produced"
    assert got["status"] == "UNEXPLAINED"      # back on the worklist
    assert "voucher was produced" in got["action"]
    assert back["review"] == {"decided": 1, "accepted": 0, "rejected": 1}


def _signed_in_client(conn, username, display_name, role="member"):
    """A TestClient holding a real session cookie for a real user.

    Monkeypatching _current_user is not enough: the auth middleware runs first
    and refuses an /api/ request with no cookie the moment any account exists.
    """
    from oyorecon import auth as auth_mod
    pass_hash, salt = auth_mod.hash_password("pw12345678")
    storage.create_user(conn, username, pass_hash, salt, role=role,
                        display_name=display_name)
    c = _client()
    c.post("/login", data={"username": username, "password": "pw12345678"},
           follow_redirects=False)
    return c


# ---- workflow lifecycle: one run from upload to reconcile --------------------

def test_workflow_locks_files_after_a_plan_and_unlock_reopens(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    c = _signed_in_client(conn, "flo", "Flo")
    uid = storage.get_user_by_username(conn, "flo")["id"]

    # upload two files -> draft, files editable
    files = [("files", ("Bank Statement.pdf", b"%PDF", "application/pdf")),
             ("files", ("Cashbook.xlsx", b"PK", "application/octet-stream"))]
    assert c.post("/api/upload", files=files).json()["ok"]
    wf = c.get("/api/state").json()["workflow"]
    assert wf["stage"] == "draft" and wf["can_edit_files"] and wf["file_count"] == 2

    # a plan exists -> stage 'planned', files locked
    rid = storage.get_or_create_active_run(conn, uid, label="plan")
    storage.save_plan(conn, rid, "{}")
    wf = c.get("/api/state").json()["workflow"]
    assert wf["stage"] == "planned" and wf["can_edit_files"] is False

    # every file-mutating call is refused while locked
    for resp in (c.post("/api/upload", files=files),
                 c.post("/api/remove", json={"name": "Cashbook.xlsx"}),
                 c.post("/api/remove-all"),
                 c.post("/api/role", json={"name": "Cashbook.xlsx", "role": "cashbook"})):
        body = resp.json()
        assert body["ok"] is False and body.get("locked") is True
    assert (service.settings.data_dir / "flo" / "Cashbook.xlsx").exists()  # untouched

    # unlock -> plan dropped, back to draft, editable again
    out = c.post("/api/unlock").json()
    assert out["ok"] and out["workflow"]["stage"] == "draft"
    assert out["workflow"]["can_edit_files"] and out["workflow"]["has_plan"] is False
    assert c.post("/api/remove", json={"name": "Cashbook.xlsx"}).json()["ok"]


def test_new_run_archives_and_wipes_the_workspace(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    c = _signed_in_client(conn, "gab", "Gab")
    uid = storage.get_user_by_username(conn, "gab")["id"]

    c.post("/api/upload", files=[("files", ("Bank Statement.pdf", b"%PDF", "application/pdf"))])
    rid = storage.get_or_create_active_run(conn, uid, label="plan")
    pid = storage.save_plan(conn, rid, "{}")
    storage.approve_plan(conn, pid)

    out = c.post("/api/new-run").json()
    assert out["ok"] and out["archived_run"] == rid
    assert out["workflow"]["file_count"] == 0 and out["workflow"]["stage"] == "draft"
    assert out["workflow"]["has_plan"] is False and out["workflow"]["run_id"] is None
    assert list((service.settings.data_dir / "gab").glob("*")) == []
    status = conn.execute("SELECT status FROM runs WHERE id=?", (rid,)).fetchone()["status"]
    assert status == "archived"


def test_a_ruling_is_stamped_with_who_made_it(monkeypatch, tmp_path):
    """"The AI proposes, a person disposes" only means something if the trail
    names the person. Every ruling used to be recorded as the literal string
    "reviewer", so an auditor asking "who accepted this?" got no answer even
    though the session knew."""
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    c = _signed_in_client(conn, "tayo", "Tayo Adeleke", role="admin")
    r = c.post("/api/ruling", json={"item_id": "2026-02#0007",
                                   "period": "2026-02",
                                   "decision": "accept"}).json()
    assert r["ok"] is True
    uid = storage.get_user_by_username(conn, "tayo")["id"]
    assert storage.ruling_decisions(conn, uid)["2026-02#0007"]["decided_by"] \
        == "Tayo Adeleke"


def test_a_window_decision_cannot_claim_someone_elses_name(monkeypatch, tmp_path):
    """The name on a decision that changes a signed figure comes from the
    session. It used to be read straight out of the request body, so a caller
    could sign a drop ruling as anyone."""
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    c = _signed_in_client(conn, "ada", "Ada Nwosu")
    out = c.post("/api/window-decision",
                 json={"side": "cashbook", "period": "2024-08",
                       "decision": "drop", "reason": "misdated row",
                       "decided_by": "the auditor"}).json()
    assert out["ok"] is True
    uid = storage.get_user_by_username(conn, "ada")["id"]
    got = storage.window_decisions(conn, uid)
    assert got[("cashbook", "2024-08")]["decided_by"] == "Ada Nwosu"


def test_month_statement_is_server_rendered(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    resp = _client().get("/month/2026-02")
    assert resp.status_code == 200
    assert "<div class=\"app\">" not in resp.text
    assert "<title>Bank reconciliation statement — Luxeron</title>" in resp.text
    assert "no-store" in resp.headers.get("cache-control", "")


def test_the_statement_page_invents_no_signatories(monkeypatch, tmp_path):
    """The design mock printed three named signatories on the certification
    block of a document a real office signs. Nothing in this system knows who
    prepares or reviews a statement, so the names must be blank rules."""
    _tmp_output(monkeypatch, tmp_path)
    page = _client().get("/month/2026-02").text
    for invented in ("Adeyemi", "Ogundipo", "Ladipo", "Zenith Bank",
                     "1012····7890"):
        assert invented not in page, invented
    assert "Name: " in page              # a form to sign, not a forgery


def test_the_statement_page_does_no_money_arithmetic(monkeypatch, tmp_path):
    """Money is arithmetic on Decimals, server-side. The mock computed the
    adjusted balances in JavaScript with Number(), which both breaks that rule
    and lets the statement disagree with the workbook it reproduces."""
    _tmp_output(monkeypatch, tmp_path)
    page = _client().get("/month/2026-02").text
    script = page[page.index("<script src=\"/static/luxeron.js\">"):]
    for banned in ("parseFloat", "parseInt", "Number("):
        assert banned not in script, banned
    # it reads the engine's own adjusted figures instead
    assert "adjusted_bank_balance" in script
    assert "adjusted_cashbook_balance" in script
    assert "unaccounted_plug" in script


def test_the_statement_page_has_one_definition_of_open(monkeypatch, tmp_path):
    """The tab badge and the worklist table sit inches apart, so they must count
    the same thing. They briefly did not — the badge said 2 while the table
    beneath it listed 5 — because each had its own filter. Both now go through
    isOpen(), which mirrors recompute_month_metrics in service.py."""
    _tmp_output(monkeypatch, tmp_path)
    page = _client().get("/month/2026-02").text
    script = page[page.index("<script src=\"/static/luxeron.js\">"):]
    assert script.count("function isOpen(") == 1
    # nothing else may filter the item list for openness
    assert script.count("no explanation yet") == 1
    assert script.count(".filter(isOpen)") == 2      # badge and worklist


def test_recompute_month_metrics_needs_evidence_to_close_an_item():
    """A bare 'EXPLAINED' status with no evidence must not settle an item — a
    weak or interrupted investigator attaches those, and counting them as done
    flipped whole months to RECONCILED while the year header still listed the
    items as open."""
    from oyorecon.service import recompute_month_metrics
    m = {"materiality": "600000", "adds_up": True, "reconciling_items": [
        {"amount": "281000", "root_cause": "no explanation yet — needs it",
         "status": "EXPLAINED", "evidence": ""},                 # bare -> open
        {"amount": "149000", "root_cause": "no explanation yet — needs it",
         "status": "EXPLAINED", "evidence": "search_bank: real vendor payment"},
        {"amount": "77000", "root_cause": "no explanation yet — needs it",
         "status": "UNEXPLAINED", "evidence": ""},
    ]}
    recompute_month_metrics(m)
    assert m["unexplained_count"] == 2
    assert m["unexplained_gross"] == "358000.00"
    assert m["status"] == "REVIEW"


def test_item_page_is_server_rendered(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    resp = _client().get("/item/2026-02/-681500.00")
    assert resp.status_code == 200
    assert "<div class=\"app\">" not in resp.text
    assert "<title>Item investigation — Luxeron</title>" in resp.text
    assert "no-store" in resp.headers.get("cache-control", "")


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


def test_remove_all_clears_every_input_and_the_roles_sidecar(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    data_dir = service.settings.data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    for n in ("Bank Statement.pdf", "Cashbook.xlsx", "ADHOC JAN 2025 TO BANK.xlsx"):
        (data_dir / n).write_text("x")
    service.set_roles({"Cashbook.xlsx": "cashbook"})
    assert (data_dir / "_roles.json").exists()

    out = _client().post("/api/remove-all").json()
    assert out["ok"] is True and out["count"] == 3
    assert list(data_dir.glob("*")) == []          # roles sidecar gone too

    # a folder outside the data dir is untouched
    outside = data_dir.parent / "keep.txt"
    outside.write_text("x")
    _client().post("/api/remove-all")
    assert outside.exists()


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


def test_no_route_serves_the_old_spa_shell(monkeypatch, tmp_path):
    """Phase 5 deleted the SPA. `/report` was the last route on its shell; it
    is a redirect to the dashboard now, and nothing renders `<div class="app">`
    any more."""
    _tmp_output(monkeypatch, tmp_path)
    c = _client()
    r = c.get("/report", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    for path in ("/", "/report", "/chat", "/runs", "/settings"):
        assert "<div class=\"app\">" not in c.get(path).text, path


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


# ---- the new-run page (Phase 4e) ------------------------------------------------

def test_chat_page_is_server_rendered(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    resp = _client().get("/chat")
    assert resp.status_code == 200
    assert "<div class=\"app\">" not in resp.text
    assert "<title>Start a reconciliation — Luxeron</title>" in resp.text
    assert "no-store" in resp.headers.get("cache-control", "")


def test_the_new_run_page_invents_no_engagement_profile(monkeypatch, tmp_path):
    """The mock printed an entity type, an accounting basis and a three-name
    sign-off chain. None of those exist anywhere in this system, and the
    settings page already lists "accounting profile" as not built."""
    _tmp_output(monkeypatch, tmp_path)
    page = _client().get("/chat").text
    for invented in ("parastatal", "modified accrual", "Adeyemi", "Ogundipo",
                     "Ladipo"):
        assert invented not in page, invented


def test_every_ported_page_offers_the_same_nav(monkeypatch, tmp_path):
    """A reader who lands on any page must be able to reach the rest. Each page
    carries its own NAV array, so they drift silently unless something checks —
    /runs was missing from settings.html for a whole phase for exactly this
    reason."""
    _tmp_output(monkeypatch, tmp_path)
    c = _client()
    routes = ("/", "/chat", "/runs", "/settings", "/month/2026-02",
              "/item/2026-02/-1.00")
    for route in routes:
        page = c.get(route).text
        for href in ('href: "/"', 'href: "/runs"', 'href: "/settings"'):
            assert href in page, f"{route} nav is missing {href}"
        # "New run" carries the ?new=1 flag so it forces a fresh workspace
        # instead of dropping the reader onto whatever run is in progress.
        assert 'href: "/chat?new=1"' in page, f"{route} nav is missing New run"
        # "Report" left the nav in Phase 5 — the dashboard at "/" is the report
        assert 'href: "/report"' not in page, route


# ---- the / split: marketing for strangers, dashboard for a session -------------

def test_root_is_public_and_shows_marketing_to_a_stranger(monkeypatch, tmp_path):
    """Marketing must stay reachable without a session — this is a commercial
    product, and a login form is not an explanation of what it does."""
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    storage.create_user(conn, "someone", "h", "s")   # a hosted deployment
    resp = _client().get("/", follow_redirects=False)
    assert resp.status_code == 200                   # not a 303 to /login
    assert "Bank reconciliation" in resp.text
    assert "/signup" in resp.text
    # it must NOT be the application
    assert "/static/luxeron.js" not in resp.text


def test_root_shows_the_dashboard_to_a_signed_in_user(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    c = _signed_in_client(conn, "opsuser", "Ops User")
    page = c.get("/").text
    assert "Reconciliation dashboard" in page
    assert "/static/luxeron.js" in page


def test_root_keeps_the_local_no_accounts_case_on_the_dashboard(monkeypatch,
                                                               tmp_path):
    """A developer or single-user install on their own machine has always had
    the app at "/". Sending them to a sales page would be a regression."""
    _tmp_output(monkeypatch, tmp_path)
    page = _client().get("/").text                   # zero users, loopback
    assert "Reconciliation dashboard" in page


def test_the_public_allowlist_is_exact_not_a_prefix(monkeypatch, tmp_path):
    """Allowlisting "/" as a prefix would open every page beneath it."""
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    storage.create_user(conn, "gate", "h", "s")
    c = _client()
    for guarded in ("/settings", "/runs", "/chat", "/report"):
        assert c.get(guarded, follow_redirects=False).status_code == 303
    assert c.get("/api/state").status_code == 401


def test_the_marketing_page_carries_no_invented_client_details(monkeypatch,
                                                               tmp_path):
    """The mock's hero printed a fabricated run reference, a fabricated
    certifier and demo naira figures as if they were a real result."""
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    storage.create_user(conn, "x", "h", "s")
    page = _client().get("/").text
    for invented in ("Ladipo", "OCR/RCA", "Tadex", "42,611,480", "681,500",
                     "Certified by"):
        assert invented not in page, invented


# ---- the sign-in page (Phase 4h) -----------------------------------------------

def test_login_page_is_served_from_static_and_shares_the_palette(monkeypatch,
                                                                 tmp_path):
    """_LOGIN_HTML was a 150-line string literal in web.py with its own blue
    palette. It is a static file now, so the door and the room match."""
    _tmp_output(monkeypatch, tmp_path)
    r = _client().get("/login")
    assert r.status_code == 200
    assert "/static/luxeron.css" in r.text
    assert 'name="username"' in r.text and 'name="password"' in r.text
    assert 'action="/login"' in r.text
    from oyorecon import web as w
    assert not hasattr(w, "_LOGIN_HTML")      # the literal is gone


def test_login_page_offers_a_way_to_create_an_account(monkeypatch, tmp_path):
    """Sign-up shipped in Phase 3b with nothing linking to it."""
    _tmp_output(monkeypatch, tmp_path)
    assert '"/signup"' in _client().get("/login").text


def test_login_page_still_escapes_the_next_path(monkeypatch, tmp_path):
    """The substitution contract moved to a file; the escaping must not have
    been lost with it."""
    _tmp_output(monkeypatch, tmp_path)
    from oyorecon import web as w
    assert 'value="/report"' in w._login_html("/report")
    for bad in ("//evil.com", "https://evil.com", "javascript:alert(1)"):
        assert f'value="{bad}"' not in w._login_html(bad)
    # and a quote in the path cannot break out of the attribute
    assert '"><script>' not in w._login_html('/a"><script>alert(1)</script>')


def test_login_page_reports_itself_missing(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    from oyorecon import web as w
    monkeypatch.setattr(w, "_STATIC", tmp_path / "nowhere")
    body = w._login_html("")
    assert "static/login.html" in body
    assert "Traceback" not in body


def test_a_bounce_to_login_remembers_where_you_were(monkeypatch, tmp_path):
    """_login_html has always echoed `next` and the POST handler has always
    honoured it, but the middleware's redirect dropped it — so the whole
    mechanism was dead and a session expiring on /settings sent you to the
    dashboard afterwards instead of back to the page you were reading."""
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    from oyorecon import auth as auth_mod
    pass_hash, salt = auth_mod.hash_password("pw12345678")
    storage.create_user(conn, "back", pass_hash, salt)

    c = _client()
    r = c.get("/month/2026-02", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login?next=/month/2026-02"
    # the form carries it, and signing in returns there
    assert 'value="/month/2026-02"' in c.get("/login?next=/month/2026-02").text
    done = c.post("/login", data={"username": "back", "password": "pw12345678",
                                  "next": "/month/2026-02"},
                  follow_redirects=False)
    assert done.headers["location"] == "/month/2026-02"


def test_the_bounce_cannot_be_turned_into_an_open_redirect(monkeypatch, tmp_path):
    """The redirect is built from the request path, which FastAPI has already
    normalised, but the POST handler is the real gate and refuses anything that
    is not a same-origin relative path."""
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    from oyorecon import auth as auth_mod
    pass_hash, salt = auth_mod.hash_password("pw12345678")
    storage.create_user(conn, "gate2", pass_hash, salt)
    c = _client()
    for bad in ("//evil.com", "https://evil.com/x", "javascript:alert(1)"):
        r = c.post("/login", data={"username": "gate2",
                                   "password": "pw12345678", "next": bad},
                   follow_redirects=False)
        assert r.headers["location"] == "/", bad


def test_a_wrong_password_does_not_lose_where_you_were_going(monkeypatch,
                                                             tmp_path):
    """The re-rendered form used to drop `next`, so one typo undid the whole
    bounce: the second — correct — attempt landed on the dashboard instead of
    the page whose session had expired."""
    _tmp_output(monkeypatch, tmp_path)
    conn = storage.connect()
    from oyorecon import auth as auth_mod
    pass_hash, salt = auth_mod.hash_password("pw12345678")
    storage.create_user(conn, "typo", pass_hash, salt)

    c = _client()
    bad = c.post("/login", data={"username": "typo", "password": "wrong",
                                 "next": "/settings"}, follow_redirects=False)
    assert bad.status_code == 401
    assert "Wrong username or password" in bad.text
    assert 'value="/settings"' in bad.text          # still carried
    good = c.post("/login", data={"username": "typo", "password": "pw12345678",
                                  "next": "/settings"}, follow_redirects=False)
    assert good.headers["location"] == "/settings"


def test_the_rate_limit_page_keeps_the_next_path_too(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    from oyorecon import web as w
    monkeypatch.setattr(w, "_rate_limited", lambda _who: True)
    r = _client().post("/login", data={"username": "who", "password": "x",
                                       "next": "/runs"})
    assert r.status_code == 429
    assert "Too many attempts" in r.text
    assert 'value="/runs"' in r.text


# ---- /api/instructions (replaces the pre-run plan-and-approve gate) --------

def test_instructions_add_list_and_disable_round_trip(monkeypatch, tmp_path):
    """No Jev key in tests (conftest.py clears it) -- add() must still
    succeed, defaulting to investigation_note, never blocking on routing."""
    _tmp_output(monkeypatch, tmp_path)
    c = _client()

    added = c.post("/api/instructions",
                   json={"text": "The March statement is a corrected re-issue."})
    assert added.status_code == 200
    body = added.json()
    assert body["ok"] is True
    assert body["instruction"]["kind"] == "investigation_note"
    assert body["instruction"]["active"] is True
    iid = body["instruction"]["id"]

    listed = c.get("/api/instructions").json()["instructions"]
    assert len(listed) == 1 and listed[0]["id"] == iid

    disabled = c.post(f"/api/instructions/{iid}/disable")
    assert disabled.json()["ok"] is True
    listed2 = c.get("/api/instructions").json()["instructions"]
    assert listed2[0]["active"] is False

    enabled = c.post(f"/api/instructions/{iid}/enable")
    assert enabled.json()["ok"] is True
    assert c.get("/api/instructions").json()["instructions"][0]["active"] is True


def test_instructions_add_rejects_empty_text(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    r = _client().post("/api/instructions", json={"text": "   "})
    assert r.json()["ok"] is False


def test_disabling_an_unknown_instruction_is_an_error_not_a_500(monkeypatch, tmp_path):
    _tmp_output(monkeypatch, tmp_path)
    r = _client().post("/api/instructions/999/disable")
    assert r.status_code == 200
    assert r.json()["ok"] is False

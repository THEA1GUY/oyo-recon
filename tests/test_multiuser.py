"""Multi-user tests: per-user scoping of plans, runs, rulings, and tickets.

The old app was a single shared password gate with one global plan / run /
ruling set. These tests pin the new behaviour: each user sees their own work,
legacy rows are shared history, and the background run ticket is per user.
"""
import dataclasses
import json

from fastapi.testclient import TestClient

from oyorecon import auth, service, storage, web


def _env(monkeypatch, tmp_path):
    monkeypatch.setattr(web, "settings",
                        dataclasses.replace(web.settings, output_dir=tmp_path))
    monkeypatch.setattr(storage, "settings",
                        dataclasses.replace(storage.settings,
                                            db_path=tmp_path / "test.db"))
    monkeypatch.setattr(service, "settings",
                        dataclasses.replace(service.settings,
                                            db_path=tmp_path / "test.db",
                                            data_dir=tmp_path / "data",
                                            output_dir=tmp_path))
    monkeypatch.setattr(auth, "_SECRET_FILE", tmp_path / ".oyorecon_secret")


def _add_user(tmp_path, username, password="pw12345678", role="member"):
    conn = storage.connect(tmp_path / "test.db")
    pass_hash, salt = auth.hash_password(password)
    return storage.create_user(conn, username, pass_hash, salt, role=role)


def _login(c, username, password="pw12345678"):
    return c.post("/login", data={"username": username, "password": password},
                  follow_redirects=False)


def _client_for(tmp_path, username, password="pw12345678"):
    c = TestClient(web.app)
    _login(c, username, password)
    return c


def _reset_bg():
    from oyorecon import web as w
    with w._BG_LOCK:
        w._BG.clear()


def _wait_bg(client, tries=100):
    import time
    for _ in range(tries):
        st = client.get("/api/reconcile/status").json()
        if st["state"] != "running":
            return st
        time.sleep(0.05)
    raise AssertionError("background reconcile never settled")


def test_migration_adds_user_columns_and_keeps_legacy_rows(tmp_path):
    conn = storage.connect(tmp_path / "old.db")
    legacy_run = storage.create_run(conn, label="reconcile")  # pre-multi-user shape
    storage.save_window_decision(conn, "bank", "2024-12", "count")
    storage.save_ruling_decision(conn, "2025-03#0001", "2025-03", "accept")
    conn.close()

    # simulate an OLD database: drop the new columns so the migration must run
    import sqlite3
    raw = sqlite3.connect(tmp_path / "old.db")
    raw.execute("DROP INDEX IF EXISTS idx_runs_user")
    raw.execute("ALTER TABLE runs DROP COLUMN user_id")  # sqlite 3.35+ supports drop
    raw.commit()
    raw.close()
    # reconnect: connect() runs the migration and must restore the column
    conn = storage.connect(tmp_path / "old.db")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(runs)")}
    assert "user_id" in cols                     # migration restored the column
    assert storage.list_runs(conn)[0]["id"] == legacy_run
    conn.close()


def test_runs_are_scoped_to_their_owner(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    ada = _add_user(tmp_path, "ada")
    grace = _add_user(tmp_path, "grace")
    conn = storage.connect(tmp_path / "test.db")
    ra = storage.create_run(conn, label="reconcile", user_id=ada)
    rg = storage.create_run(conn, label="reconcile", user_id=grace)
    # a finished run each — the history list only carries runs that produced
    # something, and this test is about WHOSE runs each user sees.
    for rid in (ra, rg):
        storage.save_run_result(conn, rid, json.dumps({"ok": True, "run_id": rid}))

    a = _client_for(tmp_path, "ada")
    g = _client_for(tmp_path, "grace")
    a_runs = a.get("/api/runs").json()["runs"]
    g_runs = g.get("/api/runs").json()["runs"]
    assert [r["id"] for r in a_runs] != [r["id"] for r in g_runs]
    assert len(a_runs) == 1 and len(g_runs) == 1


def test_legacy_runs_are_visible_to_everyone(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    ada = _add_user(tmp_path, "ada")
    conn = storage.connect(tmp_path / "test.db")
    legacy = storage.create_run(conn, label="reconcile")     # user_id NULL
    storage.save_run_result(conn, legacy, json.dumps({"ok": True, "run_id": legacy}))
    storage.create_run(conn, label="plan", user_id=ada)

    a = _client_for(tmp_path, "ada")
    ids = [r["id"] for r in a.get("/api/runs").json()["runs"]]
    assert legacy in ids


def test_plans_are_scoped_to_their_owner(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    ada = _add_user(tmp_path, "ada")
    grace = _add_user(tmp_path, "grace")
    monkeypatch.setattr(service, "list_inputs",
                        lambda user_id=None: {"statement_present": False})
    # Ada builds a plan
    a = _client_for(tmp_path, "ada")
    monkeypatch.setattr(service, "make_plan",
                        lambda with_ai=True, feedback=None, **kw: {
                            "plan_id": 7, "text": "ADA PLAN", "approved": False})
    a.post("/api/plan")
    # Grace's state must not show Ada's plan
    g = _client_for(tmp_path, "grace")
    monkeypatch.setattr(service, "plan_status",
                        lambda user_id=None: {"exists": True, "approved": True,
                                              "plan_id": 99})
    monkeypatch.setattr(service, "list_inputs",
                        lambda user_id=None: {"statement_present": False})
    state = g.get("/api/state").json()
    assert state["plan"]["plan_id"] == 99   # her OWN plan, from her scoped call
    assert state["plan"]["plan_id"] != 7


def test_run_reconcile_no_longer_requires_plan_approval(monkeypatch, tmp_path):
    """run_reconcile used to refuse outright without an approved plan -- the
    plan is now optional context for the investigator (see
    accountant.run_accountant's plan_text), not a precondition to run.
    Calling it with NO plan ever built/approved must NOT get the old "No
    approved plan" refusal -- it should reach the real gate instead
    (preflight: no files at all here, so "no bank statement"), proving the
    approval check is actually gone, not just relocated."""
    _env(monkeypatch, tmp_path)
    ada = _add_user(tmp_path, "ada")
    out = service.run_reconcile(user_id=ada)   # no plan built, none approved
    assert out["ok"] is False
    assert "No approved plan" not in (out.get("error") or "")
    assert "bank statement" in (out.get("error") or "").lower()


def test_run_ticket_is_per_user(monkeypatch, tmp_path):
    import threading
    _env(monkeypatch, tmp_path)
    _reset_bg()
    _add_user(tmp_path, "ada")
    _add_user(tmp_path, "grace")

    release = threading.Event()

    def slow_run(**kw):
        if kw.get("user_id") is None:
            return {"ok": False, "error": "no user scope passed"}
        release.wait(timeout=5)
        return {"ok": False, "error": "stopped by test"}

    monkeypatch.setattr(service, "run_reconcile", slow_run)
    a = _client_for(tmp_path, "ada")
    g = _client_for(tmp_path, "grace")

    assert a.post("/api/reconcile").json()["started"] is True
    # Ada's second run is refused (her ticket is running)
    second = a.post("/api/reconcile").json()
    assert second["ok"] is False and "already running" in second["error"]
    # Grace can start her own run at the same time
    assert g.post("/api/reconcile").json()["started"] is True

    release.set()
    _wait_bg(a)
    _wait_bg(g)


def test_rulings_are_scoped_to_their_owner(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    ada = _add_user(tmp_path, "ada")
    grace = _add_user(tmp_path, "grace")
    conn = storage.connect(tmp_path / "test.db")
    storage.save_ruling_decision(conn, "2025-03#0001", "2025-03", "accept",
                                 user_id=ada)
    storage.save_ruling_decision(conn, "2025-03#0002", "2025-03", "reject",
                                 user_id=grace)
    a = _client_for(tmp_path, "ada")
    g = _client_for(tmp_path, "grace")
    a_decisions = a.get("/api/rulings").json()["decisions"]
    g_decisions = g.get("/api/rulings").json()["decisions"]
    assert "2025-03#0001" in a_decisions
    assert "2025-03#0002" not in a_decisions
    assert "2025-03#0002" in g_decisions
    assert "2025-03#0001" not in g_decisions


def test_user_data_dirs_are_private(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    ada = _add_user(tmp_path, "ada")
    grace = _add_user(tmp_path, "grace")
    assert service.user_data_dir(ada) == service.settings.data_dir / "ada"
    assert service.user_data_dir(grace) == service.settings.data_dir / "grace"
    assert service.user_data_dir(None) == service.settings.data_dir


def test_disabled_user_cannot_sign_in(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    uid = _add_user(tmp_path, "ada")
    conn = storage.connect(tmp_path / "test.db")
    storage.set_user_active(conn, uid, False)
    c = TestClient(web.app)
    assert _login(c, "ada").status_code == 401

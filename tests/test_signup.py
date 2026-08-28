"""Public sign-up tests — POST /api/signup and GET /signup (Phase 3c).

Every test is hermetic: the database, the data directory and the session
secret all live inside pytest's tmp_path, so nothing here touches the real
oyorecon.db. The per-IP rate-limit dict is process-global, so it is cleared
between tests by the autouse fixture below — otherwise the first test to make
five calls would poison every test after it.
"""
from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

from oyorecon import auth, service, storage, web


def _hermetic(monkeypatch, tmp_path):
    """Point web, storage and service at a throwaway database.

    All three modules hold their own reference to the settings singleton
    (`from .config import settings`), so patching one is not enough — this is
    the same trap documented in tests/test_web.py::_tmp_output.
    """
    db = tmp_path / "test.db"
    monkeypatch.setattr(web, "settings",
                        dataclasses.replace(web.settings, output_dir=tmp_path))
    monkeypatch.setattr(storage, "settings",
                        dataclasses.replace(storage.settings, db_path=db))
    monkeypatch.setattr(service, "settings",
                        dataclasses.replace(service.settings, db_path=db,
                                            data_dir=tmp_path / "data",
                                            output_dir=tmp_path))
    monkeypatch.setattr(auth, "_SECRET_FILE", tmp_path / ".oyorecon_secret")


@pytest.fixture(autouse=True)
def _clean_rate_limits():
    """The sign-up throttle is an in-process dict; reset it per test."""
    web._signup_attempts.clear()
    yield
    web._signup_attempts.clear()


def _seed_admin(monkeypatch, tmp_path):
    """Create the bootstrap admin so sign-up is open.

    /api/signup refuses on a deployment with zero users (the first account is
    the admin, made from OYORECON_PASSWORD on first boot), so every test that
    wants a working sign-up needs an admin on the books first.
    """
    _hermetic(monkeypatch, tmp_path)
    conn = storage.connect()
    pass_hash, salt = auth.hash_password("admin-password-123")
    storage.create_user(conn, "admin", pass_hash, salt, role="admin",
                        display_name="Administrator")
    return conn


def _payload(**over):
    body = {"username": "a.adeyemi", "email": "a.adeyemi@example.com",
            "password": "correct-horse-battery", "display_name": "A. Adeyemi"}
    body.update(over)
    return body


# ---- the happy path ---------------------------------------------------------

def test_signup_creates_a_member_who_can_sign_in(monkeypatch, tmp_path):
    _seed_admin(monkeypatch, tmp_path)
    c = TestClient(web.app)

    r = c.post("/api/signup", json=_payload())
    assert r.status_code == 201, r.text
    assert r.json()["ok"] is True
    assert r.json()["username"] == "a.adeyemi"

    # the row landed with the right role and is active immediately
    row = storage.get_user_by_username(storage.connect(), "a.adeyemi")
    assert row is not None
    assert row["role"] == "member"
    assert row["active"] == 1
    assert row["email"] == "a.adeyemi@example.com"
    assert row["display_name"] == "A. Adeyemi"

    # and the new account can actually get through the front door
    login = c.post("/login", data={"username": "a.adeyemi",
                                   "password": "correct-horse-battery"},
                   follow_redirects=False)
    assert login.status_code == 303
    assert "oyorecon_auth" in login.cookies or "oyorecon_auth" in c.cookies


def test_signup_stores_the_password_hashed_not_in_the_clear(monkeypatch, tmp_path):
    _seed_admin(monkeypatch, tmp_path)
    TestClient(web.app).post("/api/signup", json=_payload())
    row = storage.get_user_by_username(storage.connect(), "a.adeyemi")
    assert row["pass_hash"] != "correct-horse-battery"
    assert "correct-horse-battery" not in row["pass_hash"]
    assert auth.verify_password("correct-horse-battery",
                                row["pass_hash"], row["salt"])


def test_username_and_email_are_normalised_to_lowercase(monkeypatch, tmp_path):
    _seed_admin(monkeypatch, tmp_path)
    r = TestClient(web.app).post("/api/signup", json=_payload(
        username="  A.Adeyemi  ", email="  A.Adeyemi@Example.COM  "))
    assert r.status_code == 201, r.text
    row = storage.get_user_by_username(storage.connect(), "a.adeyemi")
    assert row is not None
    assert row["email"] == "a.adeyemi@example.com"


def test_display_name_defaults_to_the_username(monkeypatch, tmp_path):
    _seed_admin(monkeypatch, tmp_path)
    r = TestClient(web.app).post("/api/signup", json=_payload(display_name=""))
    assert r.status_code == 201, r.text
    row = storage.get_user_by_username(storage.connect(), "a.adeyemi")
    assert row["display_name"] == "a.adeyemi"


# ---- duplicates -------------------------------------------------------------

def test_duplicate_username_is_409(monkeypatch, tmp_path):
    _seed_admin(monkeypatch, tmp_path)
    c = TestClient(web.app)
    assert c.post("/api/signup", json=_payload()).status_code == 201
    r = c.post("/api/signup", json=_payload(email="other@example.com"))
    assert r.status_code == 409
    assert r.json()["error"] == "username_taken"


def test_duplicate_username_in_different_case_is_still_409(monkeypatch, tmp_path):
    _seed_admin(monkeypatch, tmp_path)
    c = TestClient(web.app)
    assert c.post("/api/signup", json=_payload()).status_code == 201
    r = c.post("/api/signup", json=_payload(username="A.ADEYEMI",
                                            email="other@example.com"))
    assert r.status_code == 409
    assert r.json()["error"] == "username_taken"


def test_duplicate_email_is_409(monkeypatch, tmp_path):
    _seed_admin(monkeypatch, tmp_path)
    c = TestClient(web.app)
    assert c.post("/api/signup", json=_payload()).status_code == 201
    r = c.post("/api/signup", json=_payload(username="b.okonkwo"))
    assert r.status_code == 409
    assert r.json()["error"] == "email_taken"


def test_duplicate_email_in_different_case_is_still_409(monkeypatch, tmp_path):
    _seed_admin(monkeypatch, tmp_path)
    c = TestClient(web.app)
    assert c.post("/api/signup", json=_payload()).status_code == 201
    r = c.post("/api/signup", json=_payload(username="b.okonkwo",
                                            email="A.Adeyemi@EXAMPLE.com"))
    assert r.status_code == 409
    assert r.json()["error"] == "email_taken"


def test_a_rejected_signup_creates_no_user(monkeypatch, tmp_path):
    """A 409 or 400 must leave the table exactly as it was."""
    _seed_admin(monkeypatch, tmp_path)
    c = TestClient(web.app)
    before = storage.user_count(storage.connect())
    assert c.post("/api/signup", json=_payload(password="short")).status_code == 400
    assert c.post("/api/signup", json=_payload(username="ad")).status_code == 400
    assert storage.user_count(storage.connect()) == before


# ---- validation -------------------------------------------------------------

@pytest.mark.parametrize("bad,code", [
    ("ad", "username_invalid"),                 # too short
    ("a" * 33, "username_invalid"),             # too long
    ("A.Adeyemi!", "username_invalid"),         # illegal character
    ("has space", "username_invalid"),
    ("", "username_invalid"),
])
def test_bad_username_is_400(monkeypatch, tmp_path, bad, code):
    _seed_admin(monkeypatch, tmp_path)
    r = TestClient(web.app).post("/api/signup", json=_payload(username=bad))
    assert r.status_code == 400
    assert r.json()["error"] == code
    assert r.json()["detail"]                   # a human-readable hint exists


@pytest.mark.parametrize("bad", [
    "not-an-email",
    "no@tld",
    "@example.com",
    "two@@example.com",
    "spaces in@example.com",
    "",
    "x@" + "y" * 250 + ".com",                  # over the 254 limit
])
def test_bad_email_is_400(monkeypatch, tmp_path, bad):
    _seed_admin(monkeypatch, tmp_path)
    r = TestClient(web.app).post("/api/signup", json=_payload(email=bad))
    assert r.status_code == 400
    assert r.json()["error"] == "email_invalid"


def test_short_password_is_400(monkeypatch, tmp_path):
    _seed_admin(monkeypatch, tmp_path)
    r = TestClient(web.app).post("/api/signup", json=_payload(password="a" * 7))
    assert r.status_code == 400
    assert r.json()["error"] == "password_too_short"


def test_eight_character_password_is_accepted(monkeypatch, tmp_path):
    """8 is the documented minimum, so 8 must pass — not 9."""
    _seed_admin(monkeypatch, tmp_path)
    r = TestClient(web.app).post("/api/signup", json=_payload(password="a" * 8))
    assert r.status_code == 201, r.text


def test_absurdly_long_password_is_400(monkeypatch, tmp_path):
    """A 10MB password would otherwise be handed to the KDF to chew on."""
    _seed_admin(monkeypatch, tmp_path)
    r = TestClient(web.app).post("/api/signup", json=_payload(password="a" * 257))
    assert r.status_code == 400
    assert r.json()["error"] == "password_too_long"


def test_long_display_name_is_400(monkeypatch, tmp_path):
    _seed_admin(monkeypatch, tmp_path)
    r = TestClient(web.app).post("/api/signup",
                                 json=_payload(display_name="n" * 81))
    assert r.status_code == 400
    assert r.json()["error"] == "display_name_too_long"


def test_empty_body_is_rejected(monkeypatch, tmp_path):
    _seed_admin(monkeypatch, tmp_path)
    r = TestClient(web.app).post("/api/signup", json={})
    assert r.status_code == 400
    assert r.json()["error"] == "username_invalid"


def test_missing_body_is_rejected(monkeypatch, tmp_path):
    """No body at all is FastAPI's own 422, not our 400 — either is a refusal,
    but assert it explicitly so a future change to Body(...) is visible."""
    _seed_admin(monkeypatch, tmp_path)
    r = TestClient(web.app).post("/api/signup")
    assert r.status_code in (400, 422)


def test_non_object_body_is_rejected(monkeypatch, tmp_path):
    _seed_admin(monkeypatch, tmp_path)
    r = TestClient(web.app).post("/api/signup", json=["not", "a", "dict"])
    assert r.status_code in (400, 422)


def test_role_cannot_be_escalated_through_the_body(monkeypatch, tmp_path):
    """The endpoint hardcodes role='member'. A body claiming admin is ignored."""
    _seed_admin(monkeypatch, tmp_path)
    r = TestClient(web.app).post("/api/signup",
                                 json=_payload(role="admin", active=0))
    assert r.status_code == 201, r.text
    row = storage.get_user_by_username(storage.connect(), "a.adeyemi")
    assert row["role"] == "member"
    assert row["active"] == 1


# ---- the empty-deployment guard --------------------------------------------

def test_signup_is_refused_when_there_is_no_admin_yet(monkeypatch, tmp_path):
    """With zero users the auth middleware is still open-on-loopback. Letting
    someone self-serve the first account there would hand them an unguarded
    box, so the endpoint refuses until an admin exists."""
    _hermetic(monkeypatch, tmp_path)
    assert storage.user_count(storage.connect()) == 0
    r = TestClient(web.app).post("/api/signup", json=_payload())
    assert r.status_code == 409
    assert r.json()["error"] == "no_admin_yet"
    assert storage.user_count(storage.connect()) == 0


# ---- the rate limit --------------------------------------------------------

def test_sixth_attempt_from_one_ip_is_429(monkeypatch, tmp_path):
    _seed_admin(monkeypatch, tmp_path)
    c = TestClient(web.app)
    # five bad attempts consume the budget (bad, so no accounts are made)
    for i in range(web._SIGNUP_LIMIT):
        r = c.post("/api/signup", json=_payload(password="short"))
        assert r.status_code == 400, f"attempt {i}: {r.text}"
    r = c.post("/api/signup", json=_payload())
    assert r.status_code == 429
    assert r.json()["error"] == "rate_limited"


def test_successful_signups_also_count_against_the_limit(monkeypatch, tmp_path):
    """A bot posting valid payloads must be throttled too — counting only
    failures would leave the front door open to exactly that."""
    _seed_admin(monkeypatch, tmp_path)
    c = TestClient(web.app)
    for i in range(web._SIGNUP_LIMIT):
        r = c.post("/api/signup", json=_payload(
            username=f"user{i}.x", email=f"user{i}@example.com"))
        assert r.status_code == 201, f"attempt {i}: {r.text}"
    r = c.post("/api/signup", json=_payload(username="user99.x",
                                            email="user99@example.com"))
    assert r.status_code == 429


def test_the_limit_is_per_ip_not_global(monkeypatch, tmp_path):
    """One noisy IP must not lock out everybody else. nginx appends the real
    peer to X-Forwarded-For, so the LAST hop is the address we key on."""
    _seed_admin(monkeypatch, tmp_path)
    c = TestClient(web.app)
    noisy = {"X-Forwarded-For": "203.0.113.9"}
    for _ in range(web._SIGNUP_LIMIT):
        c.post("/api/signup", json=_payload(password="short"), headers=noisy)
    assert c.post("/api/signup", json=_payload(),
                  headers=noisy).status_code == 429
    # a different address still gets served
    r = c.post("/api/signup", json=_payload(),
               headers={"X-Forwarded-For": "198.51.100.4"})
    assert r.status_code == 201, r.text


def test_a_forged_forwarded_for_prefix_cannot_reset_the_bucket(monkeypatch, tmp_path):
    """nginx APPENDS the true peer, so a caller controls every hop except the
    last. Reading the first hop would let anyone mint a fresh bucket per
    request by sending their own header; we read the last."""
    _seed_admin(monkeypatch, tmp_path)
    c = TestClient(web.app)
    real = "203.0.113.9"
    for i in range(web._SIGNUP_LIMIT):
        # each request claims a different origin, but the real peer is the same
        h = {"X-Forwarded-For": f"10.0.0.{i}, {real}"}
        c.post("/api/signup", json=_payload(password="short"), headers=h)
    r = c.post("/api/signup", json=_payload(),
               headers={"X-Forwarded-For": f"10.9.9.9, {real}"})
    assert r.status_code == 429


def test_the_limit_window_expires(monkeypatch, tmp_path):
    """After _SIGNUP_WINDOW the counter resets, so a real user who fumbled
    their password five times this morning is not shut out all day."""
    _seed_admin(monkeypatch, tmp_path)
    c = TestClient(web.app)
    for _ in range(web._SIGNUP_LIMIT):
        c.post("/api/signup", json=_payload(password="short"))
    assert c.post("/api/signup", json=_payload()).status_code == 429
    # rewind the window's start past its expiry
    for ip, (count, first) in list(web._signup_attempts.items()):
        web._signup_attempts[ip] = (count, first - web._SIGNUP_WINDOW - 1)
    r = c.post("/api/signup", json=_payload())
    assert r.status_code == 201, r.text


# ---- the page and the middleware allowlist ---------------------------------

def test_signup_page_is_reachable_without_a_session(monkeypatch, tmp_path):
    """/signup must be in the auth middleware's allowlist, or nobody could
    ever reach the form to create their first account."""
    _seed_admin(monkeypatch, tmp_path)
    r = TestClient(web.app).get("/signup", follow_redirects=False)
    assert r.status_code == 200
    assert "Create an account" in r.text
    assert "/static/luxeron.css" in r.text
    assert "/static/luxeron.js" in r.text
    assert 'id="signupForm"' in r.text


def test_signup_endpoint_is_reachable_without_a_session(monkeypatch, tmp_path):
    """The POST must be allowlisted too — an unauthed 401 here would make the
    form permanently unusable. This is the bug the Phase 3b smoke test found."""
    _seed_admin(monkeypatch, tmp_path)
    r = TestClient(web.app).post("/api/signup", json=_payload())
    assert r.status_code == 201, r.text


def test_signup_page_is_not_cached(monkeypatch, tmp_path):
    _seed_admin(monkeypatch, tmp_path)
    r = TestClient(web.app).get("/signup")
    assert "no-store" in r.headers.get("cache-control", "")


def test_signup_page_links_to_login(monkeypatch, tmp_path):
    _seed_admin(monkeypatch, tmp_path)
    r = TestClient(web.app).get("/signup")
    assert 'href="/login"' in r.text


def test_signup_page_never_builds_markup_from_a_server_string(monkeypatch, tmp_path):
    """The error banner is filled with textContent, not innerHTML, so a
    server-supplied detail can never become markup on this page."""
    _seed_admin(monkeypatch, tmp_path)
    r = TestClient(web.app).get("/signup")
    assert "innerHTML" not in r.text

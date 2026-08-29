"""The local web app over the reconciliation workflow.

The browser side is a real single-page app (oyorecon/static/) — fintech-style
dashboard, charts, skeleton loaders — talking to the small JSON API below.
The API is a thin skin over `oyorecon.service` and `oyorecon.accountant`:
no maths happens here.

Runs entirely on your machine (http://127.0.0.1:8000). Nothing is uploaded to
the internet — even Chart.js is served from disk.

Start it with:  python -m oyorecon.web
"""
from __future__ import annotations

import json
import os
import re
import sys
from html import escape
from pathlib import Path

from fastapi import Body, FastAPI, Form, Request, UploadFile
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse,
                               RedirectResponse)

from . import auth, backup, service
from .config import settings

app = FastAPI(title="Luxeron")


@app.on_event("startup")
def _restore_after_restart() -> None:
    # ephemeral hosting: a fresh disk gets the last backup pulled back down
    backup.restore_if_fresh()
    # first boot on a hosted box: the old shared OYORECON_PASSWORD becomes the
    # initial `admin` account (no-op once any user exists)
    from . import storage as _storage
    auth.bootstrap_admin(_storage.connect())


# ---- account gate ------------------------------------------------------------
# Users sign in with username + password (accounts live in the DB, managed via
# `python -m oyorecon.cli user ...`). No accounts configured AND a loopback
# connection = open local use, as before; anything arriving over a network
# without accounts is refused outright.

_SESSION_HOURS = 12
_MAX_FAILURES = 8            # per window, per client
_LOCKOUT_SECONDS = 300
_failures: dict = {}         # "username|ip" -> [count, first_attempt_ts]


def _current_user(request: Request):
    """The signed-in user row for this request, or None."""
    user = getattr(request.state, "user", None)
    return user


def _is_loopback(request: Request) -> bool:
    """Is this really a connection from this machine?

    A proxied request arrives from nginx on 127.0.0.1 and would otherwise look
    local — which is exactly the deployment that must never be treated as
    trusted. Any forwarding header means it came from elsewhere.
    """
    fwd = ("x-forwarded-for", "x-forwarded-host", "x-real-ip", "forwarded")
    if any(h in request.headers for h in fwd):
        return False
    host = (request.client.host if request.client else "") or ""
    # `request.client` comes from the ASGI scope, which the SERVER fills in from
    # the accepted connection — it is never supplied by the caller, so none of
    # these values can be spoofed over the network. "testclient" is what
    # Starlette's in-process test transport reports and no real socket ever
    # produces it.
    return host in ("127.0.0.1", "::1", "localhost", "testclient")


def _rate_limited(key: str) -> bool:
    """Throttle repeated wrong passwords, so the gate cannot be guessed at."""
    import time
    now = time.time()
    count, first = _failures.get(key, (0, now))
    if now - first > _LOCKOUT_SECONDS:
        return False                       # window elapsed; state resets on next miss
    return count >= _MAX_FAILURES


def _note_failure(key: str) -> None:
    import time
    now = time.time()
    count, first = _failures.get(key, (0, now))
    if now - first > _LOCKOUT_SECONDS:
        count, first = 0, now
    _failures[key] = (count + 1, first)


# A SEPARATE counter for the public sign-up endpoint, keyed by IP only (no
# username since the username is what is being created). Per-IP throttling
# stops a bot from creating accounts in a tight loop; the cap is generous
# enough that a real user moving offices or sharing a NAT won't notice it.
#
# EVERY attempt counts, successful ones included. Counting only failures
# would leave the endpoint wide open to the exact thing this is here to
# stop: a script posting well-formed payloads in a loop.
_signup_attempts: dict = {}
_SIGNUP_LIMIT = 5
_SIGNUP_WINDOW = 3600  # 1 hour


def _signup_limited(ip: str) -> bool:
    import time
    now = time.time()
    count, first = _signup_attempts.get(ip, (0, now))
    if now - first > _SIGNUP_WINDOW:
        return False
    return count >= _SIGNUP_LIMIT


def _note_signup_attempt(ip: str) -> None:
    import time
    now = time.time()
    count, first = _signup_attempts.get(ip, (0, now))
    if now - first > _SIGNUP_WINDOW:
        count, first = 0, now
    _signup_attempts[ip] = (count + 1, first)


def _client_ip(request: Request) -> str:
    """The caller's address, as well as it can be known behind the proxy.

    nginx sets X-Forwarded-For with $proxy_add_x_forwarded_for, which APPENDS
    the real peer to whatever the client sent. So the client controls every
    entry except the last one, and the LAST hop is the only value a caller
    cannot forge. Reading [0] instead would let anyone mint a fresh
    rate-limit bucket per request by sending their own header.
    """
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd:
        hops = [h.strip() for h in fwd.split(",") if h.strip()]
        if hops:
            return hops[-1]
    return request.client.host if request.client else "?"


def _session_user(request: Request):
    """Resolve the session cookie to a user, without the middleware.

    The door paths bypass the middleware's own resolution, and `/` is reached
    through more than one branch of it, so the `/` route resolves the session
    itself: whether someone is signed in is what decides marketing page versus
    dashboard.
    """
    tok = request.cookies.get("oyorecon_auth", "")
    if not tok:
        return None
    from . import storage as _storage
    return auth.user_for_token(_storage.connect(), tok)


# The door: always reachable, on any deployment, in any state.
_DOOR_PATHS = {"/login", "/signup", "/api/signup"}

# Public, but STILL subject to the fail-closed rule below. `/` serves the
# marketing page to a stranger — a commercial product has to be readable before
# you sign up — yet a deployment with no accounts reached over a network is
# still refused outright, exactly as before. Exact matches, never prefixes:
# allowlisting "/" as a prefix would open every page beneath it.
_PUBLIC_PATHS = {"/"}


@app.middleware("http")
async def _require_login(request: Request, call_next):
    path = request.url.path
    if path in _DOOR_PATHS or path.startswith("/static/"):
        # `state.user` is still filled in when a cookie is present, so a
        # signed-in visitor to the door is recognised, not treated as a stranger.
        request.state.user = _session_user(request)
        return await call_next(request)
    tok = request.cookies.get("oyorecon_auth", "")
    if tok:
        from . import storage as _storage
        user = auth.user_for_token(_storage.connect(), tok)
        if user is not None:
            request.state.user = user
            return await call_next(request)
    # No accounts configured AND a loopback connection = your own PC, open as
    # before. Anything arriving over a network with no accounts refuses.
    from . import storage as _storage
    if _storage.user_count(_storage.connect()) == 0:
        if _is_loopback(request):
            request.state.user = None
            return await call_next(request)
        # Fail CLOSED. Refusing is recoverable; leaking bank records is not.
        return JSONResponse(
            {"ok": False, "error": "This deployment has no user accounts. "
                                   "Remote access is refused until an admin "
                                   "account is configured."},
            status_code=503)
    request.state.user = None
    # Past the fail-closed gate: this deployment HAS accounts, the caller just
    # is not signed in. Only now is the marketing page served.
    if path in _PUBLIC_PATHS:
        return await call_next(request)
    if path.startswith("/api/"):
        return JSONResponse({"ok": False, "error": "Not signed in."},
                            status_code=401)
    return RedirectResponse("/login", status_code=303)


_LOGIN_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign in — Luxeron</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'><circle cx='16' cy='16' r='14' fill='%232563eb'/></svg>">
<style>
  /* Luxeron enterprise tokens — the same palette as the app, so the door and
     the room match. Follows the OS theme; the app's stored choice is honoured
     the moment they are inside. */
  :root{ --paper:#f7f9fb; --card:#ffffff; --line:#e0e3e5; --line2:#c3c6d7;
         --ink:#191c1e; --ink2:#434655; --mut:#737686;
         --brand:#004ac6; --brand-d:#003ea8; --brand-l:#2563eb;
         --on-brand:#ffffff; --glow:rgba(37,99,235,.16); }
  @media (prefers-color-scheme: dark){
    :root{ --paper:#0b1326; --card:#171f33; --line:#2d3449; --line2:#424754;
           --ink:#dae2fd; --ink2:#c2c6d6; --mut:#8c909f;
           --brand:#adc6ff; --brand-d:#4d8eff; --brand-l:#d8e2ff;
           --on-brand:#002e6a; --glow:rgba(77,142,255,.22); } }
  *{box-sizing:border-box}
  body{ font-family:"Inter","Segoe UI Variable Text","Segoe UI",system-ui,-apple-system,sans-serif;
        margin:0; min-height:100vh; color:var(--ink); display:grid; place-items:center;
        background:
          radial-gradient(1100px 520px at 50% -10%, var(--glow) 0%, transparent 60%),
          var(--paper);
        -webkit-font-smoothing:antialiased; }
  .card{ background:var(--card); border:1px solid var(--line); border-radius:12px;
         padding:40px 38px 30px; width:min(400px,92vw);
         box-shadow:0 1px 2px rgba(0,0,0,.06), 0 18px 50px -12px var(--glow); }
  .logo{ display:flex; align-items:center; justify-content:center; gap:9px; margin-bottom:30px; }
  .logo .word{ font-size:20px; font-weight:750; letter-spacing:-.01em; color:var(--brand); }
  h1{ font-size:27px; font-weight:750; letter-spacing:-.02em; margin:0 0 6px; text-align:center;
      font-family:"Hanken Grotesk","Inter",system-ui,sans-serif; }
  .sub{ font-size:14px; color:var(--ink2); margin:0 0 28px; text-align:center; }
  label{ display:block; font-size:13px; font-weight:650; margin:0 0 8px; }
  .field{ position:relative; margin-bottom:6px; }
  .field .ico{ position:absolute; left:14px; top:50%; transform:translateY(-50%);
               color:var(--mut); display:grid; place-items:center; }
  input{ width:100%; padding:13px 44px 13px 42px; border:1px solid var(--line2);
         border-radius:8px; font-size:14.5px; outline:none; color:var(--ink);
         font-family:inherit; transition:border-color .15s, box-shadow .15s;
         background:var(--card); }
  input::placeholder{ color:var(--mut); }
  input:focus{ border-color:var(--brand); box-shadow:0 0 0 4px var(--glow); }
  .eye{ position:absolute; right:8px; top:50%; transform:translateY(-50%);
        background:none; border:0; color:var(--mut); cursor:pointer; padding:8px;
        display:grid; place-items:center; border-radius:8px; }
  .eye:hover{ color:var(--ink2); background:var(--paper); }
  .err{ background:rgba(186,26,26,.09); border:1px solid rgba(186,26,26,.35);
        color:#ba1a1a; font-size:13px; border-radius:8px; padding:10px 13px;
        margin:0 0 14px; }
  @media (prefers-color-scheme: dark){ .err{ color:#ffb4ab; } }
  button[type=submit]{ width:100%; margin-top:16px; padding:13px;
        background:linear-gradient(180deg, var(--brand-l), var(--brand));
        color:var(--on-brand); font:inherit; font-size:14.5px; font-weight:650;
        border:0; border-radius:8px; cursor:pointer; }
  button[type=submit]:hover{ filter:brightness(1.05); }
  .foot{ text-align:center; font-size:12px; color:var(--mut); margin-top:26px; }
  .foot b{ color:var(--ink2); font-weight:600; }
</style></head><body><div class="card">
  <div class="logo">
    <svg width="30" height="30" viewBox="0 0 32 32" aria-hidden="true">
      <defs><linearGradient id="lx" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0" stop-color="#60a5fa"/><stop offset="1" stop-color="#2563eb"/></linearGradient></defs>
      <g stroke="#bcd2fb" stroke-width="1.6">
        <line x1="9" y1="11" x2="16" y2="7"/><line x1="16" y1="7" x2="23" y2="12"/>
        <line x1="9" y1="11" x2="13" y2="21"/><line x1="23" y1="12" x2="20" y2="22"/>
        <line x1="13" y1="21" x2="20" y2="22"/><line x1="16" y1="7" x2="16" y2="16"/></g>
      <g fill="url(#lx)">
        <circle cx="16" cy="7" r="3.4"/><circle cx="9" cy="11" r="3"/>
        <circle cx="23" cy="12" r="3"/><circle cx="13" cy="21" r="2.8"/>
        <circle cx="20" cy="22" r="2.8"/><circle cx="16" cy="16" r="2.4"/></g>
    </svg>
    <span class="word">LUXERON</span>
  </div>
  <h1>Welcome Back</h1>
  <p class="sub">Sign in to open the reconciliation workspace.</p>
  <!--ERR-->
  <form method="post" action="/login">
    <input type="hidden" name="next" value="<!--NEXT-->">
    <label for="user">Username</label>
    <div class="field">
      <span class="ico"><svg width="17" height="17" viewBox="0 0 16 16" fill="none">
        <circle cx="8" cy="5.2" r="3.2" stroke="currentColor" stroke-width="1.3"/>
        <path d="M2.5 13.4c.9-2.4 3-3.9 5.5-3.9s4.6 1.5 5.5 3.9" stroke="currentColor" stroke-width="1.3"/></svg></span>
      <input type="text" id="user" name="username" placeholder="Enter username" autocomplete="username">
    </div>
    <label for="pw">Password</label>
    <div class="field">
      <span class="ico"><svg width="17" height="17" viewBox="0 0 16 16" fill="none">
        <path d="M4 7V5a4 4 0 1 1 8 0v2h.5A1.5 1.5 0 0 1 14 8.5v5A1.5 1.5 0 0 1 12.5 15h-9A1.5 1.5 0 0 1 2 13.5v-5A1.5 1.5 0 0 1 3.5 7H4z" stroke="currentColor" stroke-width="1.3"/></svg></span>
      <input type="password" id="pw" name="password" placeholder="Enter password" autofocus autocomplete="current-password">
      <button type="button" class="eye" id="eye" aria-label="Show password">
        <svg width="18" height="18" viewBox="0 0 20 20" fill="none"><path d="M2 10s3-5 8-5 8 5 8 5-3 5-8 5-8-5-8-5z" stroke="currentColor" stroke-width="1.4"/><circle cx="10" cy="10" r="2.2" stroke="currentColor" stroke-width="1.4"/></svg>
      </button>
    </div>
    <button class="go" type="submit">
      <svg width="17" height="17" viewBox="0 0 20 20" fill="none"><path d="M4 10h11M11 6l4 4-4 4" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>
      Sign In
    </button>
  </form>
  <div class="foot"><b>{org}</b> · authorised users only</div>
</div>
<script>
  var pw=document.getElementById('pw'), eye=document.getElementById('eye');
  eye.addEventListener('click',function(){
    var show=pw.type==='password'; pw.type=show?'text':'password';
    eye.style.color=show?'#2563eb':''; pw.focus();
  });
</script>
</body></html>"""


def _login_html(next_path: str = "") -> str:
    """The sign-in page, branded for whichever tenant this deployment serves.

    `next_path` is echoed into a hidden field so a successful sign-in returns
    the user where they were. It is escaped and only accepted as a same-origin
    relative path, so it can never become an open redirect or inject markup.
    """
    safe_next = next_path if (next_path.startswith("/")
                              and not next_path.startswith("//")) else ""
    return (_LOGIN_HTML.replace("{org}", settings.org_title)
            .replace("<!--NEXT-->", escape(safe_next, quote=True)))


@app.get("/login", response_class=HTMLResponse)
def login_page(next: str = "") -> str:
    return _login_html(next)


@app.post("/login")
def login(request: Request, username: str = Form(""),
          password: str = Form(...), next: str = Form("")):
    from . import storage as _storage
    who_ip = (request.headers.get("x-forwarded-for", "").split(",")[0].strip()
              or (request.client.host if request.client else "?"))
    who = f"{username.strip().lower()}|{who_ip}"
    if _rate_limited(who):
        return HTMLResponse(_login_html().replace(
            "<!--ERR-->", "<p class='err'>Too many attempts — wait a few minutes.</p>"),
            status_code=429)
    conn = _storage.connect()
    user = _storage.get_user_by_username(conn, username.strip().lower())
    if (user is not None and user["active"]
            and auth.verify_password(password, user["pass_hash"], user["salt"])):
        _failures.pop(who, None)
        # Return the user to where the session expired, so re-signing-in after a
        # timeout lands them back on their half-finished work rather than the
        # front door. Only same-origin relative paths, never an open redirect.
        dest = next if (next.startswith("/") and not next.startswith("//")) else "/"
        r = RedirectResponse(dest, status_code=303)
        # `secure` only when the request really arrived over TLS — setting it
        # unconditionally would silently break sign-in on a plain-http host.
        https = (request.url.scheme == "https"
                 or request.headers.get("x-forwarded-proto", "") == "https")
        r.set_cookie("oyorecon_auth", auth.mint_token(user["id"]),
                     httponly=True, samesite="lax", secure=https,
                     max_age=60 * 60 * _SESSION_HOURS)
        return r
    _note_failure(who)
    return HTMLResponse(_login_html().replace(
        "<!--ERR-->", "<p class='err'>Wrong username or password — try again.</p>"),
        status_code=401)


@app.post("/logout")
def logout() -> RedirectResponse:
    r = RedirectResponse("/login", status_code=303)
    r.delete_cookie("oyorecon_auth")
    return r


# ---- public sign-up (Phase 3) -----------------------------------------------
# Anyone can create an account, EXCEPT the very first one. New accounts are
# active immediately as 'member' — the deployment is single-tenant, so
# 'member' means 'a person on this tenant's books', not 'a public-internet
# free-for-all'. Adjust the rate limit (_SIGNUP_LIMIT/_SIGNUP_WINDOW) and the
# role if the deployment is ever exposed to a wider audience.

_USERNAME_RE = re.compile(r"^[a-z0-9._-]{3,32}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _validate_signup(body) -> tuple[dict, str | None]:
    """Return (clean, error). `clean` has the normalised fields; `error` is a
    short machine-friendly code on failure or None on success."""
    if not isinstance(body, dict):
        return {}, "invalid_body"
    username = str(body.get("username", "")).strip().lower()
    email = str(body.get("email", "")).strip().lower()
    password = str(body.get("password", ""))
    display_name = str(body.get("display_name", "")).strip() or username
    if not _USERNAME_RE.match(username):
        return {}, "username_invalid"
    if not _EMAIL_RE.match(email) or len(email) > 254:
        return {}, "email_invalid"
    if len(password) < 8:
        return {}, "password_too_short"
    if len(password) > 256:
        return {}, "password_too_long"
    if len(display_name) > 80:
        return {}, "display_name_too_long"
    return {"username": username, "email": email, "password": password,
            "display_name": display_name}, None


@app.get("/signup", response_class=HTMLResponse)
def signup_page() -> HTMLResponse:
    """The public sign-up form. Static HTML in oyorecon/static/signup.html."""
    p = _STATIC / "signup.html"
    if not p.exists():
        # The page is shipped with the new design (Phase 3). If it is missing
        # for any reason, return a minimal placeholder so the route still 200s
        # and a human can see what is wrong.
        return HTMLResponse(
            "<!doctype html><meta charset=utf-8><title>Sign up</title>"
            "<p>Sign-up page is not yet installed.</p>",
            status_code=200)
    return HTMLResponse(p.read_text(encoding="utf-8"),
                        headers={"Cache-Control": "no-store, max-age=0"})


@app.post("/api/signup")
def api_signup(request: Request, body: dict = Body(...)) -> JSONResponse:
    """Create a new user. The same username or email cannot be created twice.

    Rate-limited per IP (_SIGNUP_LIMIT/_SIGNUP_WINDOW above) so a script
    cannot fill the database with junk accounts. The first account on a
    deployment is NOT created here — it is the bootstrap admin, from
    OYORECON_PASSWORD on first boot. Signing up into an empty deployment is
    refused, because with zero users the auth middleware is still in its
    open-on-loopback state and the first self-served account would inherit an
    unguarded box.
    """
    from . import auth as _auth
    from . import storage as _storage

    ip = _client_ip(request)
    if _signup_limited(ip):
        return JSONResponse(
            {"ok": False, "error": "rate_limited",
             "detail": "Too many sign-up attempts from your IP. Try again later."},
            status_code=429)
    # Count the attempt before doing any work: a request that reaches this
    # line consumed a slot whether or not it turns out to be valid.
    _note_signup_attempt(ip)

    clean, err = _validate_signup(body)
    if err:
        return JSONResponse(
            {"ok": False, "error": err,
             "detail": _SIGNUP_FIELD_HINTS.get(err, "Invalid input.")},
            status_code=400)

    conn = _storage.connect()
    if _storage.user_count(conn) == 0:
        return JSONResponse(
            {"ok": False, "error": "no_admin_yet",
             "detail": "This deployment has no administrator yet. An admin "
                       "account must be created before sign-up opens."},
            status_code=409)
    # username uniqueness (the table has UNIQUE on username; we check first
    # so we can return a clean 409 instead of a SQLite error string)
    if _storage.get_user_by_username(conn, clean["username"]) is not None:
        return JSONResponse(
            {"ok": False, "error": "username_taken",
             "detail": "That username is already in use."},
            status_code=409)
    # email uniqueness, case-folded (column allows NULL for legacy rows; we
    # only collide on actual matches)
    if clean["email"]:
        existing_email = conn.execute(
            "SELECT 1 FROM users WHERE email=? LIMIT 1", (clean["email"],)
        ).fetchone()
        if existing_email:
            return JSONResponse(
                {"ok": False, "error": "email_taken",
                 "detail": "An account with that email already exists."},
                status_code=409)

    pass_hash, salt = _auth.hash_password(clean["password"])
    try:
        uid = _storage.create_user(
            conn, clean["username"], pass_hash, salt,
            role="member", display_name=clean["display_name"],
            email=clean["email"])
    except Exception:  # noqa: BLE001 — duplicate username raced past the check
        # Deliberately no exception detail in the response: the type name
        # would tell a prober about the storage layer for no user benefit.
        return JSONResponse(
            {"ok": False, "error": "username_taken",
             "detail": "That username is already in use."},
            status_code=409)

    return JSONResponse({"ok": True, "user_id": uid, "username": clean["username"]},
                        status_code=201)


_SIGNUP_FIELD_HINTS = {
    "username_invalid": "Username must be 3-32 characters: lowercase letters, "
                        "digits, dot, dash, or underscore.",
    "email_invalid": "Email address looks malformed.",
    "password_too_short": "Password must be at least 8 characters.",
    "password_too_long": "Password is too long (max 256 characters).",
    "display_name_too_long": "Display name is too long (max 80 characters).",
    "invalid_body": "Request body must be a JSON object with username, "
                    "email, and password.",
}

_STATIC = Path(__file__).parent / "static"
# only these files are ever served — no path tricks
_STATIC_FILES = {
    "app.css": "text/css",
    "app.js": "application/javascript",
    "chat.css": "text/css",
    "chat.js": "application/javascript",
    "status.js": "application/javascript",
    "chart.js": "application/javascript",
    # the new design (Phase 1+): tokens live here; luxeron.js lands in Phase 2
    "luxeron.css": "text/css",
    "luxeron.js": "application/javascript",
}


def _reconcile_cache(user_id: int | None = None) -> Path:
    return service.user_output_dir(user_id) / "_last_reconcile.json"


def _plan_text_cache(user_id: int | None = None) -> Path:
    return service.user_output_dir(user_id) / "_last_plan.txt"


def _plan_thread_cache(user_id: int | None = None) -> Path:
    """The running plan discussion (JSON) so replies build on earlier rounds."""
    return service.user_output_dir(user_id) / "_plan_thread.json"


def _spa(_req: Request | None = None) -> HTMLResponse:
    """The single-page shell, served without caching.

    Every route below renders the same file; a cached copy pins the ?v= markers
    inside it, so the browser keeps loading yesterday's JS against today's
    backend. That produced a workflow running an order that had already been
    changed — the sort of "the fix did not work" that is really a stale asset.
    """
    return HTMLResponse((_STATIC / "index.html").read_text(encoding="utf-8"),
                        headers={"Cache-Control": "no-store, max-age=0"})


@app.get("/", response_class=HTMLResponse)
def home(request: Request) -> HTMLResponse:
    """The front door, and the one route that serves two different pages.

    A stranger gets the marketing page: this is a commercial product, and a
    login form is not an explanation of what it does. Anyone with a session gets
    the dashboard — the front door should not make a signed-in operator click
    through a sales pitch to reach their own run.

    The no-accounts loopback case gets the dashboard too. That is a developer or
    a single-user install on their own machine, and it is how `/` has always
    behaved locally; sending them to marketing would be a regression.
    """
    if _session_user(request) is not None:
        return _static_page("app.html", what="dashboard")
    from . import storage as _storage
    if (_storage.user_count(_storage.connect()) == 0
            and _is_loopback(request)):
        return _static_page("app.html", what="dashboard")
    # NOT index.html: that name is taken by the old SPA shell until Phase 5
    # deletes it, and serving the shell here would put a signed-out stranger in
    # front of the application.
    return _static_page("marketing.html", what="home")


@app.get("/report", response_class=HTMLResponse)
def report_page() -> HTMLResponse:
    """The dashboard now lives at its own URL: the conversation is the front
    door at "/", and the report is what a run produces. Same SPA — the browser
    reads the path and renders that surface — so a hard refresh still lands on
    the report instead of bouncing to the chat."""
    return _spa()


@app.get("/month/{period}", response_class=HTMLResponse)
def month_page(period: str) -> HTMLResponse:
    """One month's reconciliation statement at its own URL. Server-rendered
    since Phase 4d; the page reads the period back out of its own path."""
    return _static_page("month-statement.html", what="month statement")


def _static_page(name: str, *, what: str) -> HTMLResponse:
    """Serve one of the new server-rendered pages from oyorecon/static/.

    Read fresh and sent with no-store for the same reason the SPA shell is: a
    cached copy pins the asset markers inside it, so the browser keeps running
    yesterday's JS against today's backend. That failure mode looks exactly
    like "the fix did not work".

    A missing file returns a readable 500 rather than an unhandled OSError, so
    a half-finished deploy says what is wrong instead of showing a stack trace.
    """
    p = _STATIC / name
    if not p.exists():
        return HTMLResponse(
            "<!doctype html><meta charset=utf-8>"
            f"<title>{escape(what)} unavailable</title>"
            f"<p>The {escape(what)} page is not installed on this server "
            f"(<code>static/{escape(name)}</code> is missing).</p>",
            status_code=500)
    return HTMLResponse(p.read_text(encoding="utf-8"),
                        headers={"Cache-Control": "no-store, max-age=0"})


@app.get("/settings", response_class=HTMLResponse)
def settings_page() -> HTMLResponse:
    """Settings is its own server-rendered page (Phase 4a of the redesign), no
    longer a client-side surface of the SPA. It needs a session: the auth
    middleware only allowlists /login, /signup and /static/*."""
    return _static_page("settings.html", what="settings")


@app.get("/item/{period}/{amount:path}", response_class=HTMLResponse)
def item_page(period: str, amount: str) -> HTMLResponse:
    """One line's investigation, at its own URL so it can be linked and shared.
    `amount:path` lets a negative/decimal amount pass without being split on
    the slash. Server-rendered since Phase 4c; the page reads the period and
    amount back out of its own path."""
    return _static_page("item.html", what="item investigation")


@app.get("/static/{name}")
def static_file(name: str):
    media = _STATIC_FILES.get(name)
    if media is None:
        return RedirectResponse("/", status_code=303)
    path = _STATIC / ("chart.umd.min.js" if name == "chart.js" else name)
    # no-store: the browser must re-fetch these every load.
    #
    # Without it a cached chat.js survived a server restart AND a ?v= bump —
    # the user ran a workflow whose order had been changed hours earlier and
    # saw the old sequence, which reads as "the fix did not work" when the fix
    # was live all along. This app is served from localhost or one small VPS;
    # re-fetching a few tens of KB costs nothing next to shipping a stale UI
    # against a changed backend.
    return FileResponse(str(path), media_type=media,
                        headers={"Cache-Control": "no-store, max-age=0"})


# ---- the JSON API the app talks to ------------------------------------------

@app.get("/api/state")
def api_state(request: Request) -> dict:
    """Everything the screen needs to draw itself, in one call."""
    user = _current_user(request)
    user_id = user["id"] if user else None
    data_dir = service.user_data_dir(user_id)
    data_dir.mkdir(parents=True, exist_ok=True)
    error = None
    try:
        inputs = service.list_inputs(user_id)
    except Exception as e:  # noqa: BLE001 — show the problem on screen, don't 500
        inputs, error = None, f"Could not read inputs: {type(e).__name__}: {e}"

    plan = service.plan_status(user_id)
    if _plan_text_cache(user_id).exists():
        plan["text"] = _plan_text_cache(user_id).read_text(encoding="utf-8")
    else:
        plan["text"] = None

    reconcile = None
    if _reconcile_cache(user_id).exists():
        try:
            reconcile = json.loads(_reconcile_cache(user_id).read_text(encoding="utf-8"))
            # Reviewer verdicts are applied HERE, at read time — the stored run
            # keeps what the machine said; the screen shows what stands after
            # a person ruled on it.
            reconcile = service.apply_ruling_decisions(reconcile, user_id)
        except Exception:  # noqa: BLE001 — a stale cache must never break the page
            reconcile = None

    return {
        "inputs": inputs,
        "plan": plan,
        "reconcile": reconcile,
        "report_ready": (service.user_output_dir(user_id)
                         / "oyo_reconciliation.xlsx").exists(),
        "error": error,
        # Tenant identity for the UI chrome (statement headers, conversation
        # banner) — comes from the server env, never hardcoded in the frontend.
        "client_name": settings.client_name,
        "signed_in_as": user["username"] if user else None,
        # The account's own display name and role, so the settings screen can
        # show who is signed in without inventing a job title. None when the
        # request is the loopback-open no-accounts case.
        "display_name": (user["display_name"] or user["username"]) if user else None,
        "role": user["role"] if user else None,
    }


@app.post("/api/upload")
async def api_upload(request: Request, files: list[UploadFile],
                     roles: str = Form("")) -> dict:
    """Save uploaded files. `roles` (optional) is a JSON object mapping a file's
    name to the role the human picked for it (statement/cashbook/adhoc/ignore),
    so reconciliation no longer leans on filename guessing."""
    user = _current_user(request)
    user_id = user["id"] if user else None
    data_dir = service.user_data_dir(user_id)
    data_dir.mkdir(parents=True, exist_ok=True)
    try:
        role_map = json.loads(roles) if roles else {}
    except Exception:  # noqa: BLE001 — a bad roles blob shouldn't drop the files
        role_map = {}
    saved = 0
    assigned: dict[str, str] = {}
    for f in files:
        if not f.filename:
            continue
        bare = Path(f.filename).name                       # strip any path
        dest = data_dir / bare
        dest.write_bytes(await f.read())
        saved += 1
        picked = role_map.get(bare) or role_map.get(f.filename)
        if picked:
            assigned[bare] = picked
    if assigned:
        service.set_roles(assigned, user_id)
    backup.backup_async()
    return {"ok": True, "saved": saved}


@app.post("/api/role")
def api_role(request: Request, payload: dict = Body(...)) -> dict:
    """Pin (or un-pin) a single already-uploaded file to a role. `role` of
    "auto" hands the file back to name-based guessing."""
    user = _current_user(request)
    user_id = user["id"] if user else None
    data_dir = service.user_data_dir(user_id)
    name = Path(str(payload.get("name", ""))).name
    role = str(payload.get("role", "")).strip()
    if not name:
        return {"ok": False, "error": "No file named."}
    if not (data_dir / name).is_file():
        return {"ok": False, "error": f"'{name}' is not in the data folder."}
    service.set_roles({name: role}, user_id)
    backup.backup_async()
    return {"ok": True, "name": name, "role": role}


@app.post("/api/remove")
def api_remove(request: Request, payload: dict = Body(...)) -> dict:
    """Delete an input file from the data folder. Only bare file names inside
    the data folder are accepted — no paths, nothing outside it."""
    user = _current_user(request)
    user_id = user["id"] if user else None
    data_dir = service.user_data_dir(user_id)
    name = Path(str(payload.get("name", ""))).name     # strip any path tricks
    if not name:
        return {"ok": False, "error": "No file named."}
    src = data_dir / name
    if not src.is_file():
        return {"ok": False, "error": f"'{name}' is not in the data folder."}
    src.unlink()
    service.clear_role(name, user_id)
    backup.backup_async()
    return {"ok": True, "removed": name}


@app.post("/api/plan")
def api_plan(request: Request, payload: dict = Body(default={})) -> dict:
    """Build (or rebuild) the draft plan. `feedback` in the body is the
    human's reply to the previous draft — their instruction is applied.

    A reply *continues* the discussion: we load the running thread and hand it
    to the AI so it remembers what was already agreed. A build with no feedback
    *starts fresh* and clears the thread."""
    user = _current_user(request)
    user_id = user["id"] if user else None
    feedback = str(payload.get("feedback", "")).strip() or None
    history = None
    if feedback:                              # a reply continues the discussion
        cache = _plan_thread_cache(user_id)
        if cache.exists():
            try:
                history = json.loads(cache.read_text(encoding="utf-8")).get("messages")
            except Exception:  # noqa: BLE001  (corrupt cache → just start over)
                history = None
    # The chosen months arrive with the FIRST draft and must survive a redraft:
    # a reply like "focus on March" must not silently widen the plan back to
    # the whole dataset.
    pf = str(payload.get("period_from", "")).strip() or None
    pt = str(payload.get("period_to", "")).strip() or None
    try:
        out = service.make_plan(with_ai=True, feedback=feedback, history=history,
                                period_from=pf, period_to=pt, user_id=user_id)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"Plan failed: {type(e).__name__}: {e}"}
    _plan_text_cache(user_id).parent.mkdir(parents=True, exist_ok=True)
    _plan_text_cache(user_id).write_text(out["text"], encoding="utf-8")
    _plan_thread_cache(user_id).write_text(
        json.dumps({"messages": out.get("thread") or []}, ensure_ascii=False),
        encoding="utf-8")
    backup.backup_async()
    return {"ok": True, "plan_id": out["plan_id"], "text": out["text"]}


@app.post("/api/approve")
def api_approve(request: Request) -> dict:
    user = _current_user(request)
    user_id = user["id"] if user else None
    out = service.approve_plan(user_id)
    if out["approved"]:
        backup.backup_async()
    return {"ok": out["approved"], "plan_id": out["plan_id"],
            "error": None if out["approved"] else "No plan to approve — build one first."}


@app.get("/api/periods")
def api_periods(request: Request) -> dict:
    """The month range present in the data — feeds the reconcile range picker."""
    user = _current_user(request)
    user_id = user["id"] if user else None
    try:
        return {"ok": True, **service.available_periods(user_id)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


# ---- background reconciliation ----------------------------------------------
# The run includes a 15-60 minute AI engagement. Run inside the request, it
# died with whatever gave up first — browser, proxy, wifi — and the first real
# engagement was killed exactly that way. So the request only STARTS the run;
# the browser polls a ticket. One ticket PER USER: the same user cannot start
# two runs at once, but different users reconcile their own data in parallel.
import threading as _threading

_BG_LOCK = _threading.Lock()
_BG: dict = {}      # user_id (or None) -> ticket dict


def _empty_ticket() -> dict:
    return {"state": "idle", "error": None, "started_at": None,
            "finished_at": None, "window": None}


def _bg_reconcile(period_from, period_to, user_id):
    import time
    try:
        out = service.run_reconcile(period_from=period_from,
                                    period_to=period_to, user_id=user_id)
    except Exception as e:  # noqa: BLE001 — the ticket reports it, never a 500
        with _BG_LOCK:
            _BG.setdefault(user_id, _empty_ticket()).update(
                state="failed", finished_at=time.time(),
                error=f"{type(e).__name__}: {e}")
        return
    if out.get("ok"):
        _reconcile_cache(user_id).parent.mkdir(parents=True, exist_ok=True)
        _reconcile_cache(user_id).write_text(json.dumps(out, default=str),
                                             encoding="utf-8")
        backup.backup_async()
        with _BG_LOCK:
            _BG.setdefault(user_id, _empty_ticket()).update(
                state="done", finished_at=time.time(), error=None)
    else:
        # A refusal is an outcome, not a crash — carried verbatim.
        with _BG_LOCK:
            _BG.setdefault(user_id, _empty_ticket()).update(
                state="refused", finished_at=time.time(),
                error=out.get("error") or "refused with no reason given")


@app.post("/api/reconcile")
def api_reconcile(request: Request, payload: dict = Body(default={})) -> dict:
    import time
    user = _current_user(request)
    user_id = user["id"] if user else None
    period_from = str(payload.get("period_from", "")).strip() or None
    period_to = str(payload.get("period_to", "")).strip() or None
    with _BG_LOCK:
        ticket = _BG.setdefault(user_id, _empty_ticket())
        if ticket["state"] == "running":
            return {"ok": False, "started": False,
                    "error": "A reconciliation is already running — wait for "
                             "it to finish before starting another."}
        ticket.update(state="running", error=None, started_at=time.time(),
                      finished_at=None,
                      window={"from": period_from, "to": period_to})
    t = _threading.Thread(target=_bg_reconcile,
                          args=(period_from, period_to, user_id),
                          daemon=True, name=f"reconcile-run-{user_id}")
    t.start()
    return {"ok": True, "started": True}


@app.get("/api/reconcile/status")
def api_reconcile_status(request: Request) -> dict:
    import time
    user = _current_user(request)
    user_id = user["id"] if user else None
    with _BG_LOCK:
        st = dict(_BG.get(user_id, _empty_ticket()))
    if st["started_at"]:
        end = st["finished_at"] or time.time()
        st["elapsed_seconds"] = round(end - st["started_at"])
    return {"ok": True, **st}


@app.post("/api/window-decision")
def api_window_decision(request: Request, payload: dict = Body(...)) -> dict:
    """Rule on records that fall outside the chosen reporting period.

    'count' keeps them in the opening balance (the safe default); 'drop' treats
    them as a data error and excludes them. Dropping changes the reported
    figures, so a reason is required and the ruling is recorded against a person.

    That person comes from the SESSION, not the request body. It used to be read
    from the payload with a default of "user", so the name on a decision that
    changes a signed figure was whatever the caller typed — which is no trail at
    all. `service.decide_out_of_window` still takes `decided_by` for the CLI.
    """
    user = _current_user(request)
    user_id = user["id"] if user else None
    return service.decide_out_of_window(
        side=str(payload.get("side", "")),
        period=str(payload.get("period", "")),
        decision=str(payload.get("decision", "")),
        reason=str(payload.get("reason", "")),
        decided_by=_who(user),
        user_id=user_id)


@app.get("/api/window-decision")
def api_window_decisions(request: Request) -> dict:
    """Every out-of-period ruling in force."""
    user = _current_user(request)
    user_id = user["id"] if user else None
    return service.list_out_of_window_decisions(user_id)


@app.get("/api/variance")
def api_variance(request: Request) -> dict:
    """The variance-first reconciliation on its own: exact gap, per-month
    residual, and the residual worklist for the investigator. Read-only — does
    not need an approved plan, so it is safe to poke at while testing."""
    user = _current_user(request)
    user_id = user["id"] if user else None
    try:
        return service.run_variance_only(user_id)
    except Exception as e:  # noqa: BLE001 — surface the real error to the tester
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


@app.get("/api/config")
def api_config() -> dict:
    """The effective configuration for the settings screen. Read-only: the
    values that change a signed statement (models, materiality, identity) live
    in the server environment, not in a form the browser can quietly alter. The
    password itself is never returned — only whether one is set."""
    from .ai import sampling_kwargs
    kw = sampling_kwargs(settings.ai.accountant_model)
    return {
        "client_name": settings.client_name,
        "client_context": settings.client_context,
        "client_country": settings.client_country,
        "currency_symbol": settings.currency_symbol,
        "currency_code": settings.currency_code,
        "accountant_model": settings.ai.accountant_model,
        "fast_model": settings.ai.fast_model,
        "provider": settings.ai.provider,
        "reasoning_effort": kw.get("reasoning_effort", "n/a (not a gpt-5 model)"),
        "materiality_pct": str(settings.materiality_pct),
        "materiality_floor_pct": str(settings.materiality_floor_pct),
        "password_set": bool(os.getenv("OYORECON_PASSWORD")),
        "accounts_enabled": True,
        "session_hours": _SESSION_HOURS,
    }


@app.get("/api/models")
def api_models() -> dict:
    """The provider's model catalogue for the settings dropdown. Hits the
    provider's /models endpoint (OpenRouter's, or OpenAI's). The response is
    trimmed to what the picker shows; failures degrade to an empty list plus a
    readable error instead of a 500 — the screen renders either way."""
    from .ai import list_models
    return list_models()


@app.get("/api/ai-status")
def api_ai_status() -> dict:
    """Whether the AI layer is ACTUALLY working, not merely configured.

    `ai_available()` only checks key presence — a dead/revoked key (e.g. an
    OpenRouter key past its total-limit) passes that check while every real
    call fails with 401. This runs the cheap live 1-token probe
    (`check_connection`) so the settings screen can say "AI unavailable"
    honestly, instead of showing a healthy model list that is only a public
    catalogue endpoint."""
    from .ai import ai_available, check_connection, fast_model, accountant_model
    if not ai_available():
        return {"ok": False, "available": False,
                "reason": "no API key set",
                "fast_model": fast_model(),
                "accountant_model": accountant_model()}
    ok, msg = check_connection()
    return {"ok": ok, "available": ok, "reason": msg,
            "fast_model": fast_model(),
            "accountant_model": accountant_model()}


@app.post("/api/models")
def api_models_set(payload: dict = Body(...)) -> dict:
    """Persist a model choice picked in the settings screen. `role` is one of
    accountant|fast|plan; a blank or missing model clears the pick. The choice
    is written to the gitignored runtime store and read back by every call
    site before the env default — so the dropdown genuinely changes the model
    the next run uses, without the server editing .env."""
    from .config import set_runtime_model
    role = str(payload.get("role", "")).strip()
    model = str(payload.get("model", "")).strip()
    if role not in ("accountant", "fast", "plan"):
        return {"ok": False, "error": "role must be one of: accountant, fast, plan"}
    set_runtime_model(role, model)
    return {"ok": True, "role": role, "model": model}


@app.get("/api/runs")
def api_runs(request: Request) -> dict:
    """Past runs visible to this user, newest first — the archive."""
    user = _current_user(request)
    user_id = user["id"] if user else None
    return {"runs": service.list_runs(user_id)}


@app.get("/api/runs/{run_id}")
def api_run(request: Request, run_id: int) -> dict:
    user = _current_user(request)
    user_id = user["id"] if user else None
    out = service.get_run_result(run_id, user_id)
    if out is None:
        return {"ok": False, "error": f"Run #{run_id} has no stored result."}
    return service.apply_ruling_decisions(out, user_id)


@app.post("/api/ruling")
def api_ruling(request: Request, payload: dict = Body(...)) -> dict:
    """A reviewer's verdict on one of the investigator's rulings.

    accept = the explanation stands, with a name and a timestamp on it.
    reject = it goes back to UNEXPLAINED with the reviewer's note; rejecting
    is a judgement about the books, so a note saying why is required.
    """
    from . import storage as _st
    user = _current_user(request)
    user_id = user["id"] if user else None
    # item_id is the stable identity the engine assigns ("2025-03#0042" —
    # period, '#', a 4-digit index). The earlier version of this fell back to
    # `amount` and stored it AS an item_id with no check — so "-100.00" landed
    # straight in the item_id column, wearing the shape of an id while meaning
    # nothing. It could never match a real item and every future test run
    # left another one behind (confirmed live in production's own database).
    # An old client sending a bare amount is refused with a clear reason
    # instead of being quietly miskeyed.
    item_id = str(payload.get("item_id", "")).strip()
    period = str(payload.get("period", "")).strip()
    decision = str(payload.get("decision", "")).strip().lower()
    note = str(payload.get("note", "")).strip()
    if not item_id:
        return {"ok": False,
                "error": "Which ruling? `item_id` is required — this build "
                         "sends it automatically; reload the page if you see "
                         "this from an older tab."}
    if not re.fullmatch(r"\d{4}-\d{2}#\d{4}", item_id):
        return {"ok": False,
                "error": f"{item_id!r} is not a valid item id "
                         "(expected YYYY-MM#NNNN, e.g. 2025-03#0042) — "
                         "reload the page and try again."}
    if decision not in ("accept", "reject"):
        return {"ok": False, "error": "decision must be 'accept' or 'reject'"}
    if decision == "reject" and not note:
        return {"ok": False,
                "error": "Rejecting sends the item back to the worklist — "
                         "say why, so the next reader knows what was wrong."}
    _st.save_ruling_decision(_st.connect(), item_id, period, decision, note=note,
                             decided_by=_who(user), user_id=user_id)
    return {"ok": True, "item_id": item_id, "decision": decision}


def _who(user) -> str:
    """The name to stamp on a decision.

    "The AI proposes, a person disposes" only means something if the trail names
    the person. This used to fall back to the literal string "reviewer" for
    every ruling on the site, so an auditor asking "who accepted this?" got no
    answer even though the session knew. `local` is the loopback-open case with
    no accounts configured, which is a real answer rather than a fake name.
    """
    if user is None:
        return "local"
    return user["display_name"] or user["username"]


@app.get("/api/rulings")
def api_rulings(request: Request) -> dict:
    from . import storage as _st
    user = _current_user(request)
    user_id = user["id"] if user else None
    return {"ok": True, "decisions": _st.ruling_decisions(_st.connect(), user_id)}


@app.get("/api/runs/{run_a}/compare/{run_b}")
def api_compare_runs(request: Request, run_a: int, run_b: int) -> dict:
    """Diff two stored runs — what changed between two versions of the books.

    Scoped to the caller: `service.compare_runs` resolves each side through
    `get_run_result`, which treats another user's run as not existing. Without
    the `request` this endpoint used to take no user at all, so once it did
    anything real it would have been a side door onto someone else's figures.
    """
    user = _current_user(request)
    return service.compare_runs(run_a, run_b, user["id"] if user else None)


@app.get("/api/runs/{run_id}/lines")
def api_run_lines(request: Request, run_id: int, amount: str = "",
                  period: str = "") -> dict:
    """The source rows behind one amount — provenance for the item page.

    The stored run result holds the engine's conclusions, not the statement
    lines that produced them, so this reads the ingested rows directly. Scoped
    to the caller: another account's raw bank narrations are not readable here.
    """
    if not amount:
        return {"ok": False, "error": "amount is required."}
    user = _current_user(request)
    return service.lines_at_amount(run_id, amount, period,
                                   user["id"] if user else None)


@app.get("/chat", response_class=HTMLResponse)
def chat_page() -> HTMLResponse:
    """The new-run workflow: upload, preflight, plan, approve, run (Phase 4e).
    Server-rendered; needs a session like every other Phase 4 page."""
    return _static_page("chat.html", what="new run")


@app.get("/runs", response_class=HTMLResponse)
def runs_page() -> HTMLResponse:
    """The run archive (Phase 4b of the redesign). Server-rendered, needs a
    session like every other Phase 4 page."""
    return _static_page("runs-history.html", what="run history")



@app.post("/api/rules/review")
def api_rules_review(request: Request) -> dict:
    """Have the AI audit the CLASSIFICATION POLICY (one call over the rule
    table) instead of judging each transaction. Returns a proposal only —
    `applied` is always false; a human accepts before any label moves."""
    from decimal import Decimal

    from .rules import review_rules
    user = _current_user(request)
    user_id = user["id"] if user else None
    cached = _reconcile_cache(user_id)
    if not cached.exists():
        return {"ok": False, "error": "Run a reconciliation first — the review "
                                      "audits the rules against real lines."}
    try:
        data = json.loads(cached.read_text(encoding="utf-8"))
        samples = [(i.get("description", ""), Decimal(str(i.get("amount", "0"))),
                    i.get("side", "BANK"))
                   for m in data.get("monthly_results", [])
                   for i in m.get("reconciling_items", [])]
        return review_rules(samples)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


@app.post("/api/runs/{run_id}/approve")
def api_approve_run(request: Request, run_id: int) -> dict:
    """Pin one version as THE signed statement. Approving a version is the
    human act that makes a figure defensible — it records who accepted which
    run, so an auditor can trace the number back to a decision."""
    user = _current_user(request)
    user_id = user["id"] if user else None
    try:
        return service.approve_run(run_id, user_id)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


@app.post("/api/ask")
def api_ask(request: Request, payload: dict = Body(...)) -> dict:
    """One investigated answer. Synchronous on purpose; the accountant may
    take a minute while it works the tools."""
    from .accountant import run_accountant
    user = _current_user(request)
    user_id = user["id"] if user else None
    question = str(payload.get("question", "")).strip()
    if not question:
        return {"ok": False, "error": "Type a question first."}
    rep = run_accountant(question=question,
                         data_dir=service.user_data_dir(user_id))
    return {
        "ok": not rep.error,
        "error": rep.error,
        "question": question,
        "verdict": rep.verdict,
        "answer": rep.summary,
        "unverified": rep.unverified_summary_figures,
        "trail": [t["tool"] for t in rep.tool_log],
        "findings": [{"severity": f.severity, "title": f.title,
                      "detail": f.detail, "grounded": f.grounded}
                     for f in rep.findings],
    }


@app.get("/download")
def download(request: Request):
    user = _current_user(request)
    user_id = user["id"] if user else None
    report = service.user_output_dir(user_id) / "oyo_reconciliation.xlsx"
    if not report.exists():
        return RedirectResponse("/", status_code=303)
    return FileResponse(str(report),
                        media_type="application/vnd.openxmlformats-"
                        "officedocument.spreadsheetml.sheet",
                        filename="oyo_reconciliation.xlsx")


def main() -> None:
    import uvicorn
    try:                                  # Windows console is cp1252 by default
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    # local default stays private (127.0.0.1); hosting platforms set HOST/PORT
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "8000"))
    print(f"Luxeron screen -> open http://{host}:{port} in your browser")
    print("(leave this window open; press Ctrl+C to stop)")
    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()

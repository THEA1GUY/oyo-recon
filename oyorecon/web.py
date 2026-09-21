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
from urllib.parse import quote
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
    # Carry where they were going. _login_html() has always echoed `next` into a
    # hidden field and the POST handler has always honoured it — but this
    # redirect dropped it, so the whole mechanism was dead: a session expiring
    # on /settings sent you to the dashboard after signing back in, not back to
    # the page you were reading. Only same-origin relative paths, and the query
    # is dropped: everything a page needs is in its path.
    dest = "/login"
    if path.startswith("/") and not path.startswith("//"):
        dest += "?next=" + quote(path, safe="/")
    return RedirectResponse(dest, status_code=303)


# Registered AFTER _require_login so it is the OUTERMOST middleware — it wraps
# every response, including the early 401/303/503 that _require_login returns
# before it ever calls through.
@app.middleware("http")
async def _no_store_api(request: Request, call_next):
    """The JSON API carries live workflow state (is the plan approved? is a run
    finished?). A browser that heuristically caches a GET /api/state then serves
    the stale copy makes an action look like it did nothing — the toast fires,
    the screen never updates. Stamp every /api response as uncacheable."""
    resp = await call_next(request)
    if request.url.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store, max-age=0"
    return resp


def _login_html(next_path: str = "") -> str:
    """The sign-in page, branded for whichever tenant this deployment serves.

    Read from static/login.html since Phase 4h — it shares luxeron.css with the
    rest of the app, so the door and the room finally match. The two
    placeholders and the escaping contract are unchanged, so every existing call
    site (including the 429 path, which substitutes <!--ERR-->) still works.

    `next_path` is echoed into a hidden field so a successful sign-in returns the
    user where they were. It is escaped and only accepted as a same-origin
    relative path, so it can never become an open redirect or inject markup.
    """
    safe_next = next_path if (next_path.startswith("/")
                              and not next_path.startswith("//")) else ""
    page = (_STATIC / "login.html")
    raw = (page.read_text(encoding="utf-8") if page.exists()
           else "<!doctype html><meta charset=utf-8><title>Sign in</title>"
                "<p>The sign-in page is not installed on this server "
                "(<code>static/login.html</code> is missing).</p>")
    return (raw.replace("{org}", escape(settings.org_title))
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
        return HTMLResponse(_login_html(next).replace(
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
    # Re-render carrying `next`. Dropping it here would undo the bounce fix for
    # everyone who mistypes: expire on /settings, fumble the password once, and
    # the second — correct — attempt would land on the dashboard instead of the
    # page you were reading. `_login_html` re-validates it either way.
    return HTMLResponse(_login_html(next).replace(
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
# only these files are ever served — no path tricks. Phase 5 deleted the old
# SPA (app.js/app.css/chat.js/chat.css/index.html) and, with it, the only
# markup that ever loaded status.js or the bundled Chart.js — the redesign has
# no charts — so those came out of the allowlist too.
_STATIC_FILES = {
    "luxeron.css": "text/css",
    "luxeron.js": "application/javascript",
    "logo.png": "image/png",
}


def _reconcile_cache(user_id: int | None = None) -> Path:
    return service.user_output_dir(user_id) / "_last_reconcile.json"


def _plan_text_cache(user_id: int | None = None) -> Path:
    return service.user_output_dir(user_id) / "_last_plan.txt"


def _plan_thread_cache(user_id: int | None = None) -> Path:
    """The running plan discussion (JSON) so replies build on earlier rounds."""
    return service.user_output_dir(user_id) / "_plan_thread.json"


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
    # The marketing page is `marketing.html`, not `index.html`: the redesign's
    # source keeps the public landing under `index.html` in `frontend-v2/src/`,
    # but it ships here under an unambiguous name.
    return _static_page("marketing.html", what="home")


@app.get("/report")
def report_page() -> RedirectResponse:
    """`/report` was the old SPA's year-report surface. The redesign folded that
    role into the dashboard at "/", with `/month/{period}` and `/item/...` as
    the drill-downs, so there is no separate report page any more. The route is
    kept as a redirect because links and bookmarks to it still exist, and the
    nav's "Report" tab was removed in the same change. Auth still applies: an
    unsigned request is bounced to `/login?next=/report` by the middleware
    first, and lands here — then on "/" — after signing in."""
    return RedirectResponse("/", status_code=303)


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
    path = _STATIC / name
    # no-store: the browser must re-fetch these every load.
    #
    # Without it a cached asset survived a server restart AND a ?v= bump — the
    # user ran a workflow whose order had been changed hours earlier and saw
    # the old sequence, which reads as "the fix did not work" when the fix was
    # live all along. This app is served from localhost or one small VPS;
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
        # Which step the run is on and what is locked — the ONE thing the
        # workflow UI reads to decide what is active, instead of inferring it
        # from "are there files / is there a plan / is there a result".
        "workflow": service.workflow_state(user_id),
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


_FILES_LOCKED = {
    "ok": False, "locked": True,
    "error": "This run's plan is already built, so its files are locked. "
             "Start a new run, or unlock the file step (that discards the "
             "current plan).",
}


def _files_editable(user_id) -> bool:
    return service.workflow_state(user_id).get("can_edit_files", True)


@app.post("/api/new-run")
def api_new_run(request: Request) -> dict:
    """Archive the run in progress and clear the workspace so the next one
    starts from nothing. The UI asks for confirmation first when there is
    anything to lose."""
    user = _current_user(request)
    return service.start_new_run(user["id"] if user else None)


@app.post("/api/unlock")
def api_unlock(request: Request) -> dict:
    """Re-open the file step after planning — drops the plan and returns the
    run to draft."""
    user = _current_user(request)
    return service.unlock_files(user["id"] if user else None)


@app.post("/api/upload")
async def api_upload(request: Request, files: list[UploadFile],
                     roles: str = Form("")) -> dict:
    """Save uploaded files. `roles` (optional) is a JSON object mapping a file's
    name to the role the human picked for it (statement/cashbook/adhoc/ignore),
    so reconciliation no longer leans on filename guessing."""
    user = _current_user(request)
    user_id = user["id"] if user else None
    if not _files_editable(user_id):
        return _FILES_LOCKED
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
    if not _files_editable(user_id):
        return _FILES_LOCKED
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
    if not _files_editable(user_id):
        return _FILES_LOCKED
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


@app.post("/api/remove-all")
def api_remove_all(request: Request) -> dict:
    """Clear every uploaded input file at once, and drop the role pins with
    them. Only touches real input files in the user's own data folder — the
    roles sidecar and Excel lock/temp files are removed too; nothing else."""
    import glob

    from .pipeline import ROLES_FILE

    user = _current_user(request)
    user_id = user["id"] if user else None
    if not _files_editable(user_id):
        return _FILES_LOCKED
    data_dir = service.user_data_dir(user_id)
    removed = []
    for f in glob.glob(str(data_dir / "*")):
        p = Path(f)
        if p.is_dir():
            continue
        try:
            p.unlink()
            if p.name != ROLES_FILE:
                removed.append(p.name)
        except OSError:
            pass
    backup.backup_async()
    return {"ok": True, "removed": removed, "count": len(removed)}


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


@app.get("/api/instructions")
def api_instructions_list(request: Request) -> dict:
    """Standing instructions saved for this user's data folder -- applies to
    every future run until disabled, not just the current one."""
    user = _current_user(request)
    user_id = user["id"] if user else None
    return {"ok": True, "instructions": service.list_custom_instructions(user_id)}


@app.post("/api/instructions")
def api_instructions_add(request: Request, payload: dict = Body(...)) -> dict:
    """Add one. Routed by Jev into investigation_note or jev_classifier (see
    service.add_custom_instruction) -- never blocks on Jev being unavailable."""
    user = _current_user(request)
    user_id = user["id"] if user else None
    return service.add_custom_instruction(str(payload.get("text", "")), user_id)


@app.post("/api/instructions/{instruction_id}/disable")
def api_instructions_disable(instruction_id: int, request: Request) -> dict:
    user = _current_user(request)
    user_id = user["id"] if user else None
    return service.set_custom_instruction_active(instruction_id, False, user_id)


@app.post("/api/instructions/{instruction_id}/enable")
def api_instructions_enable(instruction_id: int, request: Request) -> dict:
    user = _current_user(request)
    user_id = user["id"] if user else None
    return service.set_custom_instruction_active(instruction_id, True, user_id)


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
            "finished_at": None, "window": None, "progress": None}


def _bg_reconcile(period_from, period_to, user_id):
    import time

    def on_progress(p: dict) -> None:
        # The deterministic reconcile is done by the time the AI investigator
        # starts (it runs last, see service._investigate) — so a poller
        # watching this ticket sees "running" with no detail for however
        # long that step takes, then this starts filling in per tool call
        # instead of jumping straight to "done" with the whole report.
        #
        # "jev_summary" (what the deterministic+Jev pass auto-resolved, fired
        # once, before the AI's own loop starts) and "tool_call" (the AI's
        # per-turn progress, fired repeatedly) are kept as separate keys, not
        # one overwriting field — a human reviewing what Jev did should not
        # have that summary vanish the instant the AI's own timeline starts
        # updating.
        with _BG_LOCK:
            ticket = _BG.setdefault(user_id, _empty_ticket())
            prog = dict(ticket.get("progress") or {})
            prog["jev" if p.get("kind") == "jev_summary" else "investigation"] = p
            ticket["progress"] = prog

    try:
        out = service.run_reconcile(period_from=period_from,
                                    period_to=period_to, user_id=user_id,
                                    on_progress=on_progress)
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
                      finished_at=None, progress=None,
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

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

import hashlib
import hmac
import json
import os
import re
import sys
from pathlib import Path

from fastapi import Body, FastAPI, Form, Request, UploadFile
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse,
                               RedirectResponse)

from . import backup, service
from .config import settings

app = FastAPI(title="Luxeron")


@app.on_event("startup")
def _restore_after_restart() -> None:
    # ephemeral hosting: a fresh disk gets the last backup pulled back down
    backup.restore_if_fresh()


# ---- password gate -----------------------------------------------------------
# Set OYORECON_PASSWORD to require sign-in. Unset is tolerated ONLY for a
# loopback connection on your own PC; anything arriving over a network with no
# password set is refused outright.
#
# It used to be unset = open to everyone, with a comment saying a password was
# "mandatory for any hosted deploy" — but nothing enforced it. A .env that lost
# one line would have served real bank records to the whole internet, and looked
# completely normal doing it. The rule is now enforced, not documented.

_SESSION_HOURS = 12
_MAX_FAILURES = 8            # per window, per client
_LOCKOUT_SECONDS = 300
_failures: dict = {}         # client -> [count, first_attempt_ts]


def _auth_token(pw: str, expires: int | None = None) -> str:
    """The session cookie: an expiry, signed under the password.

    The expiry is INSIDE the signature. The old token was a pure function of the
    password, so it was the same string forever — max_age only asked the browser
    to forget it, and a copied cookie stayed valid until the password itself
    changed. Now the server can tell an expired cookie from a live one.
    """
    import time
    exp = expires if expires is not None else int(time.time()) + _SESSION_HOURS * 3600
    sig = hmac.new(pw.encode(), f"oyorecon-auth-v2|{exp}".encode(),
                   hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def _token_valid(tok: str, pw: str) -> bool:
    """True only for a well-formed, correctly signed, unexpired token."""
    import time
    exp_s, _, _sig = tok.partition(".")
    if not exp_s.isdigit() or not _sig:
        return False
    exp = int(exp_s)
    if exp < int(time.time()):
        return False
    return hmac.compare_digest(tok, _auth_token(pw, expires=exp))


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


@app.middleware("http")
async def _require_login(request: Request, call_next):
    pw = os.getenv("OYORECON_PASSWORD")
    path = request.url.path
    if path == "/login" or path.startswith("/static/"):
        return await call_next(request)
    if not pw:
        if _is_loopback(request):
            return await call_next(request)     # your own PC, no gate needed
        # Fail CLOSED. Refusing is recoverable; leaking bank records is not.
        return JSONResponse(
            {"ok": False, "error": "This deployment has no OYORECON_PASSWORD set. "
                                   "Remote access is refused until one is configured."},
            status_code=503)
    tok = request.cookies.get("oyorecon_auth", "")
    if _token_valid(tok, pw):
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
    from html import escape
    safe_next = next_path if (next_path.startswith("/")
                              and not next_path.startswith("//")) else ""
    return (_LOGIN_HTML.replace("{org}", settings.org_title)
            .replace("<!--NEXT-->", escape(safe_next, quote=True)))


@app.get("/login", response_class=HTMLResponse)
def login_page(next: str = "") -> str:
    return _login_html(next)


@app.post("/login")
def login(request: Request, password: str = Form(...),
          next: str = Form("")):
    pw = os.getenv("OYORECON_PASSWORD")
    who = (request.headers.get("x-forwarded-for", "").split(",")[0].strip()
           or (request.client.host if request.client else "?"))
    if _rate_limited(who):
        return HTMLResponse(_login_html().replace(
            "<!--ERR-->", "<p class='err'>Too many attempts — wait a few minutes.</p>"),
            status_code=429)
    if pw and hmac.compare_digest(password, pw):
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
        r.set_cookie("oyorecon_auth", _auth_token(pw), httponly=True,
                     samesite="lax", secure=https,
                     max_age=60 * 60 * _SESSION_HOURS)
        return r
    _note_failure(who)
    return HTMLResponse(_login_html().replace(
        "<!--ERR-->", "<p class='err'>Wrong password — try again.</p>"),
        status_code=401)

_STATIC = Path(__file__).parent / "static"
# only these files are ever served — no path tricks
_STATIC_FILES = {
    "app.css": "text/css",
    "app.js": "application/javascript",
    "chat.css": "text/css",
    "chat.js": "application/javascript",
    "status.js": "application/javascript",
    "chart.js": "application/javascript",
}


def _reconcile_cache() -> Path:
    return settings.output_dir / "_last_reconcile.json"


def _plan_text_cache() -> Path:
    return settings.output_dir / "_last_plan.txt"


def _plan_thread_cache() -> Path:
    """The running plan discussion (JSON) so replies build on earlier rounds."""
    return settings.output_dir / "_plan_thread.json"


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
def home() -> HTMLResponse:
    return _spa()


@app.get("/report", response_class=HTMLResponse)
def report_page() -> HTMLResponse:
    """The dashboard now lives at its own URL: the conversation is the front
    door at "/", and the report is what a run produces. Same SPA — the browser
    reads the path and renders that surface — so a hard refresh still lands on
    the report instead of bouncing to the chat."""
    return _spa()


@app.get("/month/{period}", response_class=HTMLResponse)
def month_page(period: str) -> HTMLResponse:
    """A month statement owns a real URL, so it survives a hard refresh and can
    be sent to an auditor. The page is the same SPA; the browser reads the path
    and renders that month."""
    return _spa()


@app.get("/settings", response_class=HTMLResponse)
def settings_page() -> HTMLResponse:
    """Settings is a client surface of the same SPA; served so a hard refresh
    or a bookmarked /settings lands correctly instead of 404."""
    return _spa()


@app.get("/item/{period}/{amount:path}", response_class=HTMLResponse)
def item_page(period: str, amount: str) -> str:
    """One line's investigation, at its own URL so it can be linked and shared.
    Same SPA — the browser reads the path and renders that item. `amount:path`
    lets a negative/decimal amount pass without being split on the slash."""
    return _spa()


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
def api_state() -> dict:
    """Everything the screen needs to draw itself, in one call."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    error = None
    try:
        inputs = service.list_inputs()
    except Exception as e:  # noqa: BLE001 — show the problem on screen, don't 500
        inputs, error = None, f"Could not read inputs: {type(e).__name__}: {e}"

    plan = service.plan_status()
    if _plan_text_cache().exists():
        plan["text"] = _plan_text_cache().read_text(encoding="utf-8")
    else:
        plan["text"] = None

    reconcile = None
    if _reconcile_cache().exists():
        try:
            reconcile = json.loads(_reconcile_cache().read_text(encoding="utf-8"))
            # Reviewer verdicts are applied HERE, at read time — the stored run
            # keeps what the machine said; the screen shows what stands after
            # a person ruled on it.
            reconcile = service.apply_ruling_decisions(reconcile)
        except Exception:  # noqa: BLE001 — a stale cache must never break the page
            reconcile = None

    return {
        "inputs": inputs,
        "plan": plan,
        "reconcile": reconcile,
        "report_ready": (settings.output_dir / "oyo_reconciliation.xlsx").exists(),
        "error": error,
    }


@app.post("/api/upload")
async def api_upload(files: list[UploadFile],
                     roles: str = Form("")) -> dict:
    """Save uploaded files. `roles` (optional) is a JSON object mapping a file's
    name to the role the human picked for it (statement/cashbook/adhoc/ignore),
    so reconciliation no longer leans on filename guessing."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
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
        dest = settings.data_dir / bare
        dest.write_bytes(await f.read())
        saved += 1
        picked = role_map.get(bare) or role_map.get(f.filename)
        if picked:
            assigned[bare] = picked
    if assigned:
        service.set_roles(assigned)
    backup.backup_async()
    return {"ok": True, "saved": saved}


@app.post("/api/role")
def api_role(payload: dict = Body(...)) -> dict:
    """Pin (or un-pin) a single already-uploaded file to a role. `role` of
    "auto" hands the file back to name-based guessing."""
    name = Path(str(payload.get("name", ""))).name
    role = str(payload.get("role", "")).strip()
    if not name:
        return {"ok": False, "error": "No file named."}
    if not (settings.data_dir / name).is_file():
        return {"ok": False, "error": f"'{name}' is not in the data folder."}
    service.set_roles({name: role})
    backup.backup_async()
    return {"ok": True, "name": name, "role": role}


@app.post("/api/remove")
def api_remove(payload: dict = Body(...)) -> dict:
    """Delete an input file from the data folder. Only bare file names inside
    the data folder are accepted — no paths, nothing outside it."""
    name = Path(str(payload.get("name", ""))).name     # strip any path tricks
    if not name:
        return {"ok": False, "error": "No file named."}
    src = settings.data_dir / name
    if not src.is_file():
        return {"ok": False, "error": f"'{name}' is not in the data folder."}
    src.unlink()
    service.clear_role(name)
    backup.backup_async()
    return {"ok": True, "removed": name}


@app.post("/api/plan")
def api_plan(payload: dict = Body(default={})) -> dict:
    """Build (or rebuild) the draft plan. `feedback` in the body is the
    human's reply to the previous draft — their instruction is applied.

    A reply *continues* the discussion: we load the running thread and hand it
    to the AI so it remembers what was already agreed. A build with no feedback
    *starts fresh* and clears the thread."""
    feedback = str(payload.get("feedback", "")).strip() or None
    history = None
    if feedback:                              # a reply continues the discussion
        cache = _plan_thread_cache()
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
                                period_from=pf, period_to=pt)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"Plan failed: {type(e).__name__}: {e}"}
    _plan_text_cache().parent.mkdir(parents=True, exist_ok=True)
    _plan_text_cache().write_text(out["text"], encoding="utf-8")
    _plan_thread_cache().write_text(
        json.dumps({"messages": out.get("thread") or []}, ensure_ascii=False),
        encoding="utf-8")
    backup.backup_async()
    return {"ok": True, "plan_id": out["plan_id"], "text": out["text"]}


@app.post("/api/approve")
def api_approve() -> dict:
    out = service.approve_plan()
    if out["approved"]:
        backup.backup_async()
    return {"ok": out["approved"], "plan_id": out["plan_id"],
            "error": None if out["approved"] else "No plan to approve — build one first."}


@app.get("/api/periods")
def api_periods() -> dict:
    """The month range present in the data — feeds the reconcile range picker."""
    try:
        return {"ok": True, **service.available_periods()}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


# ---- background reconciliation ----------------------------------------------
# The run includes a 15-60 minute AI engagement. Run inside the request, it
# died with whatever gave up first — browser, proxy, wifi — and the first real
# engagement was killed exactly that way. So the request only STARTS the run;
# the browser polls a ticket. One run at a time: one shared SQLite, one
# operator, and two concurrent engagements would double-spend on the same books.
import threading as _threading

_BG_LOCK = _threading.Lock()
_BG: dict = {"state": "idle", "error": None, "started_at": None,
             "finished_at": None, "window": None}


def _bg_reconcile(period_from, period_to):
    import time
    try:
        out = service.run_reconcile(period_from=period_from, period_to=period_to)
    except Exception as e:  # noqa: BLE001 — the ticket reports it, never a 500
        with _BG_LOCK:
            _BG.update(state="failed", finished_at=time.time(),
                       error=f"{type(e).__name__}: {e}")
        return
    if out.get("ok"):
        _reconcile_cache().parent.mkdir(parents=True, exist_ok=True)
        _reconcile_cache().write_text(json.dumps(out, default=str),
                                      encoding="utf-8")
        backup.backup_async()
        with _BG_LOCK:
            _BG.update(state="done", finished_at=time.time(), error=None)
    else:
        # A refusal is an outcome, not a crash — carried verbatim.
        with _BG_LOCK:
            _BG.update(state="refused", finished_at=time.time(),
                       error=out.get("error") or "refused with no reason given")


@app.post("/api/reconcile")
def api_reconcile(payload: dict = Body(default={})) -> dict:
    import time
    period_from = str(payload.get("period_from", "")).strip() or None
    period_to = str(payload.get("period_to", "")).strip() or None
    with _BG_LOCK:
        if _BG["state"] == "running":
            return {"ok": False, "started": False,
                    "error": "A reconciliation is already running — wait for "
                             "it to finish before starting another."}
        _BG.update(state="running", error=None, started_at=time.time(),
                   finished_at=None,
                   window={"from": period_from, "to": period_to})
    t = _threading.Thread(target=_bg_reconcile, args=(period_from, period_to),
                          daemon=True, name="reconcile-run")
    t.start()
    return {"ok": True, "started": True}


@app.get("/api/reconcile/status")
def api_reconcile_status() -> dict:
    import time
    with _BG_LOCK:
        st = dict(_BG)
    if st["started_at"]:
        end = st["finished_at"] or time.time()
        st["elapsed_seconds"] = round(end - st["started_at"])
    return {"ok": True, **st}


@app.post("/api/window-decision")
def api_window_decision(payload: dict = Body(...)) -> dict:
    """Rule on records that fall outside the chosen reporting period.

    'count' keeps them in the opening balance (the safe default); 'drop' treats
    them as a data error and excludes them. Dropping changes the reported
    figures, so a reason is required and the ruling is recorded against a person.
    """
    return service.decide_out_of_window(
        side=str(payload.get("side", "")),
        period=str(payload.get("period", "")),
        decision=str(payload.get("decision", "")),
        reason=str(payload.get("reason", "")),
        decided_by=str(payload.get("decided_by", "user")))


@app.get("/api/window-decision")
def api_window_decisions() -> dict:
    """Every out-of-period ruling in force."""
    return service.list_out_of_window_decisions()


@app.get("/api/variance")
def api_variance() -> dict:
    """The variance-first reconciliation on its own: exact gap, per-month
    residual, and the residual worklist for the investigator. Read-only — does
    not need an approved plan, so it is safe to poke at while testing."""
    try:
        return service.run_variance_only()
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
        "reasoning_effort": kw.get("reasoning_effort", "n/a (not a gpt-5 model)"),
        "materiality_pct": str(settings.materiality_pct),
        "materiality_floor_pct": str(settings.materiality_floor_pct),
        "password_set": bool(os.getenv("OYORECON_PASSWORD")),
        "session_hours": _SESSION_HOURS,
    }


@app.get("/api/runs")
def api_runs() -> dict:
    """Past runs, newest first — the archive."""
    return {"runs": service.list_runs()}


@app.get("/api/runs/{run_id}")
def api_run(run_id: int) -> dict:
    out = service.get_run_result(run_id)
    if out is None:
        return {"ok": False, "error": f"Run #{run_id} has no stored result."}
    return service.apply_ruling_decisions(out)


@app.post("/api/ruling")
def api_ruling(payload: dict = Body(...)) -> dict:
    """A reviewer's verdict on one of the investigator's rulings.

    accept = the explanation stands, with a name and a timestamp on it.
    reject = it goes back to UNEXPLAINED with the reviewer's note; rejecting
    is a judgement about the books, so a note saying why is required.
    """
    from . import storage as _st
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
    _st.save_ruling_decision(_st.connect(), item_id, period, decision, note=note)
    return {"ok": True, "item_id": item_id, "decision": decision}


@app.get("/api/rulings")
def api_rulings() -> dict:
    from . import storage as _st
    return {"ok": True, "decisions": _st.ruling_decisions(_st.connect())}


@app.get("/api/runs/{run_a}/compare/{run_b}")
def api_compare_runs(run_a: int, run_b: int) -> dict:
    """Diff two runs. Being reworked for the variance-first engine (it compared
    the retired matching runs); returns a clear notice until then rather than a
    stale comparison."""
    return {"ok": False,
            "error": "Run comparison is being rebuilt for the variance-first "
                     "engine and is temporarily unavailable."}


@app.post("/api/rules/review")
def api_rules_review() -> dict:
    """Have the AI audit the CLASSIFICATION POLICY (one call over the rule
    table) instead of judging each transaction. Returns a proposal only —
    `applied` is always false; a human accepts before any label moves."""
    from decimal import Decimal

    from .rules import review_rules
    cached = _reconcile_cache()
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
def api_approve_run(run_id: int) -> dict:
    """Pin one version as THE signed statement. Approving a version is the
    human act that makes a figure defensible — it records who accepted which
    run, so an auditor can trace the number back to a decision."""
    try:
        return service.approve_run(run_id)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


@app.post("/api/ask")
def api_ask(payload: dict = Body(...)) -> dict:
    """One investigated answer. Synchronous on purpose — single local user;
    the accountant may take a minute while it works the tools."""
    from .accountant import run_accountant
    question = str(payload.get("question", "")).strip()
    if not question:
        return {"ok": False, "error": "Type a question first."}
    rep = run_accountant(question=question)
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
def download():
    report = settings.output_dir / "oyo_reconciliation.xlsx"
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

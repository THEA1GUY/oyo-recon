# oyo-recon redesign — session handoff

> **Context:** Frontend redesign (Option C from the plan) + public sign-up.
> Branch: **`redesign-v2`** (off `variance-first-investigator`). All commits
> are on `redesign-v2` only — `variance-first-investigator` is unchanged.
>
> **Working tree is clean apart from this file.** Phase 4a is committed,
> browser-verified, and mirrored into the staging area. Next up is **4b**.

---

## Where we are (read this first)

**Phase 4a is done.** `/settings` is a real server-rendered page, it has been
opened in a browser and every element checked, `frontend-v2/src/` is back in
sync, and the SQLite sidecar files are gitignored. All three of the pre-commit
items from the previous handoff are closed.

`python -m pytest tests/ -q` → **303 passed, 18 skipped**, ~1 minute.

Next: **Phase 4b — `runs-history.html` → `/runs`, with the compare drawer.**
See "The remaining phases" below.

### How to browser-test a page (worth reusing for 4b–4h)

This took some working out, so it is written down. Playwright's **Python**
package is not installed. The **Node** package is in the npx cache at
`%LOCALAPPDATA%\npm-cache\_npx\9833c18b2d85bc59\node_modules\playwright`
(v1.60.0) and can be `require()`d from a script by that absolute path.

Two gotchas:

1. **Playwright 1.60 wants Chromium build 1237; only 1208/1217/1223 are on
   disk.** Do not download 120MB — launch the Edge that ships with Windows:
   `chromium.launch({ channel: "msedge" })`.
2. **`settings.db_path` is a frozen dataclass field and is not overridable by
   an env var**, so a naive `uvicorn oyorecon.web:app` writes into the dev
   `oyorecon.db`. To serve against a throwaway database, copy what
   `tests/test_web.py::_tmp_output` does — `storage`, `service` and `web` each
   hold their **own** reference to the settings singleton, so all three need
   `dataclasses.replace`, plus `auth._SECRET_FILE`. Seed a user with
   `storage.create_user` so the account card has a name and a role to show.

Expect `/api/models` and `/api/ai-status` to be slow — they are live provider
calls. Both degrade to a readable note, so a failure there is a *pass* as long
as the page still renders. A blank page or a console exception is a real
failure.

---

## What Phase 4a did (commit `88fe344`)

**`oyorecon/web.py`**

- New `_static_page(name, *, what)` at `web.py:549`. Reads the file fresh and
  sends `no-store` for the same reason `_spa()` does: a cached page pins the
  asset markers inside it, so the browser keeps running yesterday's JS against
  today's backend, which looks exactly like "the fix did not work". A missing
  file returns a readable 500 instead of an unhandled `OSError`, so a
  half-finished deploy says what is wrong. **Every Phase 4b–4h page should use
  this helper** — that is why it is a helper and not inline.
- `/settings` (`web.py:572`) now returns `_static_page("settings.html", ...)`
  instead of `_spa()`.
- `/api/state` (`web.py:608`) gained `display_name` and `role`, so the account
  card can name who is signed in without inventing a job title. Both are
  `None` in the loopback-open no-accounts case.
- `from html import escape` moved to the module top; `_login_html` used to
  import it inside the function body.

**`oyorecon/static/luxeron.js`**

- `Lux.theme` — a **three-state** model: light, dark, and system. "system"
  means *no stored value, follow the OS*, which a two-state toggle cannot
  express. Reads/writes `localStorage["luxeron_theme"]`; `set("system")` calls
  `removeItem`. Not in `module.exports` because it touches `localStorage` and
  `matchMedia`, so its tests assert the contract at source level instead.
- `Lux.navActive(item, path)` — **this fixed a real bug.** The first
  `mountShell` compared the last path segment against strings like
  `"settings.html"`. Once the pages moved behind real routes (`/settings`, not
  `/settings.html`) no nav item could ever light up. Now matches on whole path
  segments: `/month/2026-06` lights the Report tab whose prefix is `/month`,
  a Home tab of `/` matches only `/` and not every page on the site, and
  `/settings` does not light up for `/settings-export`.
- `mountShell` fills the whoami block from `/api/state`, preferring
  `display_name` over the username so the topbar and the settings account card
  name the same person the same way. A page that has already fetched
  `/api/state` passes it in as `opts.state`; without that every page pays for
  two identical round trips.

**`oyorecon/static/luxeron.css`**

- The dark palette is declared **twice on purpose**: once under
  `@media (prefers-color-scheme:dark)` guarded by
  `:root:not([data-theme="light"])`, once under `:root[data-theme="dark"]`.
  The `:not()` guard is what stops the OS overriding someone who explicitly
  picked light.
- A print block forces light regardless of the screen theme. An auditor
  printing from a dark screen must not get cream ink on white paper.

**`oyorecon/static/settings.html`** — 463 lines, no SPA. Seven cards:
Appearance, AI accountant, Organisation, Reconciliation engine, Security,
Account, and "Not built yet". The head carries an inline theme-boot script,
duplicated in every page on purpose: `luxeron.js` loads at the end of `<body>`,
by which time the first frame is already painted and a dark-mode user has seen
a cream flash. `Lux.theme.init()` re-applies the same value later and is
idempotent.

The "Not built yet" card is a deliberate design decision worth preserving.
The visual design also drew cards for engine skills, billing and integrations.
None have a backend. A toggle that silently does nothing is worse on a settings
screen than an absent one — especially "share data with the AI", which reads as
a privacy control. They are listed as intentions instead of shipped as fiction.

**Tests (+14, 289 → 303)** — `tests/test_luxeron.py` gained 11: six for
`navActive` (exact path, deeper path under a prefix, root-matches-only-root,
trailing slash, partial segment, href fallback), two for the theme contract,
three for the CSS (dark palette declared twice, print forces light, no
hardcoded `#fff` left on screen). `tests/test_web.py` gained three that pin
`_static_page` itself, so Phases 4b–4h inherit the coverage: `/settings`
serves the real file and not the SPA shell, it is never cached, and a missing
file names what is missing without a traceback.
`test_spa_client_routes_serve_the_shell` dropped `/settings` and gained `/`,
`/report`, `/month/2025-01`. **That list shrinks with every Phase 4 page** —
treat it as the checklist of what is still SPA.

**What the browser check actually found.** One inconsistency, now fixed: the
topbar showed `signed_in_as` (`smoke`) while the account card showed
`display_name` (`Smoke Tester`) — the same person under two names on one
screen. `fillWhoami` now prefers `display_name`. Everything else passed first
time: no console errors, no failed requests, all seven cards, 396 models in
each of the three pickers, `admin` badge, theme surviving a reload, sign-out
landing on `/login`.

---

## Where we are overall

**Phases done:** 0, 1, 2, 3a, 3b, 3c, **4a**. Next: **4b**.

```
Phase 0  ✅  branch + commit SSH runbook
Phase 1  ✅  luxeron.css lands at oyorecon/static/luxeron.css
Phase 2  ✅  luxeron.js toolkit (600 lines, vanilla JS; 22 tests now, 11 of
             them added by 4a — the old "655 lines / 22 tests" note was wrong)
Phase 3a ✅  users.email column + migration (3 tests)
Phase 3b ✅  GET /signup + POST /api/signup (reviewed + hardened)
Phase 3c ✅  tests/test_signup.py — 40 tests
Phase 4a ✅  settings.html + theming, browser-verified (commit 88fe344)
Phase 4b ⏳  runs-history.html port + compare drawer   ~45 min
Phase 4c  …  item.html port                            ~20 min
Phase 4d  …  month-statement.html + window-decision    ~1.5 h (largest)
Phase 4e  …  chat.html + revise-plan input             ~1 h
Phase 4f  …  app.html dashboard + / route split        ~1 h
Phase 4g  …  marketing index.html, placeholders fixed  ~30 min
Phase 4h  …  login.html with link to /signup           ~30 min
Phase 5   …  delete old SPA assets                     ~5 min
Phase 6   …  deploy to droplet                         ~30 min
Phase 7   …  README + PRD updates                      ~30 min
```

**Test count:** 303 passing, 18 skipped. Full run takes ~1 minute.
**Remaining:** ~5 hours of focused work.

---

## The remaining phases, with what each actually needs

Source files are all present in `frontend-v2/src/` (app.html, chat.html,
index.html, item.html, month-statement.html, runs-history.html). Each is
ported to `oyorecon/static/` and its route switched off `_spa()`.

**4b — runs-history.html → `/runs` (new route).** The endpoints exist:
`GET /api/runs` (`web.py:980`), `GET /api/runs/{id}` (`web.py:988`),
`GET /api/runs/{a}/compare/{b}` (`web.py:1050`). The compare endpoint is the
R3 gap — it has a backend and no UI. Add the compare drawer here.
**Add `/runs` to the NAV array in every page as you go**, including
settings.html, which currently omits it on purpose ("adding it here early
would ship a nav link straight to a 404" — the comment is at
`settings.html:130`).

**4c — item.html.** Route `/item/{period}/{amount:path}` already exists at
`web.py:580`; just swap `_spa()` for `_static_page`.

**4d — month-statement.html → `/month/{period}` (`web.py:541`).** The largest
piece. The R3 gap here is the window-decision section: `POST /api/window-decision`
and `GET /api/window-decision` exist (`web.py:866`, `web.py:885`) with no UI.
Build it inline on the statement.

**4e — chat.html → `/chat` (new route).** Needs a "Revise plan" input if the
design does not already have one. `POST /api/plan` is at `web.py:726`.

**4f — app.html dashboard.** Changes `GET /` (`web.py:527`) to choose between
marketing and dashboard depending on whether a session exists. **Marketing must
stay public** — do not accidentally put `/` behind auth.

**4g — marketing index.html.** Placeholders must be replaced before this ships:
`O. M. Ladipo`, `OCR/RCA/2026/06`, and the demo ₦ figures are all invented.

**4h — login.html.** Replaces `_LOGIN_HTML` (`web.py:162`). Add a "Create an
account" link to `/signup`.

**5 — delete the SPA:** `git rm oyorecon/static/{app.js,chat.js,app.css,chat.css,index.html}`.
Not before every Phase 4 route is switched.

---

## Commits on `redesign-v2` (11, oldest first)

1. `docs(deploy): SSH incident runbook`
2. `chore(frontend-v2): stage new design source`
3. `feat(static): adopt luxeron.css as the design tokens source`
4. `feat(static): add luxeron.js client toolkit (Phase 2)`
5. `feat(storage): add users.email column (Phase 3a)`
6. `docs: handoff doc for frontend redesign mid-build`
7. `feat(auth): public /api/signup + signup.html (Phase 3b)`
8. `test(auth): 40 tests for public sign-up (Phase 3c)`
9. `docs: handoff reflects Phase 3 complete` — `44238ae`
10. `chore: gitignore SQLite WAL sidecars` — `8844e46`
11. `feat(static): server-rendered settings page + theming (Phase 4a)` —
    `88fe344`

---

## Loose ends

1. **`_STATIC_FILES` (`web.py`, the allowlist) needs no entry for
   settings.html** — the page is served by its own route and reads the file
   directly. Only assets fetched from `/static/` need allowlisting. Same will
   be true of every Phase 4 page.
2. **The auth middleware redirects to a bare `/login`, dropping where you were
   going.** `_login_html(next_path)` and the `next` hidden field both exist and
   work, but `_require_login` (`web.py:176`) returns
   `RedirectResponse("/login")` with no `?next=`, so a session that expires on
   `/settings` sends you to `/` after signing in rather than back. Pre-existing,
   not caused by Phase 4a, and one line to fix — but it is a nicer fix once
   `/` is the dashboard in 4f, so it is parked until then.
3. **`Lux.refreshInbox` hardcodes a `₦` sign** (`luxeron.js:497`) while the
   rest of the app reads `currency_symbol` from `/api/config`. Harmless on this
   tenant, wrong for the next one. Pre-existing.

---

## Things to remember that the plan doesn't repeat

1. **Money is rounded on the *string*, never on a float.** `Lux.fmtMoney`
   follows this. If you reach for `parseFloat` in any Phase 4 page, stop.
2. **`state.ai_available` is not in `/api/state`.** The design referenced it.
   `Lux.refreshInbox` derives inbox items from the cached reconcile instead, so
   it never became a hard dependency. Don't add it unless a page needs it.
3. **Auth middleware allowlist:** `/login`, `/signup`, `/api/signup`,
   `/static/*`. The Phase 4 routes are NOT allowlisted — they require a
   session, which is the correct default. `/` becomes the exception in 4f.
4. **Rate-limit dicts are in-process** and reset on server restart. Fine for a
   single-tenant VPS. `test_signup.py` has an autouse fixture clearing
   `web._signup_attempts` between tests for this reason — copy it if you add
   more sign-up tests.
5. **`_client_ip` reads the LAST hop of `X-Forwarded-For`, not the first.**
   nginx appends the true peer (`$proxy_add_x_forwarded_for`), so the last
   entry is the only one a caller cannot forge. Reading `[0]` made the throttle
   decorative. If you add another per-IP limit, use `_client_ip`.
6. **Sign-up refuses on a deployment with zero users** (409 `no_admin_yet`).
   The first account is the bootstrap admin. **This matters for the Phase 6
   deploy: the droplet must have its admin before anyone can sign up.**
7. **The theme boot script must stay inline in every page's `<head>`.** Moving
   it into `luxeron.js` reintroduces the cream flash. It is duplicated on
   purpose; the comment at the top of `settings.html` says why.

---

## What to NOT do

- **Do not** merge `redesign-v2` into `variance-first-investigator` until
  Phase 6 is green.
- **Do not** delete the old SPA assets before every Phase 4 route is switched.
  Deleting `app.js` first breaks the live app.
- **Do not** ship `luxeron.js` changes without re-running
  `python -m pytest tests/test_luxeron.py`. Those 22 tests are the only thing
  standing between us and a JS regression. **They skip silently if `node` is
  not on PATH** — check for "skipped", not just "passed".
- **Do not** add a `csrf_token` field anywhere. The app has no CSRF protection
  and the plan defers it to a future security pass. Adding it half-way is worse.
- **Do not** widen the sign-up throttle to count failures only.
  `test_signup.py::test_successful_signups_also_count_against_the_limit` guards
  this.
- **Do not** let `frontend-v2/src/` drift again. Every page ported into
  `oyorecon/static/` gets mirrored back in the SAME commit, or the staging area
  stops being the record of what shipped.

---

## Quick reference

| What | Where | Status |
|---|---|---|
| Branch | `redesign-v2` | checked out, 11 commits ahead |
| Branch base | `variance-first-investigator` | unchanged |
| Production CSS | `oyorecon/static/luxeron.css` | committed, dark + print palettes |
| Production JS | `oyorecon/static/luxeron.js` | committed, 600 lines |
| Signup page | `oyorecon/static/signup.html` | shipped at `/signup` |
| Settings page | `oyorecon/static/settings.html` | shipped at `/settings`, browser-verified |
| Staging area | `frontend-v2/src/` | in sync |
| Old SPA | `oyorecon/static/{app.js,chat.js,app.css,chat.css,index.html}` | untouched — Phase 5 deletes |
| Old login | `web.py` `_LOGIN_HTML` (line 179) | still there — Phase 4h replaces |
| Tests | 303 passing, 18 skipped | ~1 min full run |
| Live droplet | `http://165.232.99.186/` | **UNTOUCHED, still the old SPA** |

**The live droplet is unaffected by any of this.** Phase 6 is the deploy.

---

## How to resume

```powershell
cd C:\Users\Asus\Documents\oyo-recon
git branch --show-current      # redesign-v2
git status --porcelain         # clean
python -m pytest tests/ -q     # 303 passed, 18 skipped
```

Then start **Phase 4b**: port `frontend-v2/src/runs-history.html` to
`oyorecon/static/runs-history.html`, add a `/runs` route using `_static_page`,
build the compare drawer on `GET /api/runs/{a}/compare/{b}`, add `/runs` to the
`NAV` array in `settings.html` (and every later page), mirror back into
`frontend-v2/src/`, and browser-check it with the recipe at the top of this
document.

---

## Still deferred (surfaced so it doesn't get lost)

- **Email verification.** The `email` column is collected and unique-enforced,
  never confirmed. Out of scope for this redesign.
- **Password reset.** No recovery path today; an admin resets via
  `python -m oyorecon.cli user passwd`.
- **CSRF.** Not present anywhere in the app, sign-up included.
- **Settings cards with no backend:** skills, billing, integrations,
  accounting profile. Listed in the "Not built yet" card on the page itself.

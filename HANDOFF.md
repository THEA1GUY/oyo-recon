# oyo-recon redesign — session handoff

> **Context:** Frontend redesign (Option C from the plan) + public sign-up.
> **The redesign is SHIPPED.** All 22 commits are on `variance-first-investigator`
> (fast-forwarded from `redesign-v2` and pushed at Phase 6); `redesign-v2` is
> now a stale pointer at the same commit and can be deleted. `main` is unchanged,
> 72 commits behind.
>
> **Phases 0–7 are all done and deployed.** Working tree clean.

---

## Where we are (read this first)

**Done. The redesigned multi-page app is live at `http://165.232.99.186/`.**

- **Phase 6 — deploy.** `git push origin variance-first-investigator` (a clean
  fast-forward, `d5ce53b..428a976`) triggered `.github/workflows/deploy.yml`:
  test job green (44s), deploy job green (18s) — the droplet's `/opt/oyo-recon`
  did `git pull --ff-only` (`883d763..428a976`, so it *was* on
  `variance-first-investigator`), `pip install` (no-op, deps unchanged),
  `systemctl restart oyorecon` → `active`. Verified from this PC: `/` serves the
  new marketing page (no SPA shell), `/login` the new sign-in page, `/report`
  303s to `/login?next=/report`, `/static/app.js` 303s to `/`,
  `/static/luxeron.css` is `200 text/css`. The `users.email` migration ran
  without crashing (every DB-touching route renders). **Not machine-verified: an
  actual signed-in session** — needs a real credential; worth one manual login.
- **Phase 7 — docs.** `README.md` gained a "Web app" section (the page map +
  accounts + a pointer to `deploy/DEPLOY-GO54.md`). `PRD.md` §13 "Stack" —
  the "one static index.html + vanilla JS, dark-slate" line is replaced with
  the real multi-page / Luxeron / cookie-auth / VPS description.
- **Phase 5 recap (`8e4975d`).** Old SPA deleted (`app.js`, `app.css`,
  `chat.js`, `chat.css`, `index.html`, `status.js`, `chart.umd.min.js` —
  ~5,100 lines, ~210 KB). `_spa()` gone; `_STATIC_FILES` is just
  `luxeron.css` + `luxeron.js`. `/report` → `303` to `/`; the "Report" nav item
  is gone; "Home" matches `["/", "/month", "/item"]` so it stays lit on the
  drill-downs.
- **Phase 4h recap (`124b4fb`).** `/login` renders
  `oyorecon/static/login.html`; the auth-middleware bounce carries `?next=<path>`
  through the 429 and wrong-password re-renders. `//host` and `scheme:` fall
  back to `/`.

`python -m pytest tests/ -q` → **344 passed, 18 skipped**, ~75–170s.
`tests/test_luxeron.py` → **24 passed** (node is on PATH — not skipped).

### Anything left?

Nothing blocking. Loose threads, in priority order:

1. **Manually log in on the live box** to confirm the session round-trip and
   that the `email`-column migration left existing accounts usable.
2. **Delete the `redesign-v2` branch** (local only; never pushed) — its work is
   in `variance-first-investigator`.
3. **`variance-first-investigator` now auto-deploys on every push.** Any further
   push there restarts the live service (drops an in-flight reconciliation).
   Consider whether day-to-day work should move to short-lived branches + PRs.
4. Old outstanding SSH cleanup on the droplet — see
   `deploy/SSH-INCIDENT-2026-08-28.md` "Outstanding cleanup".
5. Pre-existing lint: `ruff` reports 67 style findings (0 bug-level) in
   untouched modules (`accountant.py`, `anomaly.py`, …). `/doctor` cleans them.

### How to browser-test a page (reused through Phase 5)

This took some working out, so it is written down. Playwright's **Python**
package is not installed. The **Node** package is in the npx cache at
`%LOCALAPPDATA%\npm-cache\_npx\9833c18b2d85bc59\node_modules\playwright`
(`playwright-core` is `1.63.0-alpha`) and can be imported from a script by that
absolute path (`import pw from "file:///…/playwright/index.mjs"`).

Launcher note (changed since 4a): `chromium.launch({ channel: "msedge" })` now
throws a CDP `Assertion error` — Edge has auto-updated past what this Playwright
build speaks. `channel: "chrome"` (the system Chrome in `Program Files`) works;
the bundled `ms-playwright/chromium-1223/chrome-win64/chrome.exe` via
`executablePath` is the fallback. `scratchpad/check_login.mjs` walks that list.

One more gotcha:

1. **`settings.db_path` is a frozen dataclass field and is not overridable by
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

**All phases done and deployed.**

```
Phase 0  ✅  branch + commit SSH runbook
Phase 1  ✅  luxeron.css lands at oyorecon/static/luxeron.css
Phase 2  ✅  luxeron.js toolkit (~600 lines, vanilla JS; 24 tests in
             test_luxeron.py now, most added by 4a)
Phase 3a ✅  users.email column + migration (3 tests)
Phase 3b ✅  GET /signup + POST /api/signup (reviewed + hardened)
Phase 3c ✅  tests/test_signup.py — 40 tests
Phase 4a ✅  settings.html + theming, browser-verified (commit 88fe344)
Phase 4b ✅  runs-history.html → /runs + real run comparison (commit cd1c528)
Phase 4c ✅  item.html → /item + provenance, 2 audit-trail fixes (commit db30f96)
Phase 4d ✅  month-statement.html → /month + out-of-period rulings (commit cd09814)
Phase 4e ✅  chat.html → /chat new-run workflow + run-poller fix (commit 5b9e82c)
Phase 4f ✅  app.html dashboard + / route split (commit 583fe2f)
Phase 4g ✅  marketing page, invented client details removed (commit 583fe2f)
Phase 4h ✅  login.html → /login + ?next= bounce fix (commit 124b4fb)
Phase 5  ✅  delete old SPA + /report→/ redirect + nav trim (commit 8e4975d)
Phase 6  ✅  push variance-first-investigator → CI test + deploy → live (run 33330091618)
Phase 7  ✅  README "Web app" section + PRD §13 stack (commit — see below)
```

**Test count:** 344 passing, 18 skipped. Full run takes ~75–170s.
**Remaining:** none. See "Anything left?" above for non-blocking follow-ups.

---

## What Phase 4 shipped (for the record)

Every design page in `frontend-v2/src/` (app.html, chat.html, item.html,
login.html, marketing.html, month-statement.html, runs-history.html,
settings.html, signup.html) is ported to `oyorecon/static/` and
server-rendered. The R3 gaps Phase 4 was meant to close — the run-compare
drawer (`/api/runs/{a}/compare/{b}`) and the window-decision section
(`GET`/`POST /api/window-decision`) — both have UI now, in 4b and 4d.

---

## Commits (22, oldest first) — now on `variance-first-investigator`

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
12. `feat(static): run history at /runs + real run comparison (Phase 4b)` —
    `cd1c528`
13. `feat(static): item investigation page + provenance, and fix two
    audit-trail bugs (Phase 4c)` — `db30f96`
14. `feat(static): month statement at /month + out-of-period rulings
    (Phase 4d)` — `cd09814`
15. `feat(static): new-run workflow at /chat, and fix the run poller
    (Phase 4e)` — `5b9e82c`
16. `feat(static): dashboard + public marketing page, and split /
    (Phases 4f, 4g)` — `583fe2f`
17. `feat(static): server-rendered sign-in page + carry the login bounce
    (Phase 4h)` — `124b4fb`
18. `docs: handoff reflects Phase 4 complete` — `e8310cc`
19. `refactor(static): delete the old SPA, and fold /report into the dashboard
    (Phase 5)` — `8e4975d`
20. `docs: handoff reflects Phase 5 complete` — `428a976`
21. `docs: README Web-app section + PRD stack refresh; handoff = shipped
    (Phases 6–7)` — this commit

(Phase 6 shipped no code of its own — it was a fast-forward push of commits
1–20 onto `variance-first-investigator`, which auto-deployed via
`.github/workflows/deploy.yml`, run `33330091618`. This commit — Phase 7 —
will redeploy on push; it is docs-only, so that is just a service restart.)

---

## Loose ends

1. **`_STATIC_FILES` (`web.py`, the allowlist) needs no entry for
   settings.html** — the page is served by its own route and reads the file
   directly. Only assets fetched from `/static/` need allowlisting. Same will
   be true of every Phase 4 page.
2. ✅ **FIXED in Phase 4h.** The auth middleware's bounce now builds
   `/login?next=<path>` (`web.py:209`), the GET/POST `/login` handlers thread
   `next` through the 429 and wrong-password re-renders, and a successful login
   returns you to the carried path. Same-origin relative paths only — `//host`
   and `scheme:` fall back to `/`, guarded both in the middleware and (the real
   gate) in the POST handler.
3. **`Lux.refreshInbox` hardcodes a `₦` sign** (`luxeron.js:497`) while the
   rest of the app reads `currency_symbol` from `/api/config`. Harmless on this
   tenant, wrong for the next one. Pre-existing.
4. **`/report` is a `303` to `/`, not a real page** (Phase 5). If a future
   phase wants a standalone year-report surface again, it needs a new
   `report.html` + route + a nav entry — the redirect and the nav trim both
   get reverted. Nothing links to `/report` in-app any more; the redirect is
   only there for old bookmarks.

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
- **Do not** ship `luxeron.js` changes without re-running
  `python -m pytest tests/test_luxeron.py`. Those 24 tests are the only thing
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
| Shipping branch | `variance-first-investigator` | `428a976` + Phase 7 docs; auto-deploys on push |
| `redesign-v2` | local only, never pushed | stale pointer at the same commit — safe to delete |
| `main` | `origin/main` | unchanged, 72 commits behind |
| Production CSS / JS | `oyorecon/static/luxeron.{css,js}` | the only two served static assets |
| Every design page | `oyorecon/static/*.html` | shipped, server-rendered; no SPA left |
| Nav (all 6 app pages) | `Home · New run · Run history · Settings` | "Report" removed in Phase 5 |
| `/report` | `web.py` `report_page()` | `303` → `/` (Phase 5); no standalone page |
| Old SPA + `_LOGIN_HTML` | — | **deleted / removed** (Phases 5, 4h) |
| Tests | 344 passing, 18 skipped | ~75–170s full run |
| Live app | `http://165.232.99.186/` | **the redesign**, deployed at Phase 6 (CI run `33330091618`) |

---

## How to pick up from here

```powershell
cd C:\Users\Asus\Documents\oyo-recon
git checkout variance-first-investigator
git pull                       # match origin
python -m pytest tests/ -q     # 344 passed, 18 skipped
```

The redesign is shipped. See **"Anything left?"** near the top — the first item
(log in on the live box to confirm the session + migration) is the only one
that touches production.

---

## Still deferred (surfaced so it doesn't get lost)

- **Email verification.** The `email` column is collected and unique-enforced,
  never confirmed. Out of scope for this redesign.
- **Password reset.** No recovery path today; an admin resets via
  `python -m oyorecon.cli user password <name>`.
- **CSRF.** Not present anywhere in the app, sign-up included.
- **Settings cards with no backend:** skills, billing, integrations,
  accounting profile. Listed in the "Not built yet" card on the page itself.

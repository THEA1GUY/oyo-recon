# oyo-recon redesign — session handoff

> **Context:** Frontend redesign (Option C from the plan) + public sign-up.
> Branch: **`redesign-v2`** (off `variance-first-investigator`). All commits
> are on `redesign-v2` only — `variance-first-investigator` is unchanged.
> Working tree is clean.

---

## Where we are

**Phases done:** 0, 1, 2, 3a, 3b, 3c. **Phase 4a** (settings.html) is next.

```
Phase 0  ✅  branch + commit SSH runbook
Phase 1  ✅  luxeron.css lands at oyorecon/static/luxeron.css
Phase 2  ✅  luxeron.js toolkit (557 lines, vanilla JS, 11 tests)
Phase 3a ✅  users.email column + migration (3 tests)
Phase 3b ✅  GET /signup + POST /api/signup (reviewed + hardened)
Phase 3c ✅  tests/test_signup.py — 40 tests
Phase 4a ⏳  settings.html port
Phase 4b  …  runs-history.html port
Phase 4c  …  item.html port
Phase 4d  …  month-statement.html port + window-decision
Phase 4e  …  chat.html port + revise-plan input
Phase 4f  …  app.html dashboard + compare-runs on runs-history
Phase 4g  …  marketing index.html with placeholders fixed
Phase 4h  …  login.html with link to /signup
Phase 5   …  delete old SPA assets
Phase 6   …  deploy to droplet
Phase 7   …  README + PRD updates
```

**Test count:** 289 passing, 18 skipped (was 249/18 before Phase 3c).
**Pre-flight R3 gaps** (window-decision, compare-runs) — both decided
to be fixed in Phase 4d/4f respectively.

---

## Phase 3b review findings (fixed before the commit)

The Phase 3b code was written but uncommitted when the last session ended.
It was reviewed before committing and five things were wrong:

1. **`_client_ip` read the wrong end of `X-Forwarded-For`.** nginx sets that
   header with `$proxy_add_x_forwarded_for` (`deploy/nginx-oyorecon.conf:19`),
   which *appends* the real peer. So the caller controls every entry except
   the last. Reading `[0]` meant anyone could send their own header and get a
   fresh rate-limit bucket on every request — the throttle did nothing. Now
   reads the last hop.
2. **The throttle only counted failures, and reset on success.** A bot posting
   valid payloads was never limited. Now every attempt counts; the dict is
   renamed `_signup_attempts` to say so.
3. **No empty-deployment guard.** With zero users the auth middleware is still
   in its open-on-loopback state (`web.py:145`), so a self-served first
   account would inherit an unguarded box. Now returns 409 `no_admin_yet`.
4. **The race handler leaked the exception type** into the response body.
   Removed.
5. **The form's error banner used `innerHTML`** with a server-supplied string.
   Rebuilt with text nodes.

Also removed the stray `import re as _re_signup` — `web.py` already imports
`re` at module top (line 17).


---

## Commits made on `redesign-v2`

In order, oldest first:

1. `docs(deploy): SSH incident runbook` — `deploy/SSH-INCIDENT-2026-08-28.md`
   committed first on `variance-first-investigator`, then on `redesign-v2`
   via the branch (same SHA in both).
2. `chore(frontend-v2): stage new design source` — `frontend-v2/{README.md, src/*}`.
   The 8 new-design files (app.html, chat.html, index.html, item.html,
   luxeron.css, month-statement.html, runs-history.html, settings.html)
   moved out of `new design/files/` and into `frontend-v2/src/`. Plus
   `.gitignore` updated to ignore `frontend-v2/src/desktop.ini`.
3. `feat(static): adopt luxeron.css as the design tokens source` —
   `oyorecon/static/luxeron.css` (the production-served copy), allowlist
   entry in `oyorecon/web.py` (`_STATIC_FILES`), one new test in
   `tests/test_web.py::test_luxeron_css_is_served_with_tokens`.
4. `feat(static): add luxeron.js client toolkit (Phase 2)` — the toolkit
   itself, served at `/static/luxeron.js`. `oyorecon/static/luxeron.js`
   and a copy at `frontend-v2/src/luxeron.js`. Allowlist updated.
   `tests/test_luxeron.py` with 11 pure-helper tests (esc, fmtMoney,
   fmtInt, fmtElapsed, inferPhases, formEncodeRoles, plus a serve-test).
5. `feat(storage): add users.email column (Phase 3a)` — `users.email`
   column via `_migrate_users_and_scoping`, `create_user` extended
   with `email=None` kwarg. 3 new tests in `tests/test_storage.py`.

6. `docs: handoff doc for frontend redesign mid-build` — this file.
7. `feat(auth): public /api/signup + signup.html (Phase 3b)` — the endpoint,
   the page, and the copy at `frontend-v2/src/signup.html`. Includes the five
   review fixes listed above.
8. `test(auth): 40 tests for public sign-up (Phase 3c)` — `tests/test_signup.py`.

**Working tree is clean. Nothing is uncommitted.**

---

## What Phase 3 actually shipped

`oyorecon/web.py`:
- `_signup_attempts` / `_SIGNUP_LIMIT=5` / `_SIGNUP_WINDOW=3600`,
  `_signup_limited()`, `_note_signup_attempt()`, `_client_ip()` — in the
  block next to the login lockout (separate dict on purpose; the login
  lockout is per-(username|ip), sign-up is per-ip only).
- auth-middleware allowlist now includes `/signup` and `/api/signup`.
- after `POST /logout`: `_USERNAME_RE`, `_EMAIL_RE`, `_validate_signup()`,
  `GET /signup`, `POST /api/signup`, `_SIGNUP_FIELD_HINTS`.

`oyorecon/static/signup.html` — the form (luxeron.css, no SPA), with a
password-strength meter and a text-node-only error banner. Copy at
`frontend-v2/src/signup.html`.

`tests/test_signup.py` — 40 tests. The hermetic helper is `_hermetic()`,
the admin seeder is `_seed_admin()`, and an autouse fixture clears
`web._signup_attempts` between tests (the throttle is a module-level dict,
so without that the first test to spend its budget poisons the rest).

---

## How to resume

```powershell
cd C:\Users\Asus\Documents\oyo-recon
git branch --show-current   # redesign-v2
git log --oneline -8        # 8 commits ahead of variance-first-investigator
python -m pytest tests/ -q  # 289 passed, 18 skipped
```

**Next: Phase 4a** — port `frontend-v2/src/settings.html` to
`oyorecon/static/settings.html` and change the `/settings` route in
`web.py` to serve it. Then 4b through 4h. The hardest are 4d
(month-statement + the missing window-decision section) and 4f
(compare-runs). Plan detail is in `frontend-v2/README.md`.

Note for every Phase 4 page: each new HTML file must be added to
`_STATIC_FILES` in `web.py` (line ~470) only if it is fetched from
`/static/`; pages served by their own route (like `/signup`) read the file
directly and do not need an allowlist entry.


---

## Quick reference

| What | Where | Status |
|---|---|---|
| Branch | `redesign-v2` | checked out |
| Branch base | `variance-first-investigator` | unchanged |
| Production CSS | `oyorecon/static/luxeron.css` | shipped, served at `/static/luxeron.css` |
| Production JS | `oyorecon/static/luxeron.js` | shipped, served at `/static/luxeron.js` |
| Production signup page | `oyorecon/static/signup.html` | shipped, served at `/signup` |
| Sign-up endpoint | `oyorecon/web.py` (POST /api/signup) | shipped + committed |
| Staging area | `frontend-v2/src/` | mirrors the new-design source |
| Old SPA | `oyorecon/static/{app.js,chat.js,app.css,chat.css,index.html}` | still there, **untouched** — Phase 5 deletes |
| Old login | `oyorecon/web.py` `_LOGIN_HTML` (line 162) | still there — replaced in Phase 4h |
| Tests | `tests/test_luxeron.py`, `tests/test_signup.py`, additions to `tests/test_storage.py` and `tests/test_web.py` | 289 passing |
| Live droplet | `http://165.232.99.186/` | UNTOUCHED, still serving the old SPA |

**Live droplet is on the old SPA and is not affected by any of this.**
Phase 6 is the deploy. Until then, the droplet is unchanged.

---

## Things to remember that the plan doesn't repeat

1. **Money is rounded on the *string*, never on a float.** The Lux
   toolkit's `fmtMoney` follows this rule. If you find yourself
   reaching for `parseFloat` in any Phase 4 page, stop and use
   `Lux.fmtMoney` or work on the string directly.
2. **The new design's `/api/state` consumer assumes `signed_in_as` and
   `client_name` exist.** Both do (Phase 1 confirmed by reading
   `web.py:426-437`). The design's reference to `state.ai_available`
   is **not** in `/api/state`; I built `Lux.refreshInbox` to derive
   inbox items from the cached reconcile (months in REVIEW, etc.) so
   this never became a hard dependency. Don't add it unless you need
   it for a Phase 4 page.
3. **Auth middleware allowlist:** `/login`, `/signup`, `/api/signup`,
   `/static/*`. The Phase 4 routes (`/app`, `/chat`, `/runs`,
   `/item/...`, `/month/...`, `/settings`) are NOT in the allowlist —
   they require a session, which is the correct default.
4. **Marketing landing (`index.html`) is the public page.** It must
   not require auth. If you change the homepage route, make sure
   marketing remains public. The plan handles this by serving
   `index.html` (marketing) at `/` for unauthed users and `app.html`
   (dashboard) for authed users. That's a Phase 4f edit.
5. **Rate-limit dicts are in-process.** They reset on server restart.
   That's fine for a single-tenant VPS but worth knowing. `test_signup.py`
   has an autouse fixture that clears `web._signup_attempts` between tests
   for the same reason — copy it if you add more sign-up tests.
6. **The "compare" feature (R3 fix in 4f) is a power-user feature.**
   If you run out of time, defer 4f's compare work and ship without
   it. The dashboard still works without it.
7. **`_client_ip` reads the LAST hop of `X-Forwarded-For`, not the first.**
   nginx appends the true peer (`$proxy_add_x_forwarded_for`), so the last
   entry is the only one a caller cannot forge. If you ever add another
   per-IP limit, use `_client_ip` — don't re-derive it.
8. **Sign-up refuses on a deployment with zero users** (409 `no_admin_yet`).
   The first account is the bootstrap admin from `OYORECON_PASSWORD`, or
   `python -m oyorecon.cli user add`. This matters for the Phase 6 deploy:
   the droplet must have its admin before anyone can sign up.

---

## The plan, condensed

The full plan was given before the build started and is preserved in
this conversation. Quick restatement of the order:

| Phase | What | Files | Time |
|---|---|---|---|
| 0 | Branch + runbook commit | `.gitignore`, `frontend-v2/`, runbook | done |
| 1 | CSS lands | `oyorecon/static/luxeron.css`, `oyorecon/web.py`, test | done |
| 2 | JS toolkit | `oyorecon/static/luxeron.js`, `frontend-v2/src/luxeron.js`, test | done |
| 3a | Email column | `oyorecon/storage.py`, test | done |
| 3b | Sign-up endpoint + page | `oyorecon/web.py`, `oyorecon/static/signup.html`, `frontend-v2/src/signup.html` | done |
| 3c | Sign-up tests | `tests/test_signup.py` (40 tests) | done |
| 4a | settings.html | `oyorecon/static/settings.html`, route change in `web.py` | NEXT, ~30 min |
| 4b | runs-history.html | new file, new `/runs` route, **add compare drawer** | ~45 min |
| 4c | item.html | new file, route change `/item/{period}/{amount}` | ~20 min |
| 4d | month-statement.html | new file, route change `/month/{period}`, **add window-decision inline section** | ~1.5 h (largest) |
| 4e | chat.html | new file, new `/chat` route, **add "Revise plan" input if missing** | ~1 h |
| 4f | app.html dashboard | new file, change `GET /` to choose between marketing and dashboard | ~1 h + compare drawer |
| 4g | marketing index.html | new file at `oyorecon/static/index.html`, **fix placeholders** (replace `O. M. Ladipo`, `OCR/RCA/2026/06`, ₦ demo numbers) | ~30 min |
| 4h | login.html | new file at `oyorecon/static/login.html`, add "Create an account" link | ~30 min |
| 5 | Delete SPA | `git rm oyorecon/static/{app.js,chat.js,app.css,chat.css,index.html}` | ~5 min |
| 6 | Deploy | Git push, droplet pull, restart, smoke | ~30 min |
| 7 | Docs | `README.md`, `PRD.md` | ~30 min |

Total remaining: **~6-7 hours** of focused work, +30 min for testing
each phase.

---

## What to NOT do

- **Do not** merge `redesign-v2` into `variance-first-investigator`
  until Phase 6 (deploy) is green.
- **Do not** delete the old SPA assets (Phase 5) before every Phase 4
  page is in place and the routes are switched. If you delete
  `app.js` first, the live app breaks.
- **Do not** ship `luxeron.js` changes without re-running
  `python -m pytest tests/test_luxeron.py`. The pure-helper tests are
  the only thing standing between us and a JS regression.
- **Do not** add a `csrf_token` field anywhere; the existing app
  doesn't have CSRF protection and Phase 3b didn't add it. The plan
  explicitly defers this to a future security pass.
- **Do not** widen the sign-up throttle to count failures only. It counted
  failures once and that made it decorative — a bot with valid payloads
  sailed through. `tests/test_signup.py::test_successful_signups_also_count_against_the_limit`
  is the guard.

---

## Still deferred (surfaced so it doesn't get lost)

- **Email verification.** The `email` column is collected and enforced
  unique, but never confirmed. Out of scope for this redesign.
- **Password reset.** Same. There is no recovery path today; an admin
  resets via `python -m oyorecon.cli user passwd`.
- **CSRF.** Not present anywhere in the app, sign-up included.


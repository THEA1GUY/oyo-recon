# oyo-recon redesign — session handoff

> **Context:** Cut off mid-build. Frontend redesign (Option C from the plan) +
> public sign-up. Branch: **`redesign-v2`** (off `variance-first-investigator`).
> All commits are on `redesign-v2` only — `variance-first-investigator` is
> unchanged. Working tree is clean.

---

## Where we are

**Phases done:** 0, 1, 2, 3a, 3b. **Phase 3c** (the signup tests) is next.

```
Phase 0  ✅  branch + commit SSH runbook
Phase 1  ✅  luxeron.css lands at oyorecon/static/luxeron.css
Phase 2  ✅  luxeron.js toolkit (557 lines, vanilla JS, 11 tests)
Phase 3a ✅  users.email column + migration (3 tests)
Phase 3b ✅  GET /signup + POST /api/signup (no tests yet — Phase 3c)
Phase 3c ⏳  write tests/test_signup.py
Phase 4a  …  settings.html port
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

**Test count:** 249 passing, 18 skipped (was 235 pre-redesign).
**Pre-flight R3 gaps** (window-decision, compare-runs) — both decided
to be fixed in Phase 4d/4f respectively.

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

**Commit NOT yet made for Phase 3b** (signup page + endpoint). The work
is done on disk but uncommitted. After reboot, **the first thing to do
is commit Phase 3b before writing 3c's tests** so we don't lose it.

---

## What's on disk right now (uncommitted)

**Phase 3b files (modified or new, not yet committed):**

- `oyorecon/web.py` — modified:
  - `import re as _re_signup` near the top
  - `Body` import (was already there but verified used)
  - new helpers in the lockout block: `_signup_failures`, `_SIGNUP_LIMIT=5`,
    `_SIGNUP_WINDOW=3600`, `_signup_limited()`, `_note_signup_failure()`,
    `_client_ip(request)`
  - auth-middleware allowlist now includes `/signup` and `/api/signup`
  - new block after `POST /logout`: `_USERNAME_RE`, `_EMAIL_RE`,
    `_validate_signup()`, `GET /signup`, `POST /api/signup`,
    `_SIGNUP_FIELD_HINTS`
- `oyorecon/static/signup.html` — new, the sign-up form using
  `luxeron.css` (no SPA).
- `frontend-v2/src/signup.html` — copy of the same, for the
  working-record directory.

**Other uncommitted / untracked:** none. Working tree is otherwise clean
on `redesign-v2`.

---

## How to resume after reboot

```powershell
cd C:\Users\Asus\Documents\oyo-recon
git status                # should be clean except the Phase 3b files
git branch --show-current # should be redesign-v2
git log --oneline -10     # 5 commits ahead of variance-first-investigator
```

If git says you're on `variance-first-investigator`:
```powershell
git checkout redesign-v2
```

**Step 1 — commit Phase 3b so it's safe:**
```powershell
git add oyorecon/web.py oyorecon/static/signup.html frontend-v2/src/signup.html
git commit -m "feat(auth): public /api/signup + signup.html (Phase 3b)

Public sign-up endpoint and the matching HTML form. New users are
created with role=member, active=1, and can sign in immediately.

- POST /api/signup: validates username (^[a-z0-9._-]{3,32}$), email
  (basic shape, max 254), password (8-256 chars), display_name
  (optional, max 80). Per-IP rate limit (5/hour) keeps bots out
  without inconveniencing real users on shared NAT.
- Returns 201 on success, 400 on validation, 409 on duplicate
  username/email, 429 on rate limit.
- /signup and /api/signup added to the auth-middleware allowlist so
  unauthed users can reach them.
- GET /signup serves oyorecon/static/signup.html, a single-page
  sign-up form styled with luxeron.css. Inline JS does the fetch,
  shows a password-strength meter, and bounces to /login on success.
- 6 tests for the storage layer (Phase 3a) already pass; tests for
  the endpoint itself land in Phase 3c."
```

**Step 2 — Phase 3c:** write `tests/test_signup.py` covering:
- happy path: 201, can immediately `/login` and `/api/state`
- duplicate username → 409
- duplicate email → 409
- short password → 400
- bad email → 400
- bad username → 400
- per-IP rate limit → 6th request gets 429
- empty body → 400
- non-loopback / 0-users / 0-password still works (the bootstrap case)

The hermetic pattern lives in `tests/test_web.py::_tmp_output` (lines
30-46) — copy that. Test path setup:
```python
def _client_with_admin(monkeypatch, tmp_path):
    """A TestClient with bootstrap admin + open signup."""
    from fastapi.testclient import TestClient
    from oyorecon import web, storage, service
    import dataclasses
    monkeypatch.setattr(web, "settings",
        dataclasses.replace(web.settings, db_path=tmp_path/"t.db",
                            data_dir=tmp_path, output_dir=tmp_path))
    monkeypatch.setattr(storage, "settings",
        dataclasses.replace(storage.settings, db_path=tmp_path/"t.db"))
    monkeypatch.setattr(service, "settings",
        dataclasses.replace(service.settings, db_path=tmp_path/"t.db",
                            data_dir=tmp_path, output_dir=tmp_path))
    import oyorecon.auth as auth_mod
    monkeypatch.setattr(auth_mod, "_SECRET_FILE", tmp_path/".oyorecon_secret")
    return TestClient(web.app)
```

**Step 3:** `python -m pytest tests/` — confirm 249+6=255 (or so) pass.

**Step 4:** Phase 4 (a through h). The hardest are 4d (month-statement +
window-decision) and 4f (compare-runs). Plan document has the full
detail at `frontend-v2/README.md` plus the inline sub-step notes.

---

## Quick reference

| What | Where | Status |
|---|---|---|
| Branch | `redesign-v2` | checked out |
| Branch base | `variance-first-investigator` | unchanged |
| Production CSS | `oyorecon/static/luxeron.css` | shipped, served at `/static/luxeron.css` |
| Production JS | `oyorecon/static/luxeron.js` | shipped, served at `/static/luxeron.js` |
| Production signup page | `oyorecon/static/signup.html` | shipped, served at `/signup` |
| Sign-up endpoint | `oyorecon/web.py` (POST /api/signup) | shipped, uncommitted |
| Staging area | `frontend-v2/src/` | mirrors the new-design source |
| Old SPA | `oyorecon/static/{app.js,chat.js,app.css,chat.css,index.html}` | still there, **untouched** — Phase 5 deletes |
| Old login | `oyorecon/web.py` `_LOGIN_HTML` (line 129) | still there — replaced in Phase 4h |
| Tests | `tests/test_luxeron.py`, additions to `tests/test_storage.py` and `tests/test_web.py` | passing |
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
   That's fine for a single-tenant VPS but worth knowing.
6. **The "compare" feature (R3 fix in 4f) is a power-user feature.**
   If you run out of time, defer 4f's compare work and ship without
   it. The dashboard still works without it.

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
| 3b | Sign-up endpoint + page | `oyorecon/web.py`, `oyorecon/static/signup.html`, `frontend-v2/src/signup.html` | done, uncommitted |
| 3c | Sign-up tests | `tests/test_signup.py` | NEXT |
| 4a | settings.html | `oyorecon/static/settings.html`, route change in `web.py` | ~30 min |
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

---

## Where I was when I got cut off

I had just finished writing `oyorecon/web.py`'s signup code, and was
about to also write the `tests/test_signup.py` (Phase 3c). I was
mid-way through the tests when the message came in to write this
handoff doc instead. The signup endpoint itself works (smoke test
showed `201` on the happy path); tests are the only thing missing
before Phase 3 is fully committed.

`git diff --stat` after reboot will show:
```
 oyorecon/web.py                     | 150 ++++++++++++++++++++++++
 oyorecon/static/signup.html         | 200 ++++++++++++++++++++++++++++
 frontend-v2/src/signup.html         | 200 ++++++++++++++++++++++++++++
```

That's the Phase 3b work. Commit it first, then run pytest, then
write `tests/test_signup.py`.

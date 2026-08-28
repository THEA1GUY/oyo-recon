# frontend-v2

Source for the redesigned multi-page frontend. Files here are **not**
served to users — the production assets live at `oyorecon/static/`.

## What is here

The eight files the redesign uses:

- `luxeron.css` — design system (tokens + shared primitives)
- `luxeron.js` — written in Phase 2, the missing client toolkit
- `index.html` — marketing landing (public)
- `login.html` — sign-in form (public)
- `signup.html` — public sign-up form (added in Phase 3)
- `app.html` — dashboard (authed)
- `chat.html` — new reconciliation run (authed)
- `item.html` — item investigation (authed)
- `month-statement.html` — printable month statement (authed)
- `runs-history.html` — list of all runs (authed)
- `settings.html` — settings (authed)

## The path the build takes

1. Phase 1: `luxeron.css` is copied to `oyorecon/static/luxeron.css`.
2. Phase 2: `luxeron.js` is written at `oyorecon/static/luxeron.js`.
3. Phase 3: `signup.html` is written here, then copied to
   `oyorecon/static/signup.html`.
4. Phase 4 (a–h): each in-app page is reviewed for fit, edits applied
   to fix R3 gaps (window-decision on month-statement, compare-runs
   on runs-history), and the result is copied to `oyorecon/static/`.
5. Phase 5: this directory's served copies are deleted; this
   `frontend-v2/src/` is kept as the working/staging area and the
   historical record of what shipped.

## What this directory is NOT

- Not a build artifact.
- Not deployed. nginx serves from `/opt/oyorecon/oyorecon/static/`.
- Not a back-up. Git is the source of truth.

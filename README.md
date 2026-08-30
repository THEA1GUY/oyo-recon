# OYO Recon

Bank-statement ↔ cashbook reconciliation for OYO State IRS. Reads a bank
statement (PDF), a category-matrix cashbook (xlsx), and adhoc staff sub-ledgers
(xlsx); proposes a reconciliation **plan** for a human to approve; then matches
line-by-line, rolls up to month/category proofs, and flags anomalies.

**Design rule:** deterministic code does all parsing, maths, and exact matching.
The AI (OpenAI) only does *judgment* — narrating the plan, fuzzy-matching
leftovers, explaining findings. **AI proposes, code checks, a human approves.**

## Setup

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Put the input files in `data/` (gitignored — they contain PII). Put your AI key
in `.env`:

```
AI_PROVIDER=openai              # or "openrouter" for the OpenRouter gateway
OPENAI_API_KEY=sk-...           # your OpenAI key, or an OpenRouter key (sk-or-v1-...)
OPENAI_MODEL=gpt-4o-mini
OPENAI_ACCOUNTANT_MODEL=gpt-4o
```

Models can also be picked in the web app's **Settings → Reconciliation engine** —
the dropdown lists the provider's models and saves the choice server-side; it
overrides the `OPENAI_*` variables for later runs.

## Use

```powershell
.venv\Scripts\python.exe -m oyorecon.cli ingest      # show what was parsed
.venv\Scripts\python.exe -m oyorecon.cli plan        # the factual recon plan (approve before reconciling)
.venv\Scripts\python.exe -m oyorecon.cli brief       # AI plain-English version of the plan
.venv\Scripts\python.exe -m oyorecon.cli reconcile   # full run -> stores to DB + writes Excel report
.venv\Scripts\python.exe -m oyorecon.cli accountant  # AI accountant: proposes its plan, may ask YOU
                                                     # questions mid-work, writes an audited report
.venv\Scripts\python.exe -m oyorecon.cli ask "where did the gap come from?"   # one investigated answer
```

The Excel report lands in `output/oyo_reconciliation.xlsx` (Summary, Exceptions,
Matches, Unmatched — with live formulas).

## Web app

`python -m oyorecon.web` serves a multi-page app — server-rendered HTML plus
one client toolkit (`oyorecon/static/luxeron.js`), no build step. The pages:

| Path | What |
|---|---|
| `/` | the reconciliation dashboard for a signed-in user (the last run's headline figures, the month grid, "Ask the accountant"); the public marketing page for a signed-out stranger |
| `/chat` | start a new run — upload the statement + cashbook, approve the plan |
| `/runs` | every past run, with a drawer that compares any two |
| `/month/{YYYY-MM}` | one month's statement, schedules and worklist; reviewer rulings, including out-of-period ones |
| `/item/{period}/{amount}` | one line's investigation and provenance trail |
| `/settings` | appearance (light/dark/system), AI accountant model, organisation, reconciliation engine, your account |
| `/login`, `/signup` | sign in / create an account |

"Ask the accountant" is on the dashboard. Every figure in an answer must come
from a tool the code actually ran — anything unproven is flagged, and a
human's answer to the AI counts as testimony, never proof.

### Accounts

The deployment is single-tenant (one organisation). On first boot the server
seeds an `admin` account from `OYORECON_PASSWORD` in `.env`; after that,
accounts live in the database (`.env` is ignored once any user exists). Manage
them on the box:

```
python -m oyorecon.cli user add ada --password '...' --name "Ada"
python -m oyorecon.cli user list
python -m oyorecon.cli user disable ada          # offboard
python -m oyorecon.cli user password ada         # reset a password
```

Anyone can create their own account at `/signup` — **except the very first
one**, which has to be the bootstrap `admin` (a deployment with zero users
refuses sign-up). Email is collected but not verified; there is no
self-service password reset. Each web user gets a private `data/<username>/`
and `output/<username>/`.

Putting this on a server (systemd + nginx + HTTPS): see
[`deploy/DEPLOY-GO54.md`](deploy/DEPLOY-GO54.md).

## How it's built

| Module | Job |
|---|---|
| `parsers/statement.py` | read the bank PDF; ties out to the bank's own balance to the kobo |
| `parsers/cashbook.py` | unpivot the category matrix; drop Balance/summary rows; checksum |
| `parsers/adhoc.py` | read WAGES / TO BANK staff sub-ledgers; skip total rows |
| `money.py`, `dates.py` | exact Decimal money + date normalization |
| `pipeline.py` | find + classify + parse the data folder |
| `planning.py` | build the human-approved reconciliation plan (facts) |
| `ai.py` | OpenAI narration (judgment only) |
| `matching.py` | tiered match: exact → grouped (N:1/1:N) → carry-forward |
| `anomaly.py` | duplicates, reversals, balance breaks, stale items → risk-scored exceptions |
| `storage.py` | SQLite; money stored as exact text |
| `report.py` | auditable Excel output with live formulas |

## Tests

```powershell
.venv\Scripts\python.exe -m pytest -q
```

Tests run against the real sample files when present (skipped otherwise) and lock
in the proven facts — e.g. the statement reconstructs the bank's closing balance
exactly, and the cashbook ties out on 10/12 monthly checkpoints.
```

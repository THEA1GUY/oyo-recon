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

The web screen (`python -m oyorecon.web`) has the same "Ask the accountant"
box at the bottom of the page. Every figure in an answer must come from a
tool the code actually ran — anything unproven is flagged, and a human's
answer to the AI counts as testimony, never proof.

The Excel report lands in `output/oyo_reconciliation.xlsx` (Summary, Exceptions,
Matches, Unmatched — with live formulas).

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

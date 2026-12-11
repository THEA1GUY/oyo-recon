# Oyo Recon Technical Analysis

Implementation baseline: [`73c5086`](https://github.com/THEA1GUY/oyo-recon/commit/73c50861d93f91531905a4ba9d87cd1df79d14df) on `main`.

Oyo Recon reconciles Oyo State IRS bank statements against a category-matrix cashbook. It also compares staff schedules with bank payments. The main workflow produces an approved plan, a reconciliation run saved in SQLite, and an Excel workbook that ties balances back to transaction evidence.

## Architecture at a glance

CLI or browser → shared service → parsers and facts → approval in SQLite → matching and proofs → SQLite and Excel. The accountant investigates records through a separate tool-driven path.

## Run the baseline

Use Python 3.11 and run the commands from a shell with Git installed. The commands below use a POSIX shell. In PowerShell, create the environment with py -3.11 -m venv .venv and activate it with .venv\Scripts\Activate.ps1.

```bash
git clone https://github.com/THEA1GUY/oyo-recon.git
cd oyo-recon
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pytest -q
python -m oyorecon.web
```

Open http://127.0.0.1:8000. The repository excludes the real source files. To exercise the workflow, use approved, representative inputs in data/ or upload them through the local browser. Tests that require local samples can skip on a fresh clone.

## Run the same workflow from the terminal

```bash
python -m oyorecon.cli ingest
python -m oyorecon.cli plan
python -m oyorecon.cli approve
python -m oyorecon.cli reconcile
```

Review the draft before approval. The run prints the run ID, partition result, exception counts and workbook path.

## Trace a run through the code

Both entry points share [`service.py`](../oyorecon/service.py). Start there when investigating workflow state, then follow the module responsible for the specific value you are tracing.

- **Entry points.** [`cli.py`](../oyorecon/cli.py) dispatches commands. [`web.py`](../oyorecon/web.py) serves the FastAPI routes and the static app in oyorecon/static/. The browser uses POST /api/plan, /api/approve and /api/reconcile. GET /api/state populates the current view, and GET /api/runs and /api/runs/{run_id} read the archive.

- **Build a plan.** service.make_plan calls pipeline.ingest, then planning.build_plan. facts.build_facts computes coverage, totals and source checks. The plan can include AI observations checked against those facts. The service creates a plan run and saves the draft JSON in the plan table with approved = 0.

- **Approve.** service.approve_plan marks the latest stored plan approved. If no plan exists, the CLI or API reports that the user needs to create one. Rebuilding the draft creates a new unapproved plan.

- **Run.** service.run_reconcile checks the latest plan, rereads data/, converts cashbook entries to row totals and calls matching.reconcile. It runs the anomaly detectors, creates a reconcile run, saves bank lines, cashbook entries, matches and exceptions, then builds the salary proof and monthly reconciliation.

- **Export and archive.** report.write_report writes output/oyo_reconciliation.xlsx. The service saves the summary JSON by run ID. The browser can load that summary later and serves the current workbook at /download.

## State boundaries to keep in mind

An approval belongs to a stored plan. The current service rereads the files and checks the approval flag without comparing a file fingerprint or applying plan JSON as matching configuration. Re-plan and reapprove after changing inputs. Tune the active matching defaults in config.MatchSettings when changing the algorithm.

The service writes several SQLite records before it builds the workbook and saves run_result. If export fails, there may be a run with detail rows and no saved summary. Check the run ID, the exception from the export, and the workbook timestamp before treating a retry as a clean success.

## Inputs and normalized records

- **Bank PDF.** pipeline.classify treats a PDF as the statement. [`parsers/statement.py`](../oyorecon/parsers/statement.py) extracts the expected transaction table with pdfplumber and reads opening and closing amounts from the header. BankLine stores the statement row index, page, date, transaction ID, narration, amount and running balance. Fees and reversals stay visible as individual lines. If parsing returns too few rows, inspect the PDF table headers and check that the file contains extractable text.

- **Cashbook XLSX.** Name the workbook with “cashbook”. [`parsers/cashbook.py`](../oyorecon/parsers/cashbook.py) maps header columns and unpivots each populated category cell into a CashbookEntry. The original row index, date, description, category and optional sheet reference stay with the entry. Balance and summary rows are excluded from movements. The parser retains row totals and balance checkpoints for checks. matching.cashbook_rows groups the entries by original row index and prefers the workbook’s TOTAL when present, falling back to the signed cell sum.

- **Staff schedules.** Use filename markers such as adhoc, wages, salary, payroll or to bank. [`parsers/adhoc.py`](../oyorecon/parsers/adhoc.py) maps each recognized sheet into an AdhocTable. A WAGES row uses net pay and a TO BANK row uses its transfer amount. The parser skips totals and can request an AI column mapping when configured. It checks the proposed mapping in code before use. [`facts.py`](../oyorecon/facts.py) infers periods from filenames.

## Ingestion behavior and money rules

Keep one statement PDF and one cashbook in data/. Ingest walks sorted filenames and later files of either type replace the earlier parsed file in the bundle. Confirm the file chosen during ingest when the browser inventory and parsed totals disagree. Excel lock files are skipped. A failed staff file is recorded in read_errors and the run can continue, so review plan warnings before reconciling.

[`models.py`](../oyorecon/models.py) carries the normalized records. money.parse_money converts incoming values to Decimal, rounded half-up to two decimal places. Credits are positive and debits are negative. A blank or unparseable value returns None, distinct from an actual zero. SQLite stores money as decimal text. Keep these conventions when adding a parser or writing comparisons.

Dates are normalized in [`dates.py`](../oyorecon/dates.py). A missing cashbook date can leave a row in the parsed data while excluding it from date-window matching and the monthly movement proof. Check for missing dates if row counts look right and matching or month totals still look wrong.

## Matching and reconciliation arithmetic

matching.reconcile first runs exact signed-amount matching within three days. It repeats exact matching on the leftovers within 30 days for delayed clearing, then looks for exact grouped sums in both directions within the same 30-day window. It favours bank dates on or after the cashbook date. Group sizes are capped at eight and grouped anchors with more than 18 in-window candidates are skipped.

For example, consider one bank debit for ₦150 and two eligible cashbook debits for ₦100 and ₦50. If the exact passes leave all three open, the grouped pass can pair the two book rows with the one bank line because −100.00 + −50.00 = −150.00. If an exact pass already claims a row, the grouped pass cannot use it. An exact match is a rule result. When equal amounts repeat, compare source references before accepting the business explanation.

matching.check_partition checks that every original bank line and cashbook row lands once among the matches and leftovers. Passing that check verifies set coverage and disjointness. Business identity needs source evidence. The implementation also has a duplicate-unmatched blind spot described in the findings.

## Monthly proof and salary evidence

tieout.build_tieout aggregates all dated movements. The monthly difference is bank net movement minus cashbook net movement. A month with records on both sides is TIES at an absolute gap of up to ₦1.00, or REVIEW above it. NO_BANK and NO_CASHBOOK mark missing sides. The signed opening difference plus all monthly differences must equal the closing difference.

Example: if the bank opens ₦100 above the books and bank movement is ₦20 lower during the month, the closing gap is ₦80. The equation can balance even while the two closing balances differ. Start by investigating the months driving that gap, then trace the actual transactions.

For an out-of-period cashbook date with a unique same-amount bank line on the same day and month in another year, the proof can count it in the bank month. The adjustment is disclosed and flagged as a record issue. Inspect the original date before editing the source.

batch.salary_section builds the payroll evidence separately. It evaluates schedule combinations against bulk bank payments and individual payment evidence. The service reports the strongest verdict for each month: EXACT, INDIVIDUAL, NEAR or NOT_FOUND. Review the underlying option and residual before concluding that a payment is accounted for.

## Inspect output and diagnose failures

- **Reconciliation and Summary sheets.** Read the opening and closing differences and locate months marked REVIEW or missing one side. Trace each affected period to the corresponding transaction evidence.

- **Exceptions, Matches and Unmatched.** Exceptions contains risk-ranked signals including possible duplicate payments, reversals, balance breaks, implausible dates and stale items. Match and unmatched records show the source indexes. Follow the source PDF page and cashbook row before assigning an explanation.

- **Salary sheet.** When present, inspect the salary verdict, the supporting amount and any difference. Start in [`batch.py`](../oyorecon/batch.py) if the wrong schedule appears to have been selected.

## Troubleshooting by symptom

- **Plan exists but reconcile is refused.** Check the latest plan ID and approval via the UI or plan table. A newer draft supersedes the previous approval gate. Approve the draft you actually reviewed.

- **Month missing or balance wrong.** Verify selected filenames and parsed dates, then reconstruct the bank balance using opening plus signed movement. Compare the cashbook’s balance checkpoints before inspecting match logic. The bank running balance check and the cross-source monthly proof answer different questions.

- **An expected match stays open.** Check signs and cents, both dates, the original cashbook row total and whether an earlier pass already used a row. For grouped matches, verify the window, group size and candidate cap.

- **Workbook stale or archive row missing.** Check output/ permissions and whether Excel has the workbook open. Inspect runs and run_result for the returned run ID. Each export reuses the default filename, so preserve a separate copy when a particular historical workbook matters.

## Inspect SQLite without changing it

[`storage.py`](../oyorecon/storage.py) initializes the schema when opening the database. The main service writes to runs, plan, bank_line, cashbook_entry, match, exception and run_result. Match records serialize the source indexes in JSON fields. Use source indexes together with the run ID. The independent plan and reconcile paths each create their own run.

```bash
sqlite3 -readonly oyorecon.db
```

```sql
SELECT id, label, created_at FROM runs ORDER BY id DESC LIMIT 10;
SELECT id, run_id, approved, approved_at FROM plan ORDER BY id DESC;
SELECT run_id, created_at FROM run_result ORDER BY run_id DESC LIMIT 10;
```

## AI, deployment and change verification

Planning and investigation are separate from matching. [`planning.py`](../oyorecon/planning.py) and [`ai.py`](../oyorecon/ai.py) add narrative and observations, while [`verification.py`](../oyorecon/verification.py) checks the structure and numerical grounding of proposed observations. [`accountant.py`](../oyorecon/accountant.py) uses code-backed tools and records the tool trail. Its grounding check flags numerical claims the tools did not produce. Check the actual tool result when deciding whether it supports the claim. Human answers are recorded as testimony.

Use python -m oyorecon.cli ask "Why did the gap change?" for an investigation. The accountant command writes output/accountant_report.txt. The web API exposes POST /api/ask. OPENAI_MODEL and OPENAI_ACCOUNTANT_MODEL control the relevant model settings. Keep credentials in the environment or .env, and keep input files, generated workbooks and SQLite files out of Git.

## Local and hosted state

[`web.py`](../oyorecon/web.py) binds to 127.0.0.1:8000 by default. HOST and PORT override it. Set OYORECON_PASSWORD when exposing the app beyond localhost. render.yaml describes a test deployment, with optional Supabase Storage backups configured by SUPABASE_URL, SUPABASE_KEY and SUPABASE_BUCKET. [`backup.py`](../oyorecon/backup.py) archives input and output files and the SQLite database and restores fresh local state on startup. A configured backup therefore holds the same sensitive records as the local application.

## Verify changes at the layer that owns them

- **Parsers and money.** Start with [`test_money_dates.py`](../tests/test_money_dates.py) and the corresponding parser test. Exercise debit signs, kobo rounding, blank values and a source checksum. Some real-file parser checks skip without local data.

- **Matching and balances.** Run [`test_matching.py`](../tests/test_matching.py), [`test_tieout.py`](../tests/test_tieout.py), [`test_batch.py`](../tests/test_batch.py) and [`test_anomaly.py`](../tests/test_anomaly.py). Check the partition, grouped sums, cross-month clearing and the monthly balance identity with a small reproducible example.

- **Workflow, storage and exports.** Run [`test_web.py`](../tests/test_web.py), [`test_storage.py`](../tests/test_storage.py) and [`test_report.py`](../tests/test_report.py). Exercise the refusal before approval, archive visibility and workbook sheet contents. Use [`test_ai_loop.py`](../tests/test_ai_loop.py), [`test_verification.py`](../tests/test_verification.py) and [`test_accountant.py`](../tests/test_accountant.py) for AI verification changes.

The baseline suite returned 109 passed and 31 skipped in a clean checkout on Python 3.12. Run it with python -m pytest -q. For manual acceptance, use known totals and confirm source checks, the match partition, the opening-to-closing bridge and the downloaded workbook. Open a saved run in the web history and compare its summary with the run you just produced.

Repository reference: README.md covers entry points. PRD.md and FORMULAS_AND_ALGORITHMS.md describe the broader design. Follow the service and tests at the baseline commit when a design description differs from the implemented behavior.

## Technical findings and trade-offs

- **Matching is greedy and order-sensitive.** For a bank line, match_exact probes a dictionary keyed by signed Decimal amount, filters unused candidates by date, and takes the minimum date-distance rank. Equal ranks inherit input order. It does not search for a globally optimal assignment. For example, two equally ranked candidates can both be valid under the dates and amount, but accepting the first can leave a later bank line open. Characterize this behavior with repeated amounts before changing tie-breakers.

- **Grouped matching trades recall for bounded work.** match_grouped scans each residual anchor’s opposite pool, then tries combinations of sizes 2 through 8. For 18 candidates the worst case is 106,743 combinations per searched anchor before a hit. A 19th in-window candidate skips that search altogether. It tries many cashbook rows to one bank line first, then the reverse, so earlier allocations can prevent a later grouped match. The 1.0000 score denotes an exact sum under the chosen rule.

- **Matching and the balance proof can disagree for a legitimate reason.** matching.cashbook_rows uses the stated TOTAL where available, while tieout.build_tieout sums the category entries. In a synthetic row with categories of −60 and −40 and a stated TOTAL of −120, a bank debit of −120 can match while the month still has a −20 gap. The cashbook parser’s checksum flags the disagreement. Diagnose this at the input row before changing windows or tolerances.

- **Set coverage misses duplicate unmatched entries.** check_partition checks duplicates in match lists and then compares sets. A direct check on one synthetic bank line returned True when the unmatched list contained its index twice. Normal matcher output does not show this duplication in the baseline tests. If callers begin constructing or merging results, validate unmatched uniqueness explicitly and add the synthetic case as a regression.

- **Approval establishes workflow state.** The reconciler does not link a run to an immutable input snapshot or persist the approved plan ID alongside its result. The latest approval can still permit reconciliation after a file changes. For reproducible audit history, record the plan ID, input digests, effective settings and generated artifact with each run.

- **Run summaries and workbook files have different lifetimes.** The result JSON persists by run ID, while Excel and web caches reuse fixed output paths. Detail writes commit separately from file export. A failure or overlapping run can leave database and file artifacts at different stages. A per-run output path and an explicit completed state would give consumers a reliable publication boundary.

## Implementation boundaries and evidence

## AI data and validation

There are three entry points to external AI. Plan analysis submits the computed Facts and uses a bounded verification retry. Staff-column fallback submits a preview grid and verifies column types and totals locally. The accountant chooses from registered tools, receives serialized results and has a 40-turn default limit. The service’s deterministic reconciliation result does not use accountant findings as match inputs.

Grounding is narrower than evidence attribution. The accountant accumulates numeric tokens from tool results, then checks that figures in its output appear in that set. This can establish that a number occurred in a tool result while leaving its meaning, period, row and sign interpretation to the review. The token registry is filled before truncating each response for the model. Use tool identity and source-row references when stronger traceability is required.

Workbook previews and search results can contain source text. Review what the AI paths send before processing company records with a cloud model. For a hosted deployment, keep file access scoped to the intended data directory and document which users and services can access uploads, downloads, backups and reports.

## What to verify first during handover

- **Source completeness.** Use an authorised representative PDF and cashbook. Reconstruct the bank balance to the kobo, check cashbook checksum exceptions, and reconcile one known payroll period. An empty or partial input run cannot establish business completeness.

- **Match quality.** Keep fixtures for equal amounts on competing dates, reversals, missing dates, split postings, high-density grouping windows and cross-month clearance. Assert both the selected edges and the unmatched indexes.

- **Run reproducibility.** Trace a known output from plan through workbook and archive. Exercise changed inputs after approval and a failed export. Document the expected state and recovery so the company can distinguish completed and partial runs.

## Evidence for this analysis

Static review of main at 73c5086, plus the checkout test run (109 passed, 31 skipped on Python 3.12) and a focused synthetic partition check. Real-file parsing and reconciliation were not exercised as part of the review. The technical examples use invented amounts.

Code index: [`service.py`](../oyorecon/service.py) and [`web.py`](../oyorecon/web.py) for control flow, parsers/ and [`money.py`](../oyorecon/money.py) for normalization, [`matching.py`](../oyorecon/matching.py) for allocation, [`tieout.py`](../oyorecon/tieout.py) and [`batch.py`](../oyorecon/batch.py) for proofs, [`anomaly.py`](../oyorecon/anomaly.py) for exception attribution, [`storage.py`](../oyorecon/storage.py) and [`report.py`](../oyorecon/report.py) for persistence, and [`ai.py`](../oyorecon/ai.py), [`verification.py`](../oyorecon/verification.py) and [`accountant.py`](../oyorecon/accountant.py) for AI behavior.

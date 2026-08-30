# OYO Bank Reconciliation Platform — Product Requirements Document

**Version:** v2.0 — Unified Rebuild Spec
**Status:** Draft for Review
**Supersedes:** Bank Reconciliation PRD v1.0 (n8n) + NON-N8N-PLAN.md + the Enterprise Blueprint PDF
**Date:** 04 June 2026
**Currency context:** NGN (₦) · **Owner:** OYO State IRS reconciliation
**Audience:** A non-technical owner + the engineer who builds it

---

## 0. Plain-English summary

You upload a bank statement (PDF) and a cashbook (Excel). You can upload **one month, a whole year, or more** — the system figures out the months by itself and lets you confirm them.

It then does the reconciliation **two ways at once**:

1. **The Year view** — looks at the whole picture for context (recurring payments, trends, anything that "went missing").
2. **The Monthly view** — reconciles each month in order, where each month's closing balance carries into the next, and unsettled items roll forward.

A final **Orchestrator** compares the two and tells you the thing you actually care about: *"is this a mistake the system made, or is the record itself wrong?"* — then explains every flag in plain English.

Throughout, you can **see what every step did** (the "God's-eye" trace), and the Excel you download has **live formulas** so an auditor can check the maths themselves.

**Jargon decoder:**
- **Backend** — the engine on the server that does the work.
- **Frontend** — the web page you click.
- **Endpoint / API** — a doorbell on the backend (e.g. `/reconcile`).
- **OCR** — reading text out of a scanned/image PDF.
- **LLM / AI model** — the GPT-style model that writes the auditor narrative and helps with hard matches.
- **Trace** — the recording of every step's input and output for one run.
- **Period** — one reconciliation window (default: a calendar month).
- **Carry-forward** — unsettled items from one month flowing into the next.
- **Risk score** — a 0–100 number saying how much a flagged item needs a human's eyes.

---

## 1. What changed from v1 (and why)

| Area | v1 (n8n) | v2 (this spec) | Reason |
|---|---|---|---|
| Platform | n8n visual workflow | Standalone Python/FastAPI app | Per-step visibility; kills the n8n race/leak/collision bug class by design |
| Scope of a run | One bulk period only | **Any range** — month, year, or more, auto-bucketed into periods | Real reconciliation is periodic; bulk hides *where* an error is |
| Analysis | Single pass | **Dual-branch** (Year-context + Monthly-carry-forward) + **Orchestrator** | Two independent views cross-check each other; error attribution |
| Matching | AI does most of it | **Tiered: exact → fuzzy → semantic**, rules-first / AI-last | Cheaper, faster, more auditable; AI only for the hard remainder |
| Money maths | Floating point | **Exact decimal** | No rounding corruption in financial figures |
| AI safety | Single AI call | **Two-pass critic** (facts → independent review) | Cuts hallucinations — the top audit risk |
| Exceptions | Listed flat | **Risk-scored + reason-coded** (fraud-style) | Surfaces only what matters; explains every flag |
| Forensics | None | **Benford's Law, duplicate, anomaly & velocity detection** | Catches manipulation / data-entry errors — on-brand for a revenue body |
| Excel | Static figures | **Formula-backed, auditable** | Auditors verify the maths in the file, not a black box |
| Security | `CORS: *`, no auth | CORS locked to frontend; shared-secret token; keys in `.env` | v1 documented the insecure behaviour; this fixes it |
| Response | Synchronous | **Async** (`run_id` + poll status/trace) | Live trace, no timeouts |
| Privacy | "no disk" claim | Light **PII masking** before AI; trace expires on the same clock | Honest, right-sized (no GDPR-grade container stack) |

> **No deferred "v3".** Everything in this document is committed scope. The phase numbers in §12 are **build order only** — not a promise to do some of it later. Items the exploration earlier called "adopt soon" (anomaly detection, velocity/pattern-break) are **in**.

---

## 2. Goals, objectives, non-goals

### 2.1 Business goals
- Eliminate manual bank reconciliation effort.
- Reduce errors from manual matching and arithmetic.
- Produce a clear, **auditable** reconciliation per period and an at-a-glance year rollup.
- Pinpoint **which period** a discrepancy lives in, and **whether it's a system or a record problem**.
- Surface likely fraud / data-entry manipulation cheaply (forensic checks).

### 2.2 Product objectives
- Accept any bank PDF + cashbook Excel, for **any date range**.
- Auto-segment into periods (ISO `YYYY-MM`) with **user-confirmable boundaries**.
- Reconcile each period with **carry-forward** of balances and unsettled items.
- Run a **Year-context** branch in parallel for trends and missing-pattern detection.
- **Orchestrate** the two branches into one verdict per period + a year rollup.
- Risk-score and reason-code every exception; route only risky items to a human.
- Output a rendered web report + a **formula-backed** XLSX.
- Record a full **God's-eye trace** of every step.
- Complete a single-month run in **under 2 minutes**; a year run scales roughly linearly per month (processed in parallel where safe).

### 2.3 Non-goals (explicit scope fence)
These were judged **overkill** for this system and are deliberately **excluded**:
- Direct ERP database integration (Dynamics GP / Oracle EBS / PeopleSoft table mapping).
- Multi-payment-processor ingestion (Stripe / Adyen / Braintree / ISO 20022 / BAI2 / MT940).
- A standalone vector database with HNSW (pgvector); semantic matching is done **in-memory** on the small leftover set.
- Microsoft Presidio container stack + LiteLLM proxy; replaced by a light in-process PII mask.
- Real-time streaming fraud scoring, graph/GNN fraud-ring models, supervised deep-learning classifiers (no labelled dataset exists).
- Multi-currency reconciliation within a single statement.
- The system never autonomously alters a ledger — it **proposes**, a human **approves**.

---

## 3. Users & user stories

| ID | As a… | I want to… | So that… | Priority |
|---|---|---|---|---|
| US-001 | Finance Officer | upload a bank PDF + cashbook Excel for a month or a whole year | get reconciled results without manual matching | High |
| US-002 | Finance Officer | upload a scanned PDF | still get accurate data via OCR fallback | High |
| US-003 | Finance Manager | see a per-month status (✅/❌) and a year rollup | know instantly *which month* is off | High |
| US-004 | Auditor | see matched vs unmatched at transaction level, per period | identify discrepancies precisely | High |
| US-005 | Finance Manager | download a formula-backed Excel | verify the maths and archive for audit | High |
| US-006 | Finance Officer | confirm/adjust the auto-detected month boundaries before running | keep granular control over segmentation | High |
| US-007 | Auditor | be told whether a mismatch is a **system error or a record error** | act on the right thing | High |
| US-008 | Finance Officer | see only the **risky** exceptions first, each with a plain-English reason | not drown in a flat list | High |
| US-009 | Auditor | see forensic flags (Benford, duplicates, anomalies, missing recurring items) | catch manipulation / data-entry errors | Medium |
| US-010 | Finance Officer | re-run a single month after fixing data | not redo the whole year | Medium |
| US-011 | Finance Manager | approve/lock a period | freeze its closing balance as the next month's opening | Medium |
| US-012 | Owner | open any step and see its input/output (trace) | trust and debug the system | Medium |
| US-013 | Finance Officer | run a new reconciliation without refreshing | process multiple uploads smoothly | Low |

---

## 4. System architecture

### 4.1 High-level — the dual branch

```
                 UPLOAD (PDF + Excel, any date range)
                              │
                ┌─────────────┴─────────────┐
                ▼                            ▼
        INGEST + NORMALIZE             (shared normalized data — built ONCE)
        (PDF text/OCR, Excel,          dates→ISO, amounts→exact Decimal,
         decimal-exact, PII mask)       DR/CR, period key YYYY-MM
                              │
                ┌─────────────┴─────────────┐
                ▼                            ▼
      BRANCH A: YEAR / CONTEXT       BRANCH B: MONTHLY / CARRY-FORWARD
      (whole dataset scope)          (period-by-period, ordered)
      - recurring patterns           Jan: open→match→close ─┐ carry-forward
      - trend / volume baselines     Feb: open=Jan close ◄──┘ (balance +
      - "what went missing"          …                        outstanding items)
      - anomaly + velocity flags     Mar: ❌ doesn't balance
                └─────────────┬─────────────┘
                              ▼
                   ORCHESTRATOR / REFEREE
        - checks invariants across both branches
        - attributes each issue: SYSTEM error vs RECORD error
        - merges into per-period verdicts + YEAR rollup
        - runs the fraud-style RISK + REASON-CODE layer
                              │
                ┌─────────────┴─────────────┐
                ▼                            ▼
        TWO-PASS AI CRITIC            OUTPUT
        (facts → critic narrative)   web report + formula-backed XLSX
                              │
                              ▼
        SQLite: results + God's-eye TRACE (1-hour retention)
```

> **Key engineering rule:** Branch A and Branch B are **the same matching engine at two scopes**, not two engines. Build the engine once; run it whole-dataset (A) and per-period+carry-forward (B). The Orchestrator reconciles their *outputs*.

### 4.2 Subagent topology

| Agent | Scope | Job | Powered by |
|---|---|---|---|
| **Context Agent** | Whole dataset | Recurring patterns, baselines, "missing recurring payment", trend/volume shifts | code (anomaly + velocity) + AI summary |
| **Reconciliation Agent** | One period (+ carry-forward) | Tiered matching + Sections A–E for that month | code (tiers) + AI for leftovers |
| **Orchestrator / Referee** | Both branch outputs | Invariant checks; system-vs-record attribution; risk layer; master narrative | code (invariants + risk) + AI judgment |
| **Critic** | Any AI narrative | Verify against verified numbers; strip hallucinations; finalize audit text | AI (independent pass) |

Each agent has a **distinct scope and real inputs** — that is the bar for existing.

### 4.3 Flexible upload & period segmentation
- Accept a date range spanning **one or many months**.
- Segment transactions by the **normalized date** into period key `YYYY-MM` (ISO year-month). Month *names* are display labels only — never keys (they collide across years).
- After segmentation, **show the detected period buckets and counts** and let the user **confirm or adjust boundaries** before running. Auto-segmentation must never silently mis-split.
- Two input modes, both supported:
  - **(A) Bulk** — one multi-month PDF + Excel, auto-bucketed (relies on date parsing; user confirms).
  - **(B) Per-period** — upload one month at a time (simplest, bulletproof).

### 4.4 Carry-forward model
- Periods are processed in chronological order.
- Each period's **closing balance becomes the next period's opening balance** (only once the period is computed; locked once a human approves it).
- Each period's **unsettled / outstanding items** flow into a **carry-forward pool** available as match candidates in subsequent periods.
- Matching **temporal windows may cross period boundaries** (e.g. a 30-day outstanding-cheque window spanning Jan→Feb). Periods are *ordered*, not *walled*.

### 4.5 Data store
- **SQLite**, single file. Zero setup, survives restarts, replaces n8n's shared static store (race/leak/collision bugs gone by design).
- Money stored **exactly** (integer minor units / kobo, or Decimal-as-text) — never binary floats.
- Results and trace **expire after 1 hour** (one delete query). Optional human-approved periods may persist their locked closing balance for chaining.
- (PostgreSQL is *not* required at this scale and is out of scope; SQLite is the committed store.)

---

## 5. Functional requirements

### 5.1 Upload & ingestion
- MUST accept a PDF in `bank_statement` and an Excel (`.xlsx`/`.xls`) in `cashbook`.
- MUST accept any date range; MUST reject missing files with a descriptive error.
- MUST support drag-and-drop and click-to-upload.

### 5.2 PDF processing
- MUST attempt native text extraction first.
- MUST score quality across: character count, digit density, currency-pattern count, date-pattern detection, banking-keyword presence → `GOOD / SUSPECT / POOR / EMPTY`.
- MUST trigger OCR fallback when quality is `POOR`/`EMPTY` (single, consistent rule — supersedes v1's conflicting "<100 chars" rule).
- MUST pass quality rating + source (`NATIVE`/`OCR`) downstream.
- MUST raise a clear error for unrecoverably poor PDFs (never a silent 500).

### 5.3 Normalization (shared, built once)
- MUST normalize dates to ISO 8601 `YYYY-MM-DD`.
- MUST normalize amounts to **exact decimal** (no floats); strip currency symbols (₦, $, £, €).
- MUST handle accounting negatives `(1,234.56)` → `-1234.56` and `DR/CR` suffixes.
- MUST normalize **both sources to one canonical sign convention** (`+ = money into the account, − = money out`) before matching. The bank statement (`CR→+`, `DR→−`) and the cashbook (mirror image: receipt→+, payment→−) record the same money with **opposite** signs; failing to reconcile this makes exact matching find nothing. Prefer classifying cashbook rows by their receipt/payment column over a DR/CR suffix.
- MUST classify each transaction `DEBIT | CREDIT | UNKNOWN`.
- MUST remove repeated headers / OCR noise; reassemble wrapped description lines.
- MUST extract opening & closing balances, and where present: account name, number, bank, currency, period.
- MUST assign each transaction a **period key** `YYYY-MM` from its date.
- **Standard transaction schema:** `{ date, description, reference, amount, type, runningBalance, period }`.

### 5.4 Cashbook processing
- MUST read all rows; normalize date and amount columns; strip empty columns.
- MUST handle the **category-matrix cashbook** layout (unpivot wide category columns into rows) — a known pain point.
- MUST assign each row a period key.
- MUST cap rows per AI call (see §8) — but never silently drop without recording it in the trace.

### 5.5 Period segmentation & carry-forward
- MUST bucket bank + cashbook items by period key.
- MUST present detected buckets for confirmation/adjustment.
- MUST process periods in order, carrying forward closing→opening balance and the outstanding-item pool.
- MUST allow temporal match windows to cross boundaries.
- MUST **age the carry-forward pool**: an item outstanding beyond a staleness window (default ~90 days / 3 periods) stops being a match candidate and is promoted to a `STALE_OUTSTANDING` exception — so the pool can't grow without bound and permanent errors don't masquerade as "still outstanding."
- MUST support re-running a single period and approving/locking a period.

### 5.6 Matching engine — tiered, rules-first / AI-last
Fraud-system principle: **cheap deterministic rules first, AI only for the ambiguous remainder.**
- **Tier 1 — Exact (deterministic).** Equal amount + date within a **dynamic temporal window** (wider for outstanding cheques ~30 days, tight ~1–2 days for direct deposits) + reference/description agreement. Handles the easy ~90%.
- **Tier 2 — Fuzzy.** Normalized string similarity (`rapidfuzz`/Levenshtein) on cleaned descriptions + tolerant amount/date. Cleans merchant noise (e.g. `PAYPAL *X` → `X`). *(Phonetic/Soundex excluded — not name data.)*
- **Tier 3 — Semantic (in-memory).** For the small leftover set only, optional embedding cosine similarity computed **in memory** (no vector DB). Used to suggest, not auto-confirm.
- **Grouped (many-to-one) matching — required.** A match may link a **group** of lines to one (or a group on) the other side: several cashbook receipts banked together appear as one bank credit; a batch bank line maps to many cashbook entries. A match links `bank_line_ids[]` ↔ `cashbook_entry_ids[]` with the constraint `Σ(side A) == Σ(side B)` (canonical amounts). Use bounded greedy subset-sum within the temporal window (cap group size, e.g. ≤ 8). Strict 1:1 would falsely flag every batched lodgement — so it is **not** sufficient.
- **Invariant:** every bank line and every cashbook row ends in **exactly one** of `matched` / `unmatched` — never both, never neither (enforced + tested). This is a *partition* rule and is independent of match cardinality (a line can belong to exactly one grouped match).
- **Sign convention (pre-match):** bank statement and cashbook record the same money with **opposite signs**; both MUST be normalized to one canonical convention (`+ = money into the account, − = money out`) **before** matching, or exact matching finds nothing. Bank: `CR→+`, `DR→−`; cashbook: the mirror (receipt→+, payment→−).
- **Match types:** `EXACT | FUZZY | SEMANTIC | UNMATCHED`, each with a `match_score` (0.0000–1.0000) and a `cardinality` (`1:1 | 1:N | N:1 | N:M`).
- Code **re-checks** any AI-proposed match before accepting.

### 5.7 Reconciliation maths (per period) — Sections A–E
- A: Balance per bank statement + outstanding items.
- B: Balance per cashbook + bank adjustments.
- C: Proof of agreement (both adjusted balances + `unreconciled_difference`).
- **D: Key statistics.**
- **E: Auditor notes.**
- Adjusted Bank = Closing Bank + Outstanding Deposits − Outstanding Payments.
- Adjusted Cashbook = Closing Cashbook + Bank Credits − Bank Debits ± Timing.
- `reconciliation_status = COMPLETE` **only** when adjusted balances are exactly equal (guarded; never COMPLETE on a non-zero difference).
- MUST populate `unsupported_expenses` and `unresolved_items` arrays.

### 5.8 The two branches
- **Branch B (Monthly):** runs §5.6–5.7 per period with carry-forward.
- **Branch A (Year/Context):** runs the same engine at whole-dataset scope to produce: recurring-payment map, per-category baselines, volume/trend lines, and **"expected but missing"** items.

### 5.9 Orchestrator (system-vs-record attribution)
- MUST check cross-branch **invariants**, deterministically, e.g.:
  - `year_opening == first_period_opening`; `year_closing == last_period_closing`.
  - `Σ(period net change) == year net change`.
  - Every transaction classified once across the year **==** the same summed over periods.
- On a mismatch, MUST **attribute** it:
  - **SYSTEM error** — our matching/segmentation produced an inconsistency (e.g. a boundary/carry-forward bug, a transaction double-counted) → propose the fix.
  - **RECORD error** — the underlying data is genuinely wrong/missing (e.g. an unrecorded bank fee, a missing cashbook entry) → flag with evidence.
- MUST produce per-period verdicts + a **year rollup** (which months balanced, total outstanding, top issues).
- MUST never auto-apply a fix — it proposes; a human approves.

### 5.10 Fraud-inspired risk & anomaly layer
Applied by the Orchestrator over unmatched/flagged items.

**Adopt now (cheap, high value):**
1. **Rules-first, model-last** — deterministic tiers (§5.6) run before any AI/model step. Don't AI everything: it's slower, costlier, less auditable.
2. **Risk scoring (0–100), not yes/no** — every unmatched/flagged item gets a confidence/risk score; only high-risk items are routed to the human review queue. Stops drowning the user.
3. **Benford's Law (leading-digit analysis)** — test the ledger's first-digit distribution; flag deviations as possible manipulation or data-entry error. Cheap, distinctive, on-brand for a revenue body.
4. **Duplicate / near-duplicate detection** — fuzzy amount+date+payee blocking to catch duplicate postings (the "double-spend" analogue).
5. **Reason codes (explainability)** — every flag carries a plain-English reason (e.g. *"₦45,000 debit, no cashbook entry within 30 days"*). Pairs with the auditable Excel.

**Adopt now via the Year branch (in scope — not deferred):**
6. **Amount anomaly detection** — `z-score`/IQR per category, with **Isolation Forest** for "this transaction is weird vs its peers." Unsupervised → needs no labelled data. Powers Context Agent flags.
7. **Velocity / pattern-break detection** — "a recurring payment disappeared" or "volume spiked vs baseline." Only possible because Branch A supplies the history — this is the concrete payoff of the dual-branch design.

**Discipline borrowed from fraud teams:** track precision/recall against a labelled test set; tune thresholds to a target false-positive rate (see §11). Log every human accept/reject from day one (cheap to collect, expensive to backfill) so the system has feedback data available.

### 5.11 Two-pass AI critic
- **Pass 1 (facts):** an AI extracts structured facts/anomalies/timing differences from the **verified** numbers into JSON.
- **Pass 2 (critic):** an independent AI reviews Pass 1, removes false positives, and writes the audit-ready narrative + adjusting-entry suggestions (`Debit/Credit <account> <amount>`).
- The model is told to use **only provided figures** (no invented numbers); code validates required keys; JSON repair on truncation (visible error, not a silent 500).

### 5.12 Output
- Web report (no reload): per-period status badges, year rollup, Sections A–E, key stats, auditor analysis, **risk-ranked** exception list with reason codes, matched/unmatched/unsupported tables, forensic flags (Benford/duplicate/anomaly/missing).
- **Formula-backed XLSX** (XlsxWriter): live `SUM`/`SUMIF`/`VLOOKUP`/`COUNTIF`, US-English function names, recalc-on-open flag set — so every total is traceable. One sheet per period + a rollup sheet + an exceptions sheet.
- Reset / new-run without refresh.

### 5.13 God's-eye trace
- A wrapper records each stage's `{input, output, timing, status, summary, warnings, error, meta}` to SQLite as it finishes.
- Two-level timeline: **batch → period → step**; external/cost steps (OCR, AI) badged with model/tokens.
- `GET /trace/{run_id}` polled live while running; full blobs stored, truncated for display, downloadable as JSON.

---

## 6. Non-functional requirements

| Category | Requirement |
|---|---|
| Performance | Single month < 120s end-to-end; multi-month scales ~linearly, periods processed in parallel where safe. |
| Timeout | AI calls 300s timeout; `/reconcile` is async (returns `run_id`) so polling/trace stay live and nothing blocks. |
| Concurrency | Per-run SQLite rows — no shared mutable store; concurrent runs cannot collide (v1 bug class eliminated). |
| Accuracy | Exact decimal arithmetic throughout; match accuracy targets in §11. |
| Reliability | JSON repair on truncated AI output; required-key validation; failures surfaced, never silent. |
| Security | Keys in `.env` only; CORS locked to the frontend origin (not `*`); shared-secret `X-Webhook-Token` on writes. |
| Privacy | **Light PII masking** (in-process regex/NER for account numbers + obvious IDs) before any cloud AI call, restored after; no Presidio containers. Trace + results expire after 1 hour. |
| Compatibility | Text + scanned PDFs; `.xlsx`/`.xls`; report works in Chrome/Firefox/Safari/Edge. |
| Observability | God's-eye trace; on extraction failure, dump field names + value previews. |

---

## 7. Data schema (logical)

- **batch** `{ id, account_ref, created_at, date_range, status }`
- **period** `{ id, batch_id, period_key (YYYY-MM), opening_balance, closing_balance, status (pending/computed/approved), carry_forward_from }`
- **bank_line** `{ id, period_id, date, description, reference, debit, credit, running_balance, type }` (amounts exact decimal; single-sided. Canonical signed amount = `credit − debit` = + into account / − out; this is what the matcher compares)
- **cashbook_entry** `{ id, period_id, date, document_no, description, category, amount, reconciled }` (amount **canonical**: + = into account, − = out; `category` populated from the matrix-unpivot column and used by per-category anomaly/baseline detection)
- **match** `{ id, period_id, bank_line_ids[], cashbook_entry_ids[], method (EXACT|FUZZY|SEMANTIC), cardinality (1:1|1:N|N:1|N:M), score, matched_at }` (each line/entry belongs to **exactly one** match — partition invariant — but a match may span a group; `Σ` of canonical amounts on both sides must be equal)
- **exception** `{ id, period_id, kind (UNMATCHED|DUPLICATE|ANOMALY|MISSING|VELOCITY|STALE_OUTSTANDING|BENFORD|UNSUPPORTED), risk_score (0–100), reason_code, detail, attribution (SYSTEM|RECORD|UNKNOWN) }`
- **result** `{ period_id, reconciliation_status, sections A–E, auditor_analysis, action_commentary }`
- **trace_step** `{ run_id, period_key|null, step_no, stage_id, status, started_at, ended_at, input, output, summary, warnings, error, meta }`

---

## 8. AI usage

- **Models (config-swappable):** default OpenAI — `gpt-4o-mini` for reconciliation maths + narrative facts, `o3-mini` for hard-leftover matching + critic. Anthropic is a drop-in alternative via config.
- **Two-pass critic** as in §5.11.
- **Prompt caching:** stable rulebook/schema at the front, per-run data at the end → cache the prefix, cut cost/latency.
- **JSON repair:** stack-based close-open; validate required keys; on failure record `status:error` with first 300 chars (visible).
- **Truncation:** cap rows per call; narrative call gets aggregates + top-N variance; matching call gets only leftovers. Every truncation decision written into the trace `summary`.
- **PII masking** applied before every external call; mapping reversed on return.

---

## 9. Error handling (carried + extended)

Carries v1's `ERR-001…012` (PDF empty/poor → OCR; OCR empty → error; cashbook not found → diagnostic dump; context length → truncate; truncated/commented JSON → repair; session expired → re-run; etc.). **New:**
- `ERR-013` Period boundary ambiguous → present buckets for user confirmation.
- `ERR-014` Cross-branch invariant violated → Orchestrator raises a SYSTEM-error flag with the failing invariant.
- `ERR-015` Carry-forward chain broken (missing prior period) → block chaining, prompt for the gap.
- `ERR-016` Matrix-cashbook unpivot failed → diagnostic dump of detected columns.

---

## 10. Acceptance criteria

**Ingestion & segmentation**
- Valid PDF + Excel for a single month → result < 120s.
- A 12-month upload → 12 confirmable period buckets; user can merge/split before running.
- Scanned PDF with poor native text → OCR fires automatically.
- Missing file → descriptive error, no crash.

**Normalization**
- `"03-Jan-2025"` → `"2025-01-03"`; `"₦1,234,567.89 DR"` → `-1234567.89`; `"(45,000.00)"` → `-45000.00`.
- Repeated header rows excluded from transactions.
- Category-matrix cashbook unpivots into one row per category amount.

**Matching & correctness**
- A ₦1,000 receipt is `+1000` in **both** the bank and cashbook after canonical sign normalization (proves the sign-convention step works; without it Tier-1 matches nothing).
- Several cashbook receipts banked as one bank credit match as a single **N:1 grouped match** (`Σ` equal), not three false "unmatched" exceptions.
- Every bank line and every cashbook row appears in **exactly one** of matched/unmatched (partition invariant), regardless of match cardinality.
- Balanced period → `COMPLETE` and `unreconciled_difference == 0`; unbalanced → `NOT COMPLETE` with populated `unresolved_items`.
- Never `COMPLETE` when adjusted bank ≠ adjusted cashbook.
- An outstanding cheque from Jan that clears in Feb matches via the carry-forward pool (not falsely unmatched).

**Dual-branch & orchestrator**
- `Σ(period net change) == year net change`; on violation the Orchestrator flags a SYSTEM error naming the failing invariant.
- A recurring monthly payment present Jan–Feb but absent Mar is flagged as a MISSING item by the Context Agent.
- Each exception carries a `risk_score` and a plain-English `reason_code`, and an attribution (SYSTEM/RECORD/UNKNOWN).

**Forensics**
- Benford check runs on the period's amounts and reports digit-distribution deviation.
- Duplicate postings (same amount+date+payee within tolerance) are flagged.
- An amount far outside its category's distribution is flagged as an ANOMALY.

**Output**
- XLSX contains live formulas that recalculate on open (totals are not hardcoded).
- Report renders in all four browsers; new run without reload.

---

## 11. Accuracy & KPIs (fraud-team discipline)

| Metric | Target | Mechanism |
|---|---|---|
| **Auto-match rate** | ≥ 90% | Tiered exact→fuzzy→semantic |
| **Match precision** | ≥ 99% on labelled test set | Code re-checks AI; partition invariant |
| **False COMPLETE rate** | **0** | Exact-equality guard on Sections C |
| **Exception false-positive rate** | < 5% | Two-pass critic + risk threshold tuning |
| **Reason-code coverage** | 100% of flags | Mandatory reason on every exception |
| Single-month latency | < 120s | Async pipeline, parallel periods |

A small **golden regression test set** (using the messy fixtures) is the ground truth; precision/recall measured on it each build. *(This fills the accuracy-metric gap missing from v1.)*

---

## 12. Build order (phases = order only, all committed)

> Every phase ships something usable and is *born observable* (trace from day one). None of this is "maybe later."

- **Phase 0 — Skeleton + trace plumbing.** FastAPI app, SQLite, stage runner + recorder wrapper, static page shell, async `run_id` + `/status` + `/trace`.
- **Phase 1 — Ingest + normalize.** PDF text + quality score, Excel read incl. matrix unpivot, exact-decimal/date/DR-CR normalization, period bucketing + confirm UI.
- **Phase 2 — Matching core (Tier 1+2) + Sections A–E** for a single period, with the partition invariant + tests.
- **Phase 3 — Carry-forward + monthly branch (Branch B)** across multiple periods; re-run/approve a period.
- **Phase 4 — Year/context branch (Branch A)** + anomaly (z-score/IQR/Isolation Forest) + velocity/missing-pattern detection.
- **Phase 5 — Orchestrator** (cross-branch invariants, system-vs-record attribution, year rollup) + risk scoring + reason codes + Benford + duplicate detection.
- **Phase 6 — AI layer:** two-pass critic, hard-leftover matching (Tier 3 in-memory semantic), PII masking, JSON repair, caching.
- **Phase 7 — OCR fallback** for scanned PDFs.
- **Phase 8 — Output polish:** formula-backed XLSX (per-period + rollup + exceptions sheets), report UI, trace timeline, deploy.

---

## 13. Stack (recommended, committed)

- **Backend:** Python 3.11+ / FastAPI (strongest PDF/Excel/fuzzy libraries; auto `/docs`; async).
- **Parsing:** PyMuPDF/pdfplumber (+ OCR fallback) for PDF; pandas + a fast engine for Excel; `rapidfuzz` for fuzzy; `scikit-learn` for Isolation Forest; `XlsxWriter` for formula-backed output.
- **Store:** SQLite (single file). Runs and user accounts persist; per-run caches expire.
- **Frontend:** multi-page, server-rendered HTML with one vanilla-JS client toolkit
  (`oyorecon/static/luxeron.js`), no build step. Luxeron design system —
  light / dark / system theme. Cookie-session auth; public sign-up at `/signup`
  (first account must be the bootstrap admin); single organisation per deployment.
- **AI:** OpenAI default (`gpt-4o-mini` + `gpt-4o`), provider-swappable via `config.py`
  and in **Settings → Reconciliation engine**.
- **Run:** `python -m oyorecon.web` locally → `http://localhost:8000`; `.env` for keys.
  Production: a Linux VPS (systemd + nginx + certbot), see `deploy/DEPLOY-GO54.md`.

---

## 14. Glossary

- **Period / Period key** — one reconciliation window; canonical key `YYYY-MM`.
- **Carry-forward pool** — outstanding items + closing balance passed from one period to the next.
- **Branch A / Year-context** — whole-dataset analysis for trends and missing patterns.
- **Branch B / Monthly** — period-by-period reconciliation with carry-forward.
- **Orchestrator / Referee** — reconciles the two branches; attributes system-vs-record errors.
- **Two-pass critic** — fact-extraction AI followed by an independent reviewing AI.
- **Risk score** — 0–100 indicator of how much an exception needs human review.
- **Reason code** — the plain-English "why" attached to every flag.
- **Benford's Law** — expected leading-digit distribution of natural ledgers; deviation = possible error/manipulation.
- **Trace / God's-eye** — full recording of every step's input/output for a run.
- **Partition invariant** — every transaction lands in exactly one of matched/unmatched.
```

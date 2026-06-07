# OYO Recon — Formulas, Accounting Principles & Algorithms Reference

Extracted from [PRD.md](file:///c:/Users/Asus/Documents/oyo-recon/PRD.md).

---

## 1. Core Reconciliation Formulas (Sections A–E)

These are the **heart** of every period's reconciliation. From [§5.7](file:///c:/Users/Asus/Documents/oyo-recon/PRD.md#L230-L240):

### Section A — Adjusted Bank Balance

```
Adjusted Bank = Closing Bank Balance
              + Outstanding Deposits (in cashbook, not yet on bank statement)
              − Outstanding Payments (cheques issued, not yet cleared)
```

### Section B — Adjusted Cashbook Balance

```
Adjusted Cashbook = Closing Cashbook Balance
                  + Bank Credits not in Cashbook (e.g. interest earned, direct deposits)
                  − Bank Debits not in Cashbook (e.g. bank charges, direct debits)
```

> [!IMPORTANT]
> **Timing differences belong on the BANK side, not here.** Outstanding deposits and
> uncleared cheques are already handled in Section A. The cashbook side is adjusted
> **only** for items the bank knows about but the book does not yet (charges, interest,
> direct debits/credits, dishonoured cheques). Adding a "± timing" term here would
> double-count the same items that Section A already moved — so it is deliberately omitted.

### Section C — Proof of Agreement

```
Unreconciled Difference = Adjusted Bank − Adjusted Cashbook
```

> [!IMPORTANT]
> `reconciliation_status = COMPLETE` **only when** `Unreconciled Difference == 0` (exact equality).
> The system must **never** mark status as `COMPLETE` on a non-zero difference — this is a hard guard ([§5.7 L238](file:///c:/Users/Asus/Documents/oyo-recon/PRD.md#L238)).

### Section D — Key Statistics

Aggregates per period: total matched, total unmatched, match rate, exception count, risk distribution, etc.

### Section E — Auditor Notes

AI-generated narrative from the two-pass critic, plus any human annotations.

---

## 2. Money Arithmetic Rules

> [!CAUTION]
> **Never use floating-point** for monetary values. This is a hard architectural rule ([§4.5 L178](file:///c:/Users/Asus/Documents/oyo-recon/PRD.md#L178)).

| Rule | Implementation | PRD Reference |
|---|---|---|
| Store as **exact decimal** | Integer minor units (kobo) or `Decimal`-as-text in SQLite | §4.5, §5.3 |
| Python type | `decimal.Decimal` — never `float` | §4.5 |
| Comparison | Exact equality (`==`), never approximate / epsilon | §5.7 |
| Display | Format with commas + 2 decimal places for NGN (₦) | §0, §7 |

---

## 2A. Sign Convention — the #1 reconciliation trap

> [!CAUTION]
> A **bank statement** and a **cashbook** record the *same* money with **opposite signs**.
> If both files are normalized with one blind DR/CR rule, every amount is flipped between
> the two sources and exact matching (`bank.amount == cashbook.amount`) silently finds
> **nothing**. This must be fixed *before* the matching engine runs.

**Why the signs are opposite:**

| Money event | Bank statement marks it | Cashbook records it |
|---|---|---|
| Money **into** the account (receipt, deposit) | **CR** (credit) — the bank owes you more | **Debit** entry |
| Money **out** of the account (payment, cheque) | **DR** (debit) | **Credit** entry |

The bank's view is mirror-image because, to the bank, your deposit is *their* liability.

**The fix — normalize both sources to ONE shared convention before matching:**

```
SHARED CONVENTION (canonical):
    positive amount = money INTO the account
    negative amount = money OUT of the account

Bank statement:  CR → positive,  DR → negative          (as in §3.2)
Cashbook:        receipt/debit-entry → positive,
                 payment/credit-entry → negative         (REVERSED vs the bank)
```

> [!IMPORTANT]
> §3.2 below describes the **bank-statement** rule. The cashbook needs the **opposite**
> DR/CR mapping (or, more reliably, classify cashbook rows by their *receipt vs payment*
> column rather than a DR/CR suffix). After this step, a ₦1,000 receipt is `+1000` in
> **both** sources and Tier-1 exact matching works.

```python
def to_canonical(amount: Decimal, source: str, suffix: str | None) -> Decimal:
    """Convert any source's amount to: +ve = money IN, -ve = money OUT."""
    if source == "bank":
        # bank: CR = money in (+), DR = money out (-)
        return amount if suffix == "CR" else -abs(amount) if suffix == "DR" else amount
    else:  # cashbook — MIRROR of the bank
        # prefer an explicit receipts/payments column over a DR/CR suffix
        return amount if is_receipt else -abs(amount)
```

---

## 3. Normalization Algorithms

From [§5.3](file:///c:/Users/Asus/Documents/oyo-recon/PRD.md#L198-L207):

### 3.1 Date Normalization

```
Input                → Output
"03-Jan-2025"        → "2025-01-03"
"January 3, 2025"    → "2025-01-03"
any recognizable fmt → ISO 8601 YYYY-MM-DD
```

Period key derived as: `YYYY-MM` (first 7 chars of the ISO date).

### 3.2 Amount Normalization (bank-statement rule)

> This is the **bank-statement** mapping. The **cashbook** uses the mirror-image DR/CR
> mapping — see [§2A Sign Convention](#2a-sign-convention--the-1-reconciliation-trap).

```
Input                      → Output (Decimal)
"₦1,234,567.89 DR"        → Decimal("-1234567.89")
"(45,000.00)"              → Decimal("-45000.00")
"$1,234.56"                → Decimal("1234.56")
"1234.56 CR"               → Decimal("1234.56")
```

**Steps:**
1. Strip currency symbols: `₦`, `$`, `£`, `€`
2. Strip commas
3. Detect accounting-negative parentheses `(…)` → prepend `-`
4. Detect `DR` suffix → negate; `CR` suffix → positive
5. Parse to `Decimal`

### 3.3 Transaction Classification

> Classify **after** canonicalization (§2A), from the **sign only** — never from the raw
> DR/CR suffix, because the cashbook's suffix is mirror-image and would mislabel it.
> `type` is the direction of money **from the account's perspective**: into the account =
> CREDIT (inflow), out of the account = DEBIT (outflow). It is the same label for both
> sources once they share the canonical sign.

```python
# amount is already canonical: + = money INTO account, − = money OUT
if amount > 0:
    type = "CREDIT"     # inflow  (bank receipt / cashbook receipt)
elif amount < 0:
    type = "DEBIT"      # outflow (bank payment / cashbook payment)
else:
    type = "UNKNOWN"    # zero / unparseable
```

### 3.4 Cashbook Matrix Unpivot

For category-matrix cashbook layouts ([§5.4 L211](file:///c:/Users/Asus/Documents/oyo-recon/PRD.md#L211)):

```
Wide format:  Date | Desc | Cat_A | Cat_B | Cat_C
Row:          2025-01-05 | "Payment" | 1000 | 0 | 500

→ Unpivoted:
  { date: 2025-01-05, desc: "Payment", category: "Cat_A", amount: 1000 }
  { date: 2025-01-05, desc: "Payment", category: "Cat_C", amount: 500 }
```

Only non-zero category cells become rows.

---

## 4. Matching Engine — Tiered Algorithm

From [§5.6](file:///c:/Users/Asus/Documents/oyo-recon/PRD.md#L221-L228):

### 4.1 Tier 1 — Exact Match (Deterministic)

```python
def exact_match(bank_txn, cashbook_txn):
    amount_match  = bank_txn.amount == cashbook_txn.amount  # exact, canonical Decimal
    date_match    = 0 <= (bank_txn.date - cashbook_txn.date).days <= dynamic_window(bank_txn)
    b_ref, c_ref  = normalize(bank_txn.reference), normalize(cashbook_txn.reference)
    if b_ref and c_ref:
        ref_ok = (b_ref == c_ref)          # both present → must agree
    else:
        # reference missing on a side → DON'T treat empty==empty as a match;
        # require a tighter date window so amount+date alone can't over-match.
        ref_ok = (abs((bank_txn.date - cashbook_txn.date).days) <= 2)
    return amount_match and date_match and ref_ok
```

**Dynamic temporal window:**
- Outstanding cheques: **~30 days**
- Direct deposits / electronic transfers: **~1–2 days**

> [!NOTE]
> The window is best treated as **one-directional**: the bank clears a transaction *on or
> after* the cashbook records it (you write a cheque, the bank clears it days later). So
> prefer `0 <= (bank.date − cashbook.date).days <= window` over a symmetric `abs(...)`.
> A symmetric window is an acceptable, slightly looser starting point.

> Target: handles the easy **~90%** of transactions.

### 4.2 Tier 2 — Fuzzy Match

```python
from rapidfuzz import fuzz

def fuzzy_match(bank_txn, cashbook_txn, threshold=0.80):
    desc_score = fuzz.token_sort_ratio(
        clean_description(bank_txn.description),
        clean_description(cashbook_txn.description)
    ) / 100.0
    
    amount_tolerant = abs(bank_txn.amount - cashbook_txn.amount) <= tolerance
    date_tolerant   = abs(bank_txn.date - cashbook_txn.date) <= extended_window
    
    return desc_score >= threshold and amount_tolerant and date_tolerant
```

**Description cleaning:**
- Strip merchant prefixes (`PAYPAL *X` → `X`)
- Normalize whitespace, case, punctuation
- Library: `rapidfuzz` / Levenshtein
- **No** phonetic/Soundex (not name data)

### 4.3 Tier 3 — Semantic Match (In-Memory)

```python
from sklearn.metrics.pairwise import cosine_similarity

# Only for the SMALL leftover set after Tiers 1+2
embeddings_bank     = embed(leftover_bank_descriptions)
embeddings_cashbook = embed(leftover_cashbook_descriptions)
similarity_matrix   = cosine_similarity(embeddings_bank, embeddings_cashbook)

# Suggest, do NOT auto-confirm
candidates = [(i, j, score) for i, j, score in matrix if score >= sem_threshold]
```

> [!NOTE]
> No vector DB (pgvector excluded). Computed in-memory on the small remainder. Results are **suggestions only** — code re-checks before accepting.

### 4.4 Partition Invariant

```
∀ txn ∈ (bank_lines ∪ cashbook_entries):
    txn.status ∈ { "matched", "unmatched" }
    AND count(txn.status) == 1   # exactly one, never both, never neither
```

This must be **enforced and tested** ([§5.6 L226](file:///c:/Users/Asus/Documents/oyo-recon/PRD.md#L226)).

> [!IMPORTANT]
> The partition invariant says every line is matched **or** unmatched — it does **not**
> require matches to be 1-to-1. See §4.4a: real reconciliation needs grouping.

### 4.4a Many-to-One (grouped) matching

```
Real-world cases the engine MUST handle:
  • Several cashbook receipts banked together → ONE bank credit (the lodgement total).
  • One bank line (e.g. a salary batch) → MANY cashbook entries.

A "match" therefore links a GROUP on one side to one (or a group on) the other:
    match.bank_line_ids      = [b1]
    match.cashbook_entry_ids = [c1, c2, c3]
    constraint: Σ(canonical amounts on side 1) == Σ(canonical amounts on side 2)

Greedy subset-sum within the temporal window finds the group; cap group size
(e.g. ≤ 8 candidates) so the search stays cheap. Every member still lands in
EXACTLY ONE match → the partition invariant holds.
```

> [!CAUTION]
> Strict 1-to-1 matching would falsely flag every batched lodgement as unmatched and
> generate noise exceptions. Grouped matching is **required**, not optional.

### 4.5 Match Metadata

```python
match = {
    "method": "EXACT" | "FUZZY" | "SEMANTIC" | "UNMATCHED",
    "score": Decimal,            # 0.0000 – 1.0000, four decimal places
    "bank_line_ids": [int],      # usually 1, but a LIST to support grouping (§4.4a)
    "cashbook_entry_ids": [int], # usually 1, but a LIST to support grouping (§4.4a)
    "cardinality": "1:1" | "1:N" | "N:1" | "N:M"
}
```

---

## 5. Carry-Forward Model

From [§4.4](file:///c:/Users/Asus/Documents/oyo-recon/PRD.md#L170-L175):

```
Period[N].opening_balance = Period[N-1].closing_balance  (once computed/approved)

Period[N].carry_forward_pool = Period[N-1].unmatched_items  (outstanding items)

# Match candidates for Period[N] include:
candidates = Period[N].own_transactions + carry_forward_pool

# Temporal match window may span boundaries:
# e.g., a 30-day cheque window from Jan 20 → Feb 19
```

> [!IMPORTANT]
> Periods are **ordered, not walled**. The carry-forward pool means a cheque from January can match a clearance in February. The chain is broken if a prior period is missing ([ERR-015](file:///c:/Users/Asus/Documents/oyo-recon/PRD.md#L334)).

> [!CAUTION]
> **The pool must age, or it grows without bound.** Not every unmatched item is a timing
> difference — some are genuine errors that will *never* clear. Apply a **staleness window**
> (e.g. an item outstanding > 90 days / 3 periods stops being a match candidate and is
> promoted to a `STALE_OUTSTANDING` exception for human review). This keeps the candidate
> set small and stops permanent errors from masquerading as "still outstanding."

---

## 6. Cross-Branch Invariants (Orchestrator)

From [§5.9](file:///c:/Users/Asus/Documents/oyo-recon/PRD.md#L245-L254):

### 6.1 Balance Continuity

```
year_opening_balance == periods[0].opening_balance
year_closing_balance == periods[-1].closing_balance
```

### 6.2 Net Change Consistency

```
Σ (period[i].closing_balance - period[i].opening_balance) for all i
    == year_closing_balance - year_opening_balance
```

Or equivalently:
```
Σ (period_net_change) == year_net_change
```

### 6.3 Transaction Classification Consistency

```
Σ (all transactions classified across full year in Branch A)
    == Σ (same transactions summed across individual periods in Branch B)
```

Every transaction must be counted **exactly once** in both views.

### 6.4 Error Attribution

On any invariant violation:

| Attribution | Meaning | Action |
|---|---|---|
| **SYSTEM** | Our matching/segmentation produced an inconsistency (boundary bug, double-count) | Propose a fix |
| **RECORD** | The underlying data is genuinely wrong/missing (unrecorded fee, missing entry) | Flag with evidence |
| **UNKNOWN** | Cannot determine | Escalate to human |

---

## 7. Forensic / Anomaly Detection Algorithms

From [§5.10](file:///c:/Users/Asus/Documents/oyo-recon/PRD.md#L256-L270):

### 7.1 Benford's Law (Leading-Digit Analysis)

```python
import collections
import math
from decimal import Decimal

def benfords_expected():
    """Expected first-digit distribution (Benford's Law)"""
    return {d: Decimal(str(math.log10(1 + 1/d))) for d in range(1, 10)}
    # 1: 30.1%, 2: 17.6%, 3: 12.5%, 4: 9.7%, 5: 7.9%,
    # 6: 6.7%, 7: 5.8%, 8: 5.1%, 9: 4.6%

def leading_digit(a) -> int | None:
    """First SIGNIFICANT digit of any number, ignoring sign, decimal point,
    and leading zeros. 0.0045 → 4, 100.00 → 1, 0 → None."""
    digits = [c for c in str(abs(a)) if c.isdigit()]   # strip sign + '.'
    for c in digits:
        if c != '0':
            return int(c)
    return None                                         # the number is all zeros

def benfords_test(amounts):
    """Test ledger amounts against Benford's distribution"""
    first_digits = [d for d in (leading_digit(a) for a in amounts) if d is not None]
    if len(first_digits) < 300:
        return {"status": "SKIPPED", "reason": "sample too small for Benford (<300)"}
    observed = collections.Counter(first_digits)
    total = len(first_digits)

    expected = benfords_expected()
    # Compare observed vs expected — chi-squared or MAD test
    # Flag significant deviations as possible manipulation/data-entry error
```

> [!NOTE]
> Benford's Law states that in naturally occurring datasets, the leading digit `d` appears with frequency `log₁₀(1 + 1/d)`. Deviations from this distribution can indicate fabricated or manipulated numbers.

> [!CAUTION]
> **High false-positive risk for a revenue body.** Benford only holds for numbers that
> span several orders of magnitude *naturally*. A tax/revenue ledger is full of **fixed,
> repeated, round amounts** (the same fee charged many times), which legitimately fail
> Benford. Therefore:
> - Require a healthy sample (the code skips < 300 numbers).
> - Treat any deviation as **"look closer,"** never as proof of fraud — it only ever raises
>   a `risk_score`, never auto-attributes a RECORD error.
> - Run it on **transaction amounts**, not on derived totals or balances.

### 7.2 Duplicate / Near-Duplicate Detection

```python
from collections import defaultdict

def detect_duplicates(transactions, date_window_days, desc_threshold):
    """Fuzzy blocking: only compare transactions that share a rounded-amount
    'block', so we never do a full O(n²) sweep over the whole ledger."""
    # 1) BLOCK by exact (rounded) amount — duplicates must share an amount.
    blocks = defaultdict(list)
    for t in transactions:
        blocks[t.amount].append(t)          # exact Decimal key; round() first if tolerant

    # 2) Only compare WITHIN each block (tiny groups), not across everything.
    duplicates = []
    for group in blocks.values():
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                if (abs((a.date - b.date).days) <= date_window_days
                        and fuzz.ratio(a.description, b.description) >= desc_threshold):
                    duplicates.append((a, b))
    return duplicates
```

> [!NOTE]
> "Blocking" is the fraud-team trick that makes this scale: candidates can only be
> duplicates if they share a key (here, the amount), so we bucket by that key first and
> compare only inside small buckets. For tolerant amount matching, round to the nearest
> kobo/naira and block on the rounded value.

### 7.3 Amount Anomaly Detection (Z-Score / IQR / Isolation Forest)

```python
from sklearn.ensemble import IsolationForest
import numpy as np

# Method 1: Z-score per category  (SUPPLEMENT, not primary — see TIP below)
def zscore_anomaly(amounts, threshold=3.0):
    if len(amounts) < 2:
        return []
    mean = np.mean(amounts)
    std = np.std(amounts)
    if std == 0:                       # every value identical → no spread, no outliers
        return []
    return [a for a in amounts if abs((a - mean) / std) > threshold]

# Method 2: IQR per category
def iqr_anomaly(amounts, factor=1.5):
    q1, q3 = np.percentile(amounts, [25, 75])
    iqr = q3 - q1
    return [a for a in amounts if a < q1 - factor*iqr or a > q3 + factor*iqr]

# Method 3: Isolation Forest (unsupervised, no labelled data needed)
def isolation_forest_anomaly(feature_matrix):
    clf = IsolationForest(contamination='auto', random_state=42)
    predictions = clf.fit_predict(feature_matrix)
    return predictions == -1  # True = anomaly
```

> [!TIP]
> **Isolation Forest and IQR are the primaries; plain z-score is only a supplement.**
> Z-score is ironically weak at finding outliers — a single large outlier inflates the
> mean and std and **hides itself** ("masking"). IQR (quartile-based) and Isolation Forest
> are robust to this. Use IQR per category for a quick check and Isolation Forest for the
> multivariate "this transaction is weird vs its peers" call.

### 7.4 Velocity / Pattern-Break Detection

```python
def detect_missing_recurring(recurring_map, current_period_transactions):
    """
    recurring_map: { payee: [expected_months] } — built by Branch A (Year/Context)
    Flag any expected recurring payment absent from the current period.
    """
    missing = []
    for payee, expected_periods in recurring_map.items():
        if current_period in expected_periods:
            if not any(t.description matches payee for t in current_period_transactions):
                missing.append({
                    "payee": payee,
                    "expected_period": current_period,
                    "flag": "MISSING_RECURRING"
                })
    return missing

def detect_volume_spike(category_baselines, current_period_totals, threshold=2.0):
    """Flag if a category's total deviates significantly from its baseline"""
    spikes = []
    for cat, baseline in category_baselines.items():
        current = current_period_totals.get(cat, 0)
        if baseline.std > 0 and abs(current - baseline.mean) / baseline.std > threshold:
            spikes.append({
                "category": cat,
                "current": current,
                "baseline_mean": baseline.mean,
                "z_score": (current - baseline.mean) / baseline.std,
                "flag": "VOLUME_SPIKE"
            })
    return spikes
```

---

## 8. Risk Scoring Model

From [§5.10 L261](file:///c:/Users/Asus/Documents/oyo-recon/PRD.md#L261):

```
risk_score: Integer 0–100

0   = informational, likely fine
100 = critical, almost certainly needs human review

Routing rule: only items above a configurable threshold 
              enter the human review queue
```

Every exception must carry:
- `risk_score` (0–100)
- `reason_code` (plain-English explanation)
- `attribution` (SYSTEM | RECORD | UNKNOWN)

---

## 9. PDF Quality Scoring Algorithm

From [§5.2](file:///c:/Users/Asus/Documents/oyo-recon/PRD.md#L192-L196):

```python
def score_pdf_quality(extracted_text):
    """
    Multi-factor quality assessment → GOOD / SUSPECT / POOR / EMPTY
    """
    factors = {
        "char_count":       len(extracted_text),
        "digit_density":    count_digits(extracted_text) / max(len(extracted_text), 1),
        "currency_patterns": count_regex(r'[₦$£€]\s?[\d,]+\.?\d*', extracted_text),
        "date_patterns":    count_regex(r'\d{1,2}[-/]\w{3}[-/]\d{2,4}', extracted_text),
        "banking_keywords": count_keywords(extracted_text, 
                            ['balance', 'debit', 'credit', 'withdrawal', 'deposit', 
                             'transfer', 'statement', 'account'])
    }
    
    # Scoring logic → "GOOD" | "SUSPECT" | "POOR" | "EMPTY"
    # POOR / EMPTY → trigger OCR fallback
```

---

## 10. Excel Formula Patterns (XLSX Output)

From [§5.12](file:///c:/Users/Asus/Documents/oyo-recon/PRD.md#L277-L280):

The output XLSX must use **live Excel formulas**, not hardcoded values:

| Formula | Use Case |
|---|---|
| `SUM(range)` | Column totals for debits, credits, amounts |
| `SUMIF(criteria_range, criteria, sum_range)` | Totals by category, by match status, by period |
| `VLOOKUP(lookup, table, col, FALSE)` | Cross-reference matched items between sheets |
| `COUNTIF(range, criteria)` | Count matched/unmatched, exceptions by type |

> [!IMPORTANT]
> - Use **US-English function names** (not localized names)
> - Set the **recalc-on-open flag** so formulas compute when opened
> - Library: `XlsxWriter`
> - **Every total must be traceable** — an auditor can click any number and see the formula

**Sheet structure:**
- One sheet per period (Sections A–E)
- A rollup/summary sheet
- An exceptions sheet

---

## 11. Key Accounting Principles

### 11.1 Double-Entry Integrity
Every bank transaction should have a corresponding cashbook entry. The reconciliation surfaces where this breaks down.

### 11.2 Period-End Closing
Each period has an opening and closing balance. The closing balance of period N **becomes** the opening balance of period N+1. Once approved/locked, a period's closing balance is immutable.

### 11.3 Outstanding Items
- **Outstanding deposits** — recorded in cashbook but not yet appearing on the bank statement
- **Outstanding payments** — cheques issued (in cashbook) but not yet cleared by the bank
- These are legitimate timing differences, not errors

### 11.4 Timing Differences vs Errors
The system must distinguish:
- **Timing differences** — legitimate delays (cheque clearance, processing lag)
- **Record errors** — genuine mistakes or omissions in either source
- **System errors** — bugs in the reconciliation engine itself

### 11.5 Adjusting Entries
The AI critic (Pass 2) suggests adjusting journal entries in the format:
```
Debit  <account>  <amount>
Credit <account>  <amount>
```

### 11.6 Reconciliation Status Guard

```python
def determine_status(adjusted_bank, adjusted_cashbook):
    diff = adjusted_bank - adjusted_cashbook  # exact Decimal arithmetic
    if diff == Decimal("0"):
        return "COMPLETE"
    else:
        return "NOT COMPLETE"
    # NEVER return COMPLETE for non-zero difference
```

---

## 12. Summary — Implementation Checklist

| # | Item | Where to Implement |
|---|---|---|
| 1 | `Decimal` everywhere for money | Normalization layer, DB schema, all calculations |
| 2 | Adjusted Bank / Adjusted Cashbook formulas | Reconciliation engine (Sections A–C) |
| 3 | Exact-equality status guard | Section C proof-of-agreement |
| 4 | Tiered matching (exact → fuzzy → semantic) | Matching engine |
| 5 | Partition invariant enforcement | Post-matching validation |
| 6 | Carry-forward chain | Period processor |
| 7 | Cross-branch invariants | Orchestrator |
| 8 | Benford's Law test | Forensic layer |
| 9 | Duplicate detection (fuzzy blocking) | Forensic layer |
| 10 | Z-score / IQR / Isolation Forest | Anomaly detection |
| 11 | Velocity / missing-recurring detection | Context Agent (Branch A) |
| 12 | Risk scoring (0–100) + reason codes | Exception layer |
| 13 | PDF quality scoring | Ingestion layer |
| 14 | Excel live formulas (SUM/SUMIF/VLOOKUP/COUNTIF) | XLSX output |
| 15 | System vs Record error attribution | Orchestrator |

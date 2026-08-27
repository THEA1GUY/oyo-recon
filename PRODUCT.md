# PRODUCT.md — OYO Recon

## Register

**Product.** Design serves the task. This is an authenticated internal tool where
an accountant is mid-task, not a marketing surface. Familiarity is a feature;
the interface should disappear into the work.

## What this is

A bank reconciliation system for the **Oyo State Board of Internal Revenue —
Running Cost Account**. It reads the bank statement (the bank's own record) and
the cashbook (the office's own record of money in and out), reconciles them
month by month, and produces a signed, auditable **Bank Reconciliation
Statement** (Sections A–H) plus an itemised explanation of every naira of
variance.

## Users

- **Internal accountants** — daily operators. They know the data cold, work on
  office desktops under fluorescent light, and need density and speed.
- **External auditors** — periodic reviewers. They do not know the system. They
  need to trace any number back to its source without asking anyone.

Both read on screen **and on paper**. The month statement gets printed and
physically signed (Prepared / Reviewed / Approved).

## Purpose

Turn two irreconcilable spreadsheets into one defensible document. The system
must make a reviewer feel that every figure is provable, and make an unexplained
variance impossible to hide.

## Brand personality

**Calm, crafted, editorial.** The philosophy of Clay CRM — a well-made object,
not a dashboard. Generous whitespace, quiet hierarchy, typography doing the work.
Confidence expressed through restraint, never through decoration.

Applied to a financial record this means: one ink, one accent, hairline rules,
tabular numerals, and total arithmetic honesty. The design should feel like a
carefully typeset statement of account, not a product analytics screen.

## Anti-references

Explicitly **not**:

- **Generic SaaS dashboard** — gradient hero-metric cards, rounded pastel tiles,
  decorative icons, "insights" that insist on their own importance.
- **Consumer fintech app** — playful colour, big friendly numbers, celebration
  states. Wrong register for a document that gets signed.
- **Raw spreadsheet in a browser** — undifferentiated grid, no hierarchy. Dense
  but tells you nothing about what matters.
- **Government portal circa 2010** — grey boxes, cramped tables, no whitespace.

## Accessibility & environment

- Light theme only. Office lighting; and the artifact is printed.
- **Print is a first-class citizen.** The on-screen month statement and the
  signed paper statement are the same document. A print stylesheet is required,
  not an afterthought.
- Body text ≥ 4.5:1 contrast. Financial figures must never rely on colour alone
  to convey sign or status — always a symbol or word alongside.
- Tabular numerals everywhere money appears, so columns of figures align.

## Strategic design principles

1. **Provenance over presentation.** Every figure is traceable to the lines that
   produced it. A number the user cannot drill into is a liability.
2. **The variance is the product.** The gap between bank and books, itemised and
   proven to sum, is the reason this software exists. It gets the centre of the
   page.
3. **Never dress up an unknown.** A residual, an unmatched line, a failed
   checksum — these are surfaced plainly, not smoothed away.
4. **Restraint is trust.** Colour carries meaning (over/under, tie/review) and
   nothing else. Decoration would undermine the document.
5. **Screen and paper are equal.** If it cannot be printed and signed, it is not
   finished.

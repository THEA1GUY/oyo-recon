/* ===== Luxeron — the single source of truth for "what state is this in?" =====

   WHY THIS FILE EXISTS

   Three screens describe the same run: the dashboard, the per-month statement,
   and the conversation's result card. Each used to decide for itself what to
   call things, so the same run could be announced three different ways at once
   — "Run #40 — reconciled" at the top, "0 / 12 months that tie" underneath, and
   "every naira accounted for" beside a list of items nobody had explained.

   That is not a wording problem, it is a duplication problem: the same sentence
   was written out by hand in three places, so fixing one fixed nothing. Every
   status word and every claim about the books now comes from here.

   THE DISTINCTION THIS FILE PROTECTS

   Three different questions, which the old code kept collapsing into one:

     FINISHED   — the job ran without crashing. Says nothing about the books.
     ADDS UP    — opening gap + every listed item = closing gap. Arithmetic.
                  If this fails it is a fault in OUR system, not a finding.
     EXPLAINED  — every item has a reason. Listing is not explaining.

   "Reconciled" is a claim about the client's books and requires the last two.
   It is never used to mean "the job finished".
*/
"use strict";

const LUXSTATUS = (() => {

  /* One vocabulary. Progression: Under review → Reconciled → Approved. */
  const LABEL = {
    RECONCILED:  "Reconciled",
    MATERIAL:    "Material — open this first",
    REVIEW:      "Under review",
    BROKEN:      "Does not add up — do not sign",
    NO_CASHBOOK: "No cashbook data",
    TIES:        "Reconciled",
  };

  /* Severity drives COLOUR, and means "how much still needs a human" — never
     the sign of the number. The minus sign already shows direction; a large
     unexplained inflow is not good news because it is positive. */
  const SEVERITY_CLASS = {
    clean: "ok", attention: "warn", severe: "bad", broken: "bad",
  };

  const label = (status) => LABEL[status] || status || "—";

  const severityOf = (m) =>
    m?.severity || (m?.adds_up === false ? "broken" : "attention");

  const severityClass = (m) => SEVERITY_CLASS[severityOf(m)] || "mut";

  /* ---- run-level state, from the months themselves -------------------- */
  function runState(rec) {
    const months = rec?.monthly_results || [];
    const broken = months.filter((m) => m.adds_up === false).length;
    const openItems = months.reduce((n, m) => n + (m.unexplained_count || 0), 0);
    const openMonths = months.filter((m) => (m.unexplained_count || 0) > 0).length;
    const material = months.filter((m) => m.severity === "severe").length;
    const done = months.length - openMonths;

    let key, headline;
    if (!rec || !rec.ok) {
      key = "NONE";      headline = "No completed run";
    } else if (broken) {
      key = "BROKEN";
      headline = `${broken} month${broken === 1 ? "" : "s"} do not add up — do not sign`;
    } else if (openItems) {
      key = "REVIEW";
      // "Analysis complete — review required" is the honest description: the
      // automated pass finished, a person has not yet signed anything off.
      headline = `Analysis complete — review required · ${openItems} item${
        openItems === 1 ? "" : "s"} unexplained across ${openMonths} month${
        openMonths === 1 ? "" : "s"}`;
    } else {
      key = "RECONCILED"; headline = "Reconciled — pending approval";
    }
    return { key, headline, broken, openItems, openMonths, material, done,
             total: months.length };
  }

  /* ---- the proof claim, worded to match what was actually established --- */
  function proofClaim(addsUp, unexplainedCount) {
    if (!addsUp)
      return { ok: false, text: "The components do not sum to the closing gap. "
        + "That is an arithmetic fault in this system, not a finding about the "
        + "books — do not sign this statement until it is fixed." };
    if (unexplainedCount)
      // The old wording, "every naira of the gap is accounted for", claimed the
      // books were understood when all we had done was itemise them.
      return { ok: true, text: `Every naira of the difference has been identified `
        + `and classified, and the proof closes exactly. ${unexplainedCount} `
        + `item${unexplainedCount === 1 ? " has" : "s have"} been identified but `
        + `not yet explained — identified is not explained.` };
    return { ok: true, text: "Every naira of the difference is itemised with a "
      + "reason and the proof closes exactly." };
  }

  return { LABEL, label, severityOf, severityClass, runState, proofClaim };
})();

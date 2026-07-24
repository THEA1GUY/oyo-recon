/* ===== OYO Recon — frontend app =====
   Talks to the JSON API in oyorecon/web.py. All maths happened server-side
   in exact Decimal — this file only draws what the code already proved. */
"use strict";

const $ = (sel) => document.querySelector(sel);
let STATE = null;
let CHARTS = [];
// Month span found in the data; fills the reconcile range picker once.
let PERIODS = { from: null, to: null, loaded: false };

/* Fetch the data's month span once and default the range picker to the full
   span. The engine already buckets everything by YYYY-MM, and an
   <input type="month"> value is exactly that — so no conversion is needed. */
async function ensurePeriods() {
  if (PERIODS.loaded) return;
  PERIODS.loaded = true;                       // guard: only fetch once
  try {
    const p = await (await fetch("/api/periods")).json();
    if (!p.ok || !p.from) { PERIODS.loaded = false; return; }
    PERIODS.from = p.from; PERIODS.to = p.to;
    const f = $("#periodFrom"), t = $("#periodTo");
    // Default to the span found in the data, but do NOT clamp min/max to it:
    // hard limits make the browser's month picker refuse to move off the
    // detected year, which reads as "the calendar is broken". The user may also
    // legitimately want a range the current files only partly cover.
    f.removeAttribute("min"); f.removeAttribute("max");
    t.removeAttribute("min"); t.removeAttribute("max");
    if (!f.value) f.value = p.from;             // don't clobber a user's choice
    if (!t.value) t.value = p.to;
  } catch { PERIODS.loaded = false; }           // let a later render retry
}

/* ---------- palette (Luxeron blue + semantic green/red/amber) ---------- */
const INK = "#0f172a", INK2 = "#475569", MUT = "#64748b";
const BLUE = "#2563eb", BLUE_L = "#93c5fd";
const GREEN = "#16a34a", RED = "#dc2626", AMBER = "#d97706";
const DONUT = ["#2563eb", "#60a5fa", "#a78bfa", "#f59e0b", "#ef4444", "#10b981", "#94a3b8"];

/* ---------- formatting ---------- */
const naira = (v) => {
  const n = Number(v);
  if (!isFinite(n)) return String(v);
  const s = n < 0 ? "−" : "";
  return s + "₦" + Math.abs(n).toLocaleString("en-NG",
    { minimumFractionDigits: 2, maximumFractionDigits: 2 });
};
const short = (v) => {
  const a = Math.abs(v);
  if (a >= 1e9) return (v / 1e9).toFixed(1) + "B";
  if (a >= 1e6) return (v / 1e6).toFixed(1) + "M";
  if (a >= 1e3) return (v / 1e3).toFixed(0) + "K";
  return String(Math.round(v));
};
const esc = (s) => String(s ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const CHECK = `<svg viewBox="0 0 16 16" width="10" height="10" aria-hidden="true">
  <path d="M2.5 8.5l3.5 3.5 7.5-8" stroke="currentColor" stroke-width="2.2"
        fill="none" stroke-linecap="round"/></svg>`;

/* ---------- toasts ---------- */
function toast(msg, kind = "") {
  const el = document.createElement("div");
  el.className = "toast " + kind;
  el.textContent = msg;
  $("#toasts").appendChild(el);
  setTimeout(() => el.remove(), 6000);
}

/* ---------- button spinner ---------- */
function busy(btn, on, label) {
  if (on) {
    btn.dataset.label = btn.innerHTML;
    btn.innerHTML = `<span class="spin"></span> ${label || "Working…"}`;
    btn.disabled = true;
  } else {
    btn.innerHTML = btn.dataset.label || btn.innerHTML;
    btn.disabled = false;
  }
}

/* ---------- count-up ---------- */
function countUp(el, target, fmt) {
  const t0 = performance.now(), dur = 900;
  const tick = (t) => {
    const p = Math.min(1, (t - t0) / dur);
    const eased = 1 - Math.pow(1 - p, 3);
    el.textContent = fmt(target * eased);
    if (p < 1) requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}

/* ---------- charts ---------- */
function chartDefaults() {
  Chart.defaults.color = MUT;
  Chart.defaults.font.family =
    '"Segoe UI Variable Text","Segoe UI",system-ui,sans-serif';
  Chart.defaults.font.size = 10.5;
  Chart.defaults.borderColor = "#e6ebf2";
  Chart.defaults.plugins.legend.labels.boxWidth = 10;
  Chart.defaults.plugins.legend.labels.boxHeight = 10;
  Chart.defaults.plugins.tooltip.backgroundColor = INK;
  Chart.defaults.plugins.tooltip.titleFont = { size: 11 };
  Chart.defaults.plugins.tooltip.bodyFont = { size: 11 };
}
const moneyTip = { callbacks: { label: (c) =>
  (c.dataset.label ? c.dataset.label + ": " : "") +
  naira(c.parsed.y ?? c.parsed) } };
const moneyAxis = { ticks: { callback: (v) => short(v) },
                    grid: { color: "#eef2f7" } };
const plainAxis = { grid: { display: false } };

function makeChart(id, cfg) {
  const el = document.getElementById(id);
  if (!el) return;
  CHARTS.push(new Chart(el, cfg));
}
function killCharts() { CHARTS.forEach((c) => c.destroy()); CHARTS = []; }

/* ---------- dashboard ---------- */
function skeletonDash() {
  $("#dash").innerHTML = `
    <div class="skeleton sk-hero"></div>
    <div class="stats" style="border:0;background:none;gap:12px">
      ${'<div class="skeleton sk-kpi"></div>'.repeat(5)}</div>
    <div class="charts" style="margin-top:22px">
      <div class="skeleton sk-chart span2"></div>
      <div class="skeleton sk-chart"></div>
      <div class="skeleton sk-chart"></div>
    </div>`;
}

function emptyDash(msg) {
  $("#dash").innerHTML = `
    <div class="empty fade">
      <p><b>No reconciliation yet.</b></p>
      <p>${esc(msg)}</p>
    </div>`;
}

function renderDash(r) {
  killCharts();
  if (!r) {
    const s = STATE || {};
    const msg = !s.inputs || !s.inputs.statement_present
      ? "Start with step 1 on the left — add the bank statement and cashbook."
      : !s.plan?.approved
        ? "Build and approve the plan (steps 2–3), then run step 4."
        : "Everything is approved — run the reconciliation on the left.";
    emptyDash(msg);
    return;
  }
  if (!r.ok) { emptyDash(r.error || "The last run was refused."); return; }

  const t = r.tieout || {};
  const months = t.months || [];
  const nTie = months.filter((m) => m.status === "TIES").length;
  const sal = r.salary_months || [];
  const nExact = sal.filter((s) => s.verdict === "EXACT").length;
  const hasFlow = months.length && months[0].bank_in !== undefined;
  const gapNum = Number(t.closing_difference || 0);
  const monthly = r.monthly_results || [];
  const yearSummary = r.year_summary || {};

  // Same claim as the statement's, from the same function — it used to be a
  // second hand-written copy, so fixing one left the other lying.
  const openItems = monthly.reduce((n, m) => n + (m.unexplained_count || 0), 0);
  const claim = LUXSTATUS.proofClaim(t.consistent !== false, openItems);
  const proof = `<span class="${claim.ok ? "ok" : "bad"}">${
    claim.ok ? CHECK : ""} ${esc(claim.text)}</span>`;

  // ============= NEW: Month-by-month reconciliation cards =============
  const monthCards = monthly.map((m, idx) => {
    const mLabel = monthName(m.period);
    // COLOUR MEANS SEVERITY, NEVER SIGN. Sign only says which side is short —
    // it carries no judgement, so painting a huge unexplained inflow green and
    // a trivial shortfall red told the reader the opposite of the truth. The
    // minus sign already shows direction; colour is reserved for "how much of
    // this still needs a human", measured against the client's own materiality.
    const sev = m.severity || (m.adds_up === false ? "broken" : "attention");
    const statusCls = { clean: "ok", attention: "warn", severe: "bad", broken: "bad" }[sev] || "mut";
    const variance = Number(m.variance);
    const varianceCls = statusCls;

    // Variance items (Part 3). Items needing attention (Investigate/Confirm)
    // are highlighted; settled items are muted so the worklist stands out.
    const varianceRows = (m.variance_items || []).map((vi) => {
      const act = vi.action_required || "";
      const needs = /investigate/i.test(act) ? "warn"
                  : /confirm/i.test(act) ? "ok" : "mut";
      return `<tr class="vrow ${needs}">
        <td><span class="tag ${needs}">${esc(vi.group)}</span></td>
        <td>${esc(vi.description)}</td>
        <td class="amt">${naira(vi.amount)}</td>
        <td>${esc(vi.root_cause)}</td>
        <td><span class="act ${needs}">${esc(act)}</span></td>
      </tr>`;
    }).join("");

    return `
    <div class="month-card fade">
      <div class="month-head" onclick="this.parentElement.classList.toggle('open')">
        <div class="month-title">
          <span class="month-label">${esc(mLabel)}</span>
          <span class="tag ${statusCls}">${esc(m.status)}</span>
        </div>
        <div class="month-kpis">
          <span class="mkpi"><b>Difference (bank−books):</b> ${naira(m.difference)}</span>
          <span class="mkpi ${varianceCls}"><b>Unexplained:</b> ${naira(m.unexplained_gross ?? m.variance)}</span>
          <span class="mkpi"><b>Explained:</b> ${m.explained_pct ?? 0}%</span>
          <span class="mkpi"><b>To investigate:</b> ${m.unexplained_count ?? m.needs_confirmation_count ?? 0}</span>
          <span class="mkpi mut" title="Unexplained above this is treated as material for this month, derived from ${naira(m.activity)} of activity"><b>Materiality:</b> ${naira(m.materiality)}</span>
        </div>
        <button class="btn link sm open-stmt"
                onclick="event.stopPropagation();gotoMonth('${esc(m.period)}')"
        >Open statement</button>
        <span class="chevron">▸</span>
      </div>
      <div class="month-body">
        <div class="month-grid">
          <div class="month-section">
            <h4>Balance per Bank Statement</h4>
            <table class="ledger">
              <tr><td>Opening balance</td><td class="amt">${naira(m.bank_opening)}</td></tr>
              <tr><td>Credits (money in)</td><td class="amt">${naira(m.bank_credits)}</td></tr>
              <tr><td>Debits (money out)</td><td class="amt">${naira(m.bank_debits)}</td></tr>
              <tr class="total"><td>Closing balance</td><td class="amt">${naira(m.bank_closing)}</td></tr>
            </table>
          </div>
          <div class="month-section">
            <h4>Balance per Cashbook</h4>
            <table class="ledger">
              <tr><td>Opening balance</td><td class="amt">${naira(m.cashbook_opening)}</td></tr>
              <tr><td>Credits (money in)</td><td class="amt">${naira(m.cashbook_credits)}</td></tr>
              <tr><td>Debits (money out)</td><td class="amt">${naira(m.cashbook_debits)}</td></tr>
              <tr class="total"><td>Closing balance</td><td class="amt">${naira(m.cashbook_closing)}</td></tr>
            </table>
          </div>
        </div>
        <div class="month-adj">
          <h4>Adjustments</h4>
          <table class="ledger">
            <tr><td>Add: Outstanding deposits</td><td class="amt">${naira(m.outstanding_deposits)}</td></tr>
            <tr><td>Less: Outstanding payments</td><td class="amt neg">(${naira(m.outstanding_payments)})</td></tr>
            <tr><td>Add: Unrecorded bank credits</td><td class="amt">${naira(m.unrecorded_bank_credits)}</td></tr>
            <tr><td>Less: Unrecorded bank debits</td><td class="amt neg">(${naira(m.unrecorded_bank_debits)})</td></tr>
          </table>
          <div class="adj-result">
            <div><b>Adjusted Bank Balance:</b> <span class="amt">${naira(m.adjusted_bank_balance)}</span></div>
            <div><b>Adjusted Cashbook Balance:</b> <span class="amt">${naira(m.adjusted_cashbook_balance)}</span></div>
            <div class="variance-line ${varianceCls}">
              <b>UNRECONCILED VARIANCE:</b> <span>${naira(m.variance)}</span>
            </div>
          </div>
        </div>
        ${varianceRows ? `
        <div class="month-breakdown">
          <h4>Itemised Breakdown (Why)</h4>
          <table class="grid">
            <tr><th>Grp</th><th>Description</th><th style="text-align:right">Amount</th><th>Root Cause</th><th>Action Required</th></tr>
            ${varianceRows}
          </table>
        </div>` : ""}
        <div class="month-stats">
          <span>Matched: <b>${m.matched_count}</b></span>
          <span>Unmatched bank: <b>${m.unmatched_bank_count}</b></span>
          <span>Unmatched cashbook: <b>${m.unmatched_cashbook_count}</b></span>
        </div>
      </div>
    </div>`;
  }).join("");

  // The gross-vs-net difference is unexplained items cancelling each other.
  // This states the MEASUREMENT and points at the investigation; it does not
  // name pairs. Deciding that one item is another's other half is judgement,
  // and judgement here belongs to the investigator, which can read narrations
  // and research counterparties — not to a table built from amount overlap.
  const off = (r.variance_first || {}).offsetting || {};
  const offsetNote = Number(off.offsetting || 0) > 0
    ? ` <b>${naira(off.offsetting)}</b> of that cancels within itself — items
        that may be one movement recorded twice. The investigation resolves
        these; each one it cannot resolve is flagged below.`
    : "";

  // ============= Year summary header =============
  const yearHeader = yearSummary.total_months ? `
    <div class="year-summary fade">
      <div class="ys-kpis">
        <div class="stat"><div class="stat-v">${yearSummary.months_that_tie} / ${yearSummary.total_months}</div>
          <div class="stat-l">months fully reconciled</div></div>
        <div class="stat"><div class="stat-v">${yearSummary.months_needing_review}</div>
          <div class="stat-l">months needing review</div></div>
        <div class="stat"><div class="stat-v">${naira(yearSummary.total_variance)}</div>
          <div class="stat-l">still unexplained · net, after opposite months cancel${
            yearSummary.residual_overstates_gap ? ' <span class="warnmark">!</span>' : ""
          }</div></div>
        <div class="stat"><div class="stat-v">${naira(yearSummary.residual_gross)}</div>
          <div class="stat-l">still unexplained · gross, the real workload
            (${yearSummary.residual_items ?? 0} items)</div></div>
        <div class="stat"><div class="stat-v">${yearSummary.arithmetic_consistent ? "✓ YES" : "✗ NO"}</div>
          <div class="stat-l">arithmetic consistent</div></div>
        <div class="stat"><div class="stat-v">${r.matches ?? 0}</div>
          <div class="stat-l">bank transactions matched to cashbook</div></div>
      </div>
    </div>` : "";

  // ============= Legacy chart/table area =============
  const monthRows = months.map((m) => {
    const d = Number(m.difference);
    const cls = d > 0 ? "pos" : d < 0 ? "neg" : "";
    const tag = m.status === "TIES" ? "ok"
      : m.status === "REVIEW" ? "warn" : "mut";
    return `<tr><td>${esc(m.period)}</td>
      <td class="amt">${naira(m.books_net)}</td>
      <td class="amt">${naira(m.bank_net)}</td>
      <td class="amt ${cls}">${naira(m.difference)}</td>
      <td><span class="tag ${tag}">${esc(m.status)}</span></td></tr>`;
  }).join("");

  const topRows = (r.top || []).map((e) =>
    `<tr><td class="amt">${e.risk}</td><td><span class="tag mut">${esc(e.kind)}</span></td>
     <td>${esc(e.detail)}</td></tr>`).join("");

  const salList = (r.salary_lines || []).map((s) => `<li>${esc(s)}</li>`).join("");

  // If the chosen period left records out, say so up front — the calendar is
  // the user's intent, so anything outside it must be disclosed, never folded
  // in quietly.
  const wn = r.window_notice;
  // Each out-of-period group gets a ruling the human can change. Default is
  // "counted" (safe); dropping money requires a reason and is recorded.
  const wnChoices = wn ? (wn.choices || []).map((c) => {
    const dropped = c.decision === "drop";
    return `<div class="wchoice">
      <span class="wc-what"><b>${esc(c.side)}</b> ${esc(c.period)} ·
        ${c.count} item(s) · ${naira(c.total)}</span>
      <span class="wc-state ${dropped ? "bad" : "ok"}">
        ${dropped ? "dropped as a data error" : "counted in opening"}</span>
      <button class="btn sm ${dropped ? "" : "danger"}"
        onclick="ruleWindow('${esc(c.side)}','${esc(c.period)}','${dropped ? "count" : "drop"}')">
        ${dropped ? "Count it — it's real" : "Drop it — it's a data error"}</button>
    </div>`;
  }).join("") : "";
  // Steps that failed without stopping the run. Shown because an empty result
  // and a failed step look identical otherwise.
  const pr = r.problems;
  const problemNotice = pr ? `
    <div class="notice bad fade">
      <b>${esc(pr.headline)}</b>
      <ul>${(pr.problems || []).map((p) =>
        `<li><b>${esc(p.context)}</b> — ${esc(p.error)}${
          p.detail ? ` <i>(${esc(p.detail)})</i>` : ""}</li>`).join("")}</ul>
      <div class="notice-note">${esc(pr.note)}</div>
    </div>` : "";

  // When the unexplained items offset each other the net understates the work
  // and can even exceed the gap — say so rather than let the figure mislead.
  const rc = yearSummary.residual_caveat;
  const residualCaveat = rc ? `
    <div class="notice warn fade">
      <b>The unreconciled figure needs reading with care</b>
      <ul><li>${esc(rc)}</li>
      <li>${esc(naira(yearSummary.residual_offsetting))} of the unexplained
      items cancel against each other — pair those first.</li></ul>
    </div>` : "";

  const windowNotice = wn ? `
    <div class="notice warn fade">
      <b>${esc(wn.headline)}</b>
      <ul>${(wn.details || []).map((d) => `<li>${esc(d)}</li>`).join("")}</ul>
      ${wnChoices}
    </div>` : "";

  $("#dash").innerHTML = `
  <div class="fade">
    ${problemNotice}
    ${windowNotice}
    ${residualCaveat}
    <div class="hero">
      <div class="label">Closing difference at year end · bank − cashbook</div>
      <div class="hero-num" id="heroGap">₦0.00</div>
      <div class="proof">${proof}<span class="sep">·</span>
        ${nTie} of ${months.length} months fully reconciled<span class="sep">·</span>
        run #${r.run_id}</div>
      <p class="hero-note">The gap at <b>one moment</b> — 31 December. The
        &ldquo;still unexplained&rdquo; figures below are summed across every
        month, so they run larger.${offsetNote}</p>
    </div>

    ${yearHeader}

    ${coverageHTML(monthly)}

    ${monthly.length ? `
    <div class="tcard">
      <h3>Month-by-Month Reconciliation</h3>
      <p class="hint">Click any month to expand the full standard accounting breakdown
        with balances, adjustments, variance, and corrective action items.</p>
      ${monthCards}
    </div>` : ""}

    <div class="charts">
      <div class="chartcard span2">
        <h3>Monthly movement — books vs bank</h3>
        <div class="sub">Blue: the cashbook. Green: the bank statement.
          Red line: the gap between them.</div>
        <canvas id="cMonths" height="100"></canvas></div>
      <div class="chartcard">
        <h3>The gap through the year</h3>
        <div class="sub">Running difference, books minus bank.</div>
        <canvas id="cGap" height="185"></canvas></div>
      <div class="chartcard">
        <h3>Flagged items by type</h3>
        <div class="sub">${r.exceptions ?? 0} items, risk-ranked.</div>
        <canvas id="cKinds" height="185"></canvas></div>
      ${hasFlow ? `<div class="chartcard span2">
        <h3>Bank cash flow</h3>
        <div class="sub">Money in vs money out, per month.</div>
        <canvas id="cFlow" height="100"></canvas></div>` : ""}
      ${sal.length ? `<div class="chartcard span2">
        <h3>Payroll vs bank</h3>
        <div class="sub">Green: found exactly in the bank. Amber: close, needs
          a human eye. Red: not paid from this account.</div>
        <canvas id="cSalary" height="100"></canvas></div>` : ""}
    </div>

    <div class="tcard">
      <details>
        <summary>Month-by-month numbers (the table behind the charts)</summary>
        <table class="grid">
          <tr><th>Month</th><th style="text-align:right">Books moved</th>
          <th style="text-align:right">Bank moved</th>
          <th style="text-align:right">Gap</th><th>Status</th></tr>
          ${monthRows}</table>
      </details>
    </div>

    <div class="tcard">
      <h3>Salary check</h3>
      <p class="hint">Did each month's payroll match the bank? "Not found"
         months were not paid from this account — ask where they were paid from.</p>
      <ul class="plain">${salList}</ul>
    </div>

    <div class="tcard">
      <h3>For a human to review</h3>
      <p class="hint">The system flags these — it never fixes them. A person
         checks each one.</p>
      <table class="grid">
        <tr><th style="text-align:right">Risk</th><th>Type</th><th>Detail</th></tr>
        ${topRows}</table>
    </div>
  </div>`;

  countUp($("#heroGap"), gapNum, naira);

  /* charts — flat, thin, editorial */
  const labels = months.map((m) => m.period);
  makeChart("cMonths", {
    data: { labels, datasets: [
      { type: "bar", label: "Books", backgroundColor: BLUE,
        borderRadius: 3, maxBarThickness: 18,
        data: months.map((m) => Number(m.books_net)) },
      { type: "bar", label: "Bank", backgroundColor: GREEN,
        borderRadius: 2, maxBarThickness: 18,
        data: months.map((m) => Number(m.bank_net)) },
      { type: "line", label: "Gap", borderColor: RED, borderWidth: 1.5,
        pointRadius: 2.5, pointBackgroundColor: RED, tension: .3,
        data: months.map((m) => Number(m.difference)) }]},
    options: { plugins: { tooltip: moneyTip },
               scales: { y: moneyAxis, x: plainAxis } } });

  makeChart("cGap", {
    type: "line",
    data: { labels, datasets: [{
      label: "Running gap", fill: true, tension: .3,
      borderColor: RED, borderWidth: 1.5,
      pointRadius: 2.5, pointBackgroundColor: RED,
      backgroundColor: "rgba(185,28,28,.06)",
      data: months.map((m) => Number(m.running ?? 0)) }]},
    options: { plugins: { tooltip: moneyTip, legend: { display: false } },
               scales: { y: moneyAxis, x: plainAxis } } });

  const kinds = r.exceptions_by_kind || {};
  if (Object.keys(kinds).length) {
    makeChart("cKinds", {
      type: "doughnut",
      data: { labels: Object.keys(kinds), datasets: [{
        data: Object.values(kinds), borderWidth: 2, borderColor: "#fff",
        backgroundColor: DONUT }]},
      options: { cutout: "68%", plugins: { legend: { position: "right" } } } });
  }

  if (hasFlow) {
    makeChart("cFlow", {
      type: "bar",
      data: { labels, datasets: [
        { label: "Money in", backgroundColor: GREEN, borderRadius: 2,
          maxBarThickness: 18, data: months.map((m) => Number(m.bank_in)) },
        { label: "Money out", backgroundColor: "#cbd5e1", borderRadius: 3,
          maxBarThickness: 18, data: months.map((m) => Number(m.bank_out)) }]},
      options: { plugins: { tooltip: moneyTip },
                 scales: { y: moneyAxis, x: plainAxis } } });
  }

  if (sal.length) {
    const VC = { EXACT: GREEN, INDIVIDUAL: BLUE, NEAR: AMBER, NOT_FOUND: RED };
    makeChart("cSalary", {
      type: "bar",
      data: { labels: sal.map((s) => s.period), datasets: [{
        label: "Payroll total", borderRadius: 2, maxBarThickness: 34,
        backgroundColor: sal.map((s) => VC[s.verdict] || MUT),
        data: sal.map((s) => Number(s.support_total)) }]},
      options: { plugins: { legend: { display: false }, tooltip: { callbacks: {
          label: (c) => naira(c.parsed.y) + " — " + sal[c.dataIndex].verdict } } },
        scales: { y: moneyAxis, x: plainAxis } } });
  }
}

/* ---------- helper: YYYY-MM to "January 2025" ---------- */
function monthName(period) {
  try {
    const [y, m] = period.split("-");
    const names = ["January","February","March","April","May","June",
                   "July","August","September","October","November","December"];
    return names[parseInt(m, 10) - 1] + " " + y;
  } catch { return period; }
}

/* ---------- workflow rail ---------- */
function setStep(id, state, statusText, statusKind) {
  const el = $(id);
  el.classList.toggle("done", state === "done");
  el.classList.toggle("active", state === "active");
  el.querySelector("[data-dot]").innerHTML =
    state === "done" ? CHECK : el.querySelector("[data-dot]").dataset.n;
  const chip = el.querySelector("[data-chip]");
  chip.textContent = statusText;
  chip.className = "status " + (statusKind || "");
}

function renderRail() {
  const s = STATE;
  const inp = s.inputs;
  const haveFiles = !!(inp && inp.statement_present && inp.cashbook_present);

  if (inp) {
    const files = inp.files || [];
    if (!files.length) {
      $("#fileList").innerHTML = `<div class="fl-empty">No files yet — drop your
        statement, cashbook and payroll sheets above.</div>`;
    } else {
      // Each file gets a role picker: you say what it is, the name is ignored.
      const ROLES = [
        ["statement", "Bank statement"],
        ["cashbook", "Cashbook"],
        ["adhoc", "Support / payroll"],
        ["ignore", "Ignore this file"],
        ["auto", "Auto (guess by name)"],
      ];
      $("#fileList").innerHTML = files.map((f) => {
        const cur = f.pinned ? f.role : "auto";
        const opts = ROLES.map(([v, lbl]) =>
          `<option value="${v}"${v === cur ? " selected" : ""}>${lbl}</option>`
        ).join("");
        const cls = "frole r-" + (f.role || "unknown");
        const tag = f.role === "unknown" && !f.pinned
          ? `<span class="fwarn" title="No role yet — pick one">needs a role</span>`
          : "";
        return `<div class="frow">
          <div class="fmain"><b title="${esc(f.name)}">${esc(f.name)}</b>${tag}</div>
          <div class="fctl">
            <select class="${cls}" data-role="${esc(f.name)}">${opts}</select>
            <button class="frm" data-rm="${esc(f.name)}"
                    title="Remove this file">✕</button>
          </div></div>`;
      }).join("");
    }
  } else {
    $("#fileList").innerHTML = `<i>${esc(s.error || "could not read the folder")}</i>`;
  }

  const plan = s.plan || {};
  const rec = s.reconcile;

  setStep("#step-files", haveFiles ? "done" : "active",
          haveFiles ? "ready" : "needed", haveFiles ? "ok" : "warn");
  setStep("#step-plan",
          plan.exists ? "done" : haveFiles ? "active" : "",
          plan.exists ? "built" : "", plan.exists ? "ok" : "");
  setStep("#step-approve",
          plan.approved ? "done" : plan.exists ? "active" : "",
          plan.approved ? "approved" : plan.exists ? "waiting" : "",
          plan.approved ? "ok" : plan.exists ? "warn" : "");
  setStep("#step-recon",
          rec && rec.ok ? "done" : plan.approved ? "active" : "",
          rec && rec.ok ? "run #" + rec.run_id : plan.approved ? "ready" : "",
          rec && rec.ok ? "ok" : "");

  $("#btnPlan").disabled = !haveFiles;
  $("#btnApprove").disabled = !(plan.exists && !plan.approved);
  const canRecon = plan.approved && haveFiles;
  $("#btnReconcile").disabled = !canRecon;
  $("#periodFrom").disabled = !canRecon;
  $("#periodTo").disabled = !canRecon;
  $("#periodReset").hidden = !canRecon;
  if (haveFiles) ensurePeriods();
  $("#btnViewPlan").hidden = !plan.text;

  const top = $("#topStatus");
  // `rec.ok` means THE JOB FINISHED, not that the books reconcile. Calling that
  // "reconciled" while the same page reports unexplained lines is the single
  // most damaging thing this interface can say to an auditor.
  if (rec && rec.ok)
    top.textContent = `Run #${rec.run_id} — ${LUXSTATUS.runState(rec).headline}`;
  else if (!haveFiles) top.textContent = "Add your files to begin";
  else if (plan.approved) top.textContent = "Plan approved — ready to reconcile";
  else if (plan.exists) top.textContent = "Plan built — awaiting your approval";
  else top.textContent = "Files ready — build the plan";

  $("#btnDownload").hidden = !s.report_ready;
}

/* ---------- state ---------- */
async function refresh(showSkeleton = false) {
  if (showSkeleton) skeletonDash();
  const r = await fetch("/api/state");
  if (r.status === 401) { location.href = "/login"; return; }   // session ended
  STATE = await r.json();
  renderRail();
  renderDash(STATE.reconcile);
  loadRuns();
  // the chat shell keeps its file chips and run list in step with the state
  if (window.CHAT) window.CHAT.onState(STATE);
}

/* ---------- run history (the archive) ---------- */
async function loadRuns() {
  try {
    const out = await (await fetch("/api/runs")).json();
    const runs = (out.runs || []).filter((r) => r.has_result);
    const sel = $("#runSelect");
    sel.hidden = !runs.length;
    if (!runs.length) return;
    sel.innerHTML = runs.map((r) =>
      `<option value="${r.id}">Run #${r.id} · ${
        esc(String(r.created_at || "").slice(0, 16))}</option>`).join("");
    if (STATE?.reconcile?.run_id) sel.value = String(STATE.reconcile.run_id);
  } catch { /* the archive is optional — never break the page over it */ }
}

/* ---------- actions ---------- */
function wire() {
  // remember each step's number before it can be replaced by a check mark
  document.querySelectorAll("[data-dot]").forEach(
    (d) => { d.dataset.n = d.textContent; });

  const doUpload = async (files) => {
    if (!files || !files.length) return;
    const fd = new FormData();
    for (const f of files) fd.append("files", f);
    const dz = $("#dropzone");
    dz.classList.add("loading");
    try {
      const out = await (await fetch("/api/upload", { method: "POST", body: fd })).json();
      toast(`Uploaded ${out.saved} file(s).`);
    } catch { toast("Upload failed.", "bad"); }
    dz.classList.remove("loading");
    refresh();
  };
  $("#fileInput").onchange = (e) => doUpload(e.target.files);
  const dz = $("#dropzone");
  dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("drag"); });
  dz.addEventListener("dragleave", () => dz.classList.remove("drag"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault(); dz.classList.remove("drag"); doUpload(e.dataTransfer.files);
  });

  $("#btnPlan").onclick = async () => {
    busy($("#btnPlan"), true, "Reading…");
    toast("Building the plan — the AI is reading the records (up to a minute).");
    try {
      const out = await (await fetch("/api/plan", { method: "POST" })).json();
      if (out.ok) { toast(`Plan #${out.plan_id} built — read it, then approve.`); openPlan(out.text); }
      else toast(out.error, "bad");
    } catch { toast("Plan failed — is the server still running?", "bad"); }
    busy($("#btnPlan"), false);
    refresh();
  };

  $("#btnApprove").onclick = approve;
  /* Approving from the manual modal must not strand the user: the plan says
     "nothing reconciles until you approve", so after approving we tell them
     what to do next instead of silently closing. */
  $("#planApprove").onclick = async () => {
    $("#planModal").hidden = true;
    await approve();
    toast("Plan approved — say “reconcile” in the conversation to run it.");
  };

  $("#planRevise").onclick = async () => {
    const fb = $("#planFeedback").value.trim();
    if (!fb) { toast("Type what you want changed first."); return; }
    busy($("#planRevise"), true, "Rebuilding…");
    try {
      const out = await (await fetch("/api/plan", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ feedback: fb }) })).json();
      if (out.ok) {
        $("#planText").textContent = out.text;
        $("#planFeedback").value = "";
        $("#planApprove").hidden = false;       // new draft needs new approval
        toast(`Plan #${out.plan_id} rebuilt with your reply — read it, then approve.`);
      } else toast(out.error, "bad");
    } catch { toast("Rebuild failed — is the server still running?", "bad"); }
    busy($("#planRevise"), false);
    refresh();
  };
  $("#btnViewPlan").onclick = () => openPlan(STATE.plan.text);
  $("#planClose").onclick = () => { $("#planModal").hidden = true; };
  $("#planModal").onclick = (e) => { if (e.target.id === "planModal") $("#planModal").hidden = true; };

  $("#btnReconcile").onclick = async () => {
    const from = $("#periodFrom").value, to = $("#periodTo").value;
    if (from && to && from > to) {
      toast("The 'From' month is after the 'To' month — swap them.", "bad");
      return;
    }
    busy($("#btnReconcile"), true, "Reconciling…");
    skeletonDash();
    const span = (from && to) ? ` (${from} → ${to})` : "";
    toast(`Reconciling books vs bank${span} — this takes a minute or two.`);
    try {
      const out = await (await fetch("/api/reconcile", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ period_from: from, period_to: to }) })).json();
      if (out.ok) {
        const w = out.window;
        toast(w ? `Reconciliation complete for ${w.from} → ${w.to}.`
                : "Reconciliation complete (full span).");
      } else toast(out.error || "Reconciliation refused.", "bad");
    } catch { toast("Reconcile failed — is the server still running?", "bad"); }
    busy($("#btnReconcile"), false);
    refresh();
  };

  $("#periodReset").onclick = () => {
    if (!PERIODS.from) return;
    $("#periodFrom").value = PERIODS.from;
    $("#periodTo").value = PERIODS.to;
  };

  $("#runSelect").onchange = async (e) => {
    const id = e.target.value;
    try {
      const out = await (await fetch("/api/runs/" + id)).json();
      if (out.ok === false) { toast(out.error, "bad"); return; }
      renderDash(out);
      toast(`Showing run #${id} from the archive.`);
    } catch { toast("Could not load that run.", "bad"); }
  };

  $("#askForm").onsubmit = ask;
  $("#askLaunch").onclick = toggleAsk;
  $("#askClose").onclick = () => { $("#askPanel").hidden = true; };

  // one handler for every ✕ in the file list (the list re-renders often)
  $("#fileList").onclick = async (e) => {
    const btn = e.target.closest("[data-rm]");
    if (!btn) return;
    const f = btn.dataset.rm;
    if (!confirm(`Remove "${f}" from the system?`)) return;
    try {
      const out = await (await fetch("/api/remove", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: f }) })).json();
      toast(out.ok ? `Removed ${f}.` : out.error, out.ok ? "" : "bad");
    } catch { toast("Remove failed.", "bad"); }
    refresh();
  };

  // Per-file role picker — you tell it what each file is, name doesn't matter.
  $("#fileList").onchange = async (e) => {
    const sel = e.target.closest("[data-role]");
    if (!sel) return;
    const name = sel.dataset.role, role = sel.value;
    try {
      const out = await (await fetch("/api/role", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, role }) })).json();
      if (!out.ok) toast(out.error, "bad");
    } catch { toast("Could not set the role.", "bad"); }
    refresh();
  };
}

async function approve() {
  const out = await (await fetch("/api/approve", { method: "POST" })).json();
  if (out.ok) toast(`Plan #${out.plan_id} approved — you can reconcile now.`);
  else toast(out.error, "bad");
  refresh();
}

function openPlan(text) {
  $("#planText").textContent = text || "(no plan text)";
  $("#planApprove").hidden = !!STATE?.plan?.approved;
  $("#planModal").hidden = false;
}

/* ---------- ask the accountant (floating panel) ---------- */
function bubble(html, cls) {
  const chat = $("#chat");
  const el = document.createElement("div");
  el.className = "msg " + cls;
  el.innerHTML = html;
  chat.appendChild(el);
  chat.scrollTop = chat.scrollHeight;     // scroll the panel, not the page
  return el;
}

function openAsk() {
  $("#askPanel").hidden = false;
  $("#askDot").hidden = true;
  if (!$("#chat").children.length) {
    bubble("Ask me anything about the records — for example: " +
           "“where did the gap come from?” or " +
           "“was the March payroll actually paid?”", "bot");
  }
  $("#askInput").focus();
}

function toggleAsk() {
  if ($("#askPanel").hidden) openAsk();
  else $("#askPanel").hidden = true;
}

async function ask(e) {
  e.preventDefault();
  const q = $("#askInput").value.trim();
  if (!q) return;
  $("#askInput").value = "";
  bubble(esc(q), "user");
  const wait = bubble(
    `<div class="typing"><i></i><i></i><i></i></div>
     <div class="hint">Investigating with the checking tools — this can take a
     minute or two…</div>`, "bot");
  $("#askBtn").disabled = true;
  try {
    const out = await (await fetch("/api/ask", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: q }) })).json();
    if (!out.ok) { wait.innerHTML = `<b>Problem:</b> ${esc(out.error)}`; }
    else {
      const ver = out.unverified.length
        ? `<span class="verified no">Careful — not tool-proven:
           ${esc(out.unverified.join(", "))}</span>`
        : `<span class="verified ok">${CHECK} every figure checked by the code</span>`;
      const trail = out.trail.length
        ? `<details><summary>How it checked (${out.trail.length} tool calls)
           </summary>${out.trail.map((t) => "· " + esc(t)).join("<br>")}</details>`
        : "";
      wait.innerHTML = `${esc(out.answer)}<br>${ver}${trail}`;
    }
  } catch { wait.innerHTML = "<b>Problem:</b> the request failed — is the server running?"; }
  $("#askBtn").disabled = false;
  $("#chat").scrollTop = $("#chat").scrollHeight;
  if ($("#askPanel").hidden) $("#askDot").hidden = false;   // unread mark
}

/* ============================================================================
   THE MONTH STATEMENT — Sections A–H, the signed document.

   It is a route, not a modal: an auditor must be able to send a colleague a
   link to June, press Back, and print the page as the artifact that gets
   signed. A modal has no URL, no history, and fights the print box.
   ========================================================================= */

const CATEGORY_LABEL = {
  // ROUTINE — a legitimate reconciling item; post it or monitor it.
  bank_charge:        ["Bank charges deducted in bank, not in cashbook", "post to the cashbook"],
  direct_credit:      ["Interest / direct credits the cashbook missed", "post to the cashbook"],
  reversal:           ["Reversed / failed transfers credited back", "post the reversal"],
  timing:             ["Recorded on one side, not yet cleared on the other", "monitor next month"],
  pass_through:       ["Funds routed through to other sub-heads", "confirm this is a pass-through"],
  opening_difference: ["Opening balance brought forward", "prior-period timing"],
  // FINDINGS — a genuine problem; investigate.
  duplicate:          ["Duplicate payments or records", "recover / reverse the duplicate"],
  erroneous_payment:  ["Erroneous or excess payments", "recover from the beneficiary"],
  unrecorded_credit:  ["Unidentified credits into the bank", "trace the source, then post"],
  unrecorded_debit:   ["Unexplained money out of the bank", "investigate — possible loss"],
  other:              ["Unclassified — needs a human", "investigate"],
};

// Which categories are ROUTINE (post/monitor) vs a FINDING (investigate). Must
// mirror EXPLAINED_CATEGORIES in schemas.py.
const ROUTINE_CATS = new Set(
  ["bank_charge", "direct_credit", "reversal", "timing", "pass_through", "opening_difference"]);
// A big routine item the AI proposed but a human hasn't signed off yet: it does
// NOT count as settled — it sits in its own "awaiting confirmation" pile.
const isPending = (i) => i.needs_confirmation && i.confirmed !== true;
const isRoutine = (i) => ROUTINE_CATS.has(i.category) && !isPending(i);
const isFinding = (i) => !ROUTINE_CATS.has(i.category) && !isPending(i);

function gotoMonth(period) {
  history.pushState({ period }, "", `/month/${period}`);
  renderRoute();
}
/* The dashboard is now a produced artifact, not the front door — it lives at
   /report. `gotoDash` is kept because the month statement's "← All months"
   button calls it, and that button should return to the report it came from. */
function gotoReport() {
  history.pushState({}, "", "/report");
  renderRoute();
}
function gotoDash() { gotoReport(); }
function gotoConvo() {
  history.pushState({}, "", "/");
  renderRoute();
}
window.addEventListener("popstate", renderRoute);

/* One place decides what the URL means. Called on boot and on every nav.
   Three surfaces: the conversation (/), the dashboard (/report), and a month
   statement (/month/YYYY-MM). `data-route` on <body> drives the chrome. */
function renderRoute() {
  const m = location.pathname.match(/^\/month\/(\d{4}-\d{2})$/);
  const convo = $("#convo"), dash = $("#dash"), stmt = $("#statement");
  const nav = $("#reportNav");
  const route = m ? "month" : location.pathname === "/report" ? "report" : "convo";
  document.body.dataset.route = route;

  convo.hidden = route !== "convo";
  dash.hidden = route !== "report";
  if (nav) nav.hidden = route !== "report";
  stmt.hidden = route !== "month";
  if (route === "month") renderStatement(m[1]);
  else stmt.innerHTML = "";

  /* Chart.js freezes a canvas's pixel size at draw time. The dashboard is drawn
     before the route is known — and the conversation runs full-bleed — so a
     chart sized against the wrong container would spill past the page and give
     the whole document a sideways scrollbar. Re-measure on entry. */
  if (route === "report") CHARTS.forEach((c) => c.resize());
}

function findMonth(period) {
  const rec = STATE?.reconcile;
  return (rec?.monthly_results || []).find((x) => x.period === period) || null;
}

function renderStatement(period) {
  const el = $("#statement");
  const html = statementHTML(period, true);
  if (html === null) {            // deep link before a run exists — teach, don't blank
    el.innerHTML = `<article class="statement"><p class="verdict" data-status="NONE">
      No reconciliation has been run for ${esc(monthName(period))} yet.</p>
      <button class="btn ghost sm" onclick="gotoConvo()">Overview</button></article>`;
    return;
  }
  el.innerHTML = html;
}

/* The statement as a string, so the same renderer serves BOTH the on-screen
   route and the whole-report print (chat.js). `withNav` adds the screen-only
   back/print buttons; the print document passes false. Returns null when the
   month has no result — the caller decides what to say about that. */
function statementHTML(period, withNav) {
  const m = findMonth(period);
  if (!m) return null;

  const items = m.reconciling_items || [];
  const residual = Number(m.variance_residual || 0);

  // Group by cause. 2,500 rows is a spreadsheet; five causes is a report.
  const groups = {};
  for (const it of items) (groups[it.category] ||= []).push(it);
  const order = Object.keys(groups).sort(
    (a, b) => Math.abs(sumOf(groups[b])) - Math.abs(sumOf(groups[a])));

  const openingGap = Number(m.bank_opening) - Number(m.cashbook_opening);
  const closingGap = Number(m.bank_closing) - Number(m.cashbook_closing);
  const proven = Math.abs(openingGap + sumAll(items) + residual - closingGap) < 0.005;

  return `
  <article class="statement">
    ${withNav ? `<div class="stmt-nav no-print">
      <button class="btn ghost sm" onclick="gotoReport()">← All months</button>
      <button class="btn sm" onclick="window.print()">Print statement</button>
    </div>` : ""}

    <header class="statement-head">
      <h1>Bank Reconciliation Statement</h1>
      <p class="org">Oyo State Board of Internal Revenue — Running Cost Account</p>
      <p class="meta">Period: ${esc(monthName(period))} &nbsp;·&nbsp; Status: ${esc(LUXSTATUS.label(m.status))}</p>
    </header>

    ${verdictHTML(m, items)}
    ${rateHTML(m)}

    <section class="stmt-sec"><h2>A · Balance per Bank Statement</h2>
      ${row("Opening balance", m.bank_opening)}
      ${row("Credits (money in)", m.bank_credits)}
      ${row("Debits (money out)", m.bank_debits)}
      ${row("Closing balance per bank", m.bank_closing, "subtotal")}
    </section>

    <section class="stmt-sec"><h2>E · Balance per Cashbook</h2>
      ${row("Opening balance", m.cashbook_opening)}
      ${row("Credits (money in)", m.cashbook_credits)}
      ${row("Debits (money out)", m.cashbook_debits)}
      ${row("Closing balance per cashbook", m.cashbook_closing, "subtotal")}
    </section>

    <section class="stmt-sec variance"><h2>F · Variance</h2>
      ${row("Opening gap brought forward", openingGap)}
      ${row("Closing gap (bank − cashbook)", closingGap, "subtotal")}
    </section>

    ${tiersHTML(items, closingGap)}

    <section class="stmt-sec"><h2>Proof</h2>
      ${proofHTML(order, groups, openingGap, residual, closingGap, proven, m.unexplained_count || 0)}
    </section>

    <footer class="authorisation">
      <div><span class="sigline"></span>Prepared by / Date</div>
      <div><span class="sigline"></span>Reviewed by / Date</div>
      <div><span class="sigline"></span>Approved by / Date</div>
    </footer>
  </article>`;
}

const sumOf = (arr) => arr.reduce((a, i) => a + Number(i.amount), 0);
const sumAll = (arr) => arr.reduce((a, i) => a + Number(i.amount), 0);

function row(label, amount, cls = "") {
  return `<div class="stmt-row ${cls}"><span>${esc(label)}</span>
          <span class="amt">${naira(amount)}</span></div>`;
}

function verdictHTML(m, items) {
  if (m.status === "NO_CASHBOOK")
    return `<p class="verdict" data-status="NO_CASHBOOK">No cashbook data for this month — nothing to reconcile against.</p>`;

  const gap = Number(m.bank_closing) - Number(m.cashbook_closing);
  const findings = items.filter(isFinding);
  const pending = items.filter(isPending);
  const fTot = sumOf(findings), pTot = sumOf(pending);

  // Two questions, kept apart. ADDS UP = the page's arithmetic closes.
  // EXPLAINED = every item has a reason. A month may add up perfectly and still
  // be entirely unexplained; saying "reconciles" for that is the contradiction
  // an auditor catches first.
  const addsUp = m.adds_up !== false;
  const unexCount = m.unexplained_count ?? 0;
  const unexValue = Number(m.unexplained_value || 0);

  if (!addsUp)
    return `<p class="verdict" data-status="BROKEN">${esc(monthName(m.period))} does not add up.
      The listed items miss <b class="amt">${naira(Math.abs(Number(m.proof_gap || 0)))}</b>
      of the <b class="amt">${naira(Math.abs(gap))}</b> difference. This is a fault in
      <b>this system</b>, not a finding about the books — do not sign it.</p>`;

  if (unexCount)
    return `<p class="verdict" data-status="REVIEW">${esc(monthName(m.period))} is under review.
      The full <b class="amt">${naira(Math.abs(gap))}</b> difference is itemised below and adds up,
      but <b class="amt">${naira(Math.abs(unexValue))}</b> across <b>${unexCount}</b>
      item${unexCount === 1 ? "" : "s"} has <b>no explanation yet</b>. Listed is not explained.</p>`;

  if (m.status === "TIES" || m.status === "RECONCILED" || (!findings.length && !pending.length))
    return `<p class="verdict" data-status="TIES">${esc(monthName(m.period))} reconciles.
      Every naira of the <b class="amt">${naira(Math.abs(gap))}</b> difference is itemised
      below with a reason, and the proof closes exactly.</p>`;

  // Lead with the number that matters: the genuine findings, not the raw gap.
  const findingBit = findings.length
    ? `<b class="amt">${naira(Math.abs(fTot))}</b> in <b>${findings.length}</b>
       unexplained finding${findings.length === 1 ? "" : "s"} to investigate`
    : `no unexplained findings`;
  const pendBit = pending.length
    ? ` &nbsp;·&nbsp; <b class="amt">${naira(Math.abs(pTot))}</b> awaiting your confirmation`
    : "";
  return `<p class="verdict" data-status="REVIEW">${esc(monthName(m.period))}:
    ${findingBit}.${pendBit}
    <span class="v-diff">Total bank–cashbook difference ${naira(Math.abs(gap))}.</span></p>`;
}

/* A diagnostic sentence, not a gauge. A low rate can be CORRECT (bank-only
   charges legitimately have no cashbook twin), so no ring, no "get to 100%". */
function rateHTML(m) {
  const r = m.match_rate ?? 0;
  const band = r >= 60 ? "high" : r >= 25 ? "mid" : "low";
  const cbTot = m.cashbook_line_count || 0;
  // Never show a negative pairing. If the total is missing the subtraction is
  // meaningless, so say so rather than print an impossible number.
  const cbMatched = Math.max(0, cbTot - (m.unmatched_cashbook_count || 0));
  const bkTot = m.bank_line_count || 0;
  const bkOut = m.unmatched_bank_count || 0;
  // "unexplained" was the wrong word here and clashed with the verdict: an
  // unmatched line is one with no counterpart found, which is a normal and
  // often correct outcome (a bank charge has no cashbook twin). Whether the
  // GAP is explained is a separate question, answered by the worklist.
  return `<p class="rate" data-band="${band}">
    <b>${r}%</b> of lines paired ·
    <b>${bkTot - bkOut}</b> of <b>${bkTot}</b> bank lines paired,
    <b>${bkOut}</b> outstanding ·
    <b>${cbMatched}</b> of <b>${cbTot}</b> cashbook rows paired,
    <b>${cbTot - cbMatched}</b> outstanding</p>
  <p class="rate" data-band="${m.severity === "clean" ? "high"
      : m.severity === "attention" ? "mid" : "low"}">
    <b>${m.explained_pct ?? 0}%</b> of the difference is explained ·
    <b>${naira(m.unexplained_gross ?? 0)}</b> still unexplained against a
    materiality of <b>${naira(m.materiality ?? 0)}</b>
    (${naira(m.activity ?? 0)} of activity this month)</p>`;
}

/* Section H, split into the two tiers a reader actually needs: routine items to
   post/monitor, and genuine findings to investigate — plus any big item the AI
   proposed that still needs a human's sign-off. */
function tiersHTML(items, gap) {
  const routine = items.filter(isRoutine);
  const pending = items.filter(isPending);
  const findings = items.filter(isFinding);

  const tier = (cls, heading, sub, list) => {
    if (!list.length) return "";
    const groups = {};
    for (const it of list) (groups[it.category] ||= []).push(it);
    const order = Object.keys(groups).sort(
      (a, b) => Math.abs(sumOf(groups[b])) - Math.abs(sumOf(groups[a])));
    return `
    <section class="stmt-sec tier ${cls}">
      <div class="tier-head">
        <h2>${esc(heading)}</h2>
        <span class="tier-total amt">${naira(sumOf(list))}</span>
      </div>
      <p class="tier-sub">${esc(sub)}</p>
      ${order.map((c) => groupHTML(c, groups[c])).join("")}
    </section>`;
  };

  // An empty list only means the books tie when the gap is genuinely nil. If
  // there IS a gap and nothing is listed against it, the itemiser produced
  // nothing — a failure, and it must not be worded as a clean result.
  if (!items.length)
    return `<section class="stmt-sec"><h2>H · Reconciling items</h2>
      <p class="hint">${Math.abs(gap) < 0.005
        ? "No difference to reconcile this month — the books tie."
        : "<b>No items were produced against a non-zero difference.</b> This is a "
          + "failure of the itemiser, not evidence that the books tie."}</p></section>`;

  return `
  <div class="tier-wrap">
    ${tier("findings", "H · Unreconciled findings — investigate",
           "Genuine problems that do not fit any routine reconciling item. This is the number to act on.",
           findings)}
    ${pending.length ? tier("pending", "Awaiting your confirmation",
           "Large items the AI proposes as routine (e.g. a pass-through). They stay in the variance until you confirm.",
           pending) : ""}
    ${tier("routine", "Routine reconciling items — post or monitor",
           "Legitimate timing and recording differences. Post them to the cashbook or watch for them to clear; not a cause for alarm.",
           routine)}
  </div>`;
}

/* #12 — the table an auditor looks for first: how much of the data did the
   system actually account for? Every figure is a real count already carried on
   each month; nothing here is derived by guesswork. "Outstanding" is the
   honest word — an unmatched line is often CORRECT (a bank charge has no
   cashbook twin), so it is not called "missing". */
function coverageHTML(monthly) {
  if (!monthly.length) return "";
  const sum = (k) => monthly.reduce((n, m) => n + (Number(m[k]) || 0), 0);
  const bank = sum("bank_line_count"), cb = sum("cashbook_line_count");
  const bankOut = sum("unmatched_bank_count"), cbOut = sum("unmatched_cashbook_count");
  const matched = sum("matched_count");
  const unex = sum("unexplained_count");
  if (!bank && !cb) return "";
  const pct = (n, d) => d ? `${(100 * n / d).toFixed(1)}%` : "—";
  const row = (label, val, note, cls) => `<tr class="${cls || ""}">
    <td>${esc(label)}</td><td class="amt">${val.toLocaleString("en-NG")}</td>
    <td class="why">${esc(note)}</td></tr>`;
  return `
  <div class="tcard">
    <h3>Coverage</h3>
    <p class="hint">How much of the data the system accounted for. Outstanding
      lines are not errors — many legitimately have no counterpart.</p>
    <table class="items cov">
      <thead><tr><th>Metric</th><th class="amt">Count</th><th>Meaning</th></tr></thead>
      <tbody>
        ${row("Bank transactions read", bank, "lines on the statement")}
        ${row("Cashbook entries read", cb, "rows in the office's own record")}
        ${row("Matched to each other", matched, `${pct(matched, bank)} of bank lines`, "ok")}
        ${row("Bank lines outstanding", bankOut, "no cashbook counterpart found", bankOut ? "warn" : "")}
        ${row("Cashbook rows outstanding", cbOut, "no bank counterpart found", cbOut ? "warn" : "")}
        ${row("Still unexplained", unex, "identified, but no reason yet — the worklist",
              unex ? "bad" : "ok")}
      </tbody>
    </table>
  </div>`;
}

function groupHTML(cat, list) {
  const [title, dir] = CATEGORY_LABEL[cat] || [cat, ""];
  const total = sumOf(list);
  const rows = list
    .slice()
    .sort((a, b) => Math.abs(Number(b.amount)) - Math.abs(Number(a.amount)))
    .map((i) => `<tr>
        <td>${esc(i.date || "—")}</td>
        <td class="side">${esc(i.side)}</td>
        <td class="desc">${esc(i.description || "")}</td>
        <td class="amt">${naira(i.amount)}</td>
        <td class="why">${esc(i.root_cause || "")}</td>
        <td class="do">${esc(i.action || "")}</td>
      </tr>`).join("");
  // Big groups collapse: 1,387 bank charges must not bury four real causes.
  const open = list.length <= 12 ? " open" : "";
  return `
  <details class="group"${open} data-category="${esc(cat)}">
    <summary>
      <span class="g-title">${esc(title)}</span>
      <span class="g-dir">${esc(dir)}</span>
      <span class="g-count">${list.length} item${list.length === 1 ? "" : "s"}</span>
      <span class="g-total amt">${naira(total)}</span>
    </summary>
    <table class="items">
      <thead><tr><th>Date</th><th>Side</th><th>Description</th>
        <th class="amt">Impact</th><th>Root cause</th><th>Action</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>
  </details>`;
}

/* The single most trust-building element on the page. If the classified items
   don't sum to the gap, that remainder is the most interesting number here —
   so it is shown, never absorbed. */
function proofHTML(order, groups, openingGap, residual, closingGap, proven, unexplainedCount) {
  const comps = order.map((c) => {
    const [title] = CATEGORY_LABEL[c] || [c];
    return row(title, sumOf(groups[c]));
  }).join("");
  return `
  <div class="proof" data-proven="${proven}">
    <h3>Proof of variance</h3>
    ${row("Opening gap brought forward", openingGap)}
    ${comps}
    ${residual !== 0
      ? row("NOT ACCOUNTED FOR — system fault", residual, "residual-flag")
      : ""}
    ${row("Total — must equal the closing gap", closingGap, "subtotal")}
    <p class="proof-verdict">${(() => {
      const c = LUXSTATUS.proofClaim(proven, unexplainedCount);
      return `${c.ok ? CHECK : ""} ${esc(c.text)}`;
    })()}</p>
  </div>`;
}

/* A collapsed <details> is hidden by the browser's own UA rules, which CSS in
   @media print cannot reliably override. So open every group before printing
   and restore afterwards — a signed sheet must never omit evidence. */
let _reopen = [];
window.addEventListener("beforeprint", () => {
  _reopen = [...document.querySelectorAll("#statement details.group:not([open])")];
  _reopen.forEach((d) => (d.open = true));
});
window.addEventListener("afterprint", () => {
  _reopen.forEach((d) => (d.open = false));
  _reopen = [];
});

/* ============================================================================
   The surface chat.js is allowed to use. Keeping it explicit means the chat
   shell never reaches into this file's internals, and the money formatter,
   the router and the statement renderer stay single-sourced here.
   ========================================================================= */
window.LUX = {
  refresh, toast, renderDash,
  naira, esc, monthName, row,
  gotoMonth, gotoReport, gotoConvo,
  statementHTML,
  get state() { return STATE; },
};

/* ---------- boot ---------- */
chartDefaults();
wire();
if (window.CHAT) window.CHAT.build();
skeletonDash();
refresh().then(renderRoute);

/* Rule on records outside the chosen period. Dropping money changes the
   reported figures, so we insist on a reason and record who decided. */
async function ruleWindow(side, period, decision) {
  let reason = "";
  if (decision === "drop") {
    reason = window.prompt(
      `Why is the ${side} record dated ${period} being dropped?\n\n` +
      `It will be excluded and the opening balance left as the file states.\n` +
      `This changes the reported figures and is recorded against you.`) || "";
    if (!reason.trim()) { toast("Cancelled — a reason is required to drop records."); return; }
  }
  try {
    const out = await (await fetch("/api/window-decision", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ side, period, decision, reason }),
    })).json();
    if (!out.ok) { toast(out.error || "Could not record that decision."); return; }
    toast(decision === "drop"
      ? "Recorded. Re-run the reconciliation to apply it."
      : "Recorded as genuine. Re-run the reconciliation to apply it.");
  } catch (e) {
    toast("Could not reach the server to record that decision.");
  }
}

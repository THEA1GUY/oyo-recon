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
  if (v === null || v === undefined || v === "") return "—";
  const n = Number(v);
  if (!isFinite(n)) return "—";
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
/* Theme: LUXTHEME owns the state; this only wires the button. */
function initTheme() {
  if (typeof LUXTHEME === "undefined") return;
  LUXTHEME.init();
  const b = document.querySelector("[data-theme-toggle]");
  if (!b) return;
  const paint = () => {
    const dark = LUXTHEME.current() === "dark";
    b.textContent = dark ? "☀" : "☾";
    b.title = `Switch to ${dark ? "light" : "dark"} theme`;
  };
  paint();
  // Charts bake the palette in at construction, so they are rebuilt rather
  // than restyled — otherwise axis and grid colours stay from the old theme.
  b.addEventListener("click", () => {
    LUXTHEME.toggle();
    paint();
    chartDefaults();                       // re-read tokens for the new theme
    if (typeof refresh === "function") refresh(false);
  });
}
document.addEventListener("DOMContentLoaded", initTheme);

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
/* Read a theme token at call time. The chart colours used to be JS constants,
   which meant a chart drawn in the dark theme kept light-theme axis text —
   invisible. Tokens are the single source, so they are read from the document,
   not duplicated here. */
function tok(name, fallback) {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name);
  return (v || "").trim() || fallback;
}

function chartDefaults() {
  Chart.defaults.color = tok("--mut", MUT);
  Chart.defaults.font.family =
    '"Inter","Segoe UI Variable Text","Segoe UI",system-ui,sans-serif';
  Chart.defaults.font.size = 10.5;
  Chart.defaults.borderColor = tok("--line", "#e6ebf2");
  Chart.defaults.plugins.legend.labels.boxWidth = 10;
  Chart.defaults.plugins.legend.labels.boxHeight = 10;
  Chart.defaults.plugins.tooltip.backgroundColor = tok("--ink", INK);
  Chart.defaults.plugins.tooltip.bodyColor = tok("--paper", "#fff");
  Chart.defaults.plugins.tooltip.titleColor = tok("--paper", "#fff");
  Chart.defaults.plugins.tooltip.titleFont = { size: 11 };
  Chart.defaults.plugins.tooltip.bodyFont = { size: 11 };
}
const moneyTip = { callbacks: { label: (c) =>
  (c.dataset.label ? c.dataset.label + ": " : "") +
  naira(c.parsed.y ?? c.parsed) } };
const moneyAxis = { ticks: { callback: (v) => short(v) },
                    grid: { color: tok("--line", "#eef2f7") } };
const plainAxis = { grid: { display: false } };

/* Every chart is registered with its config so it can be REBUILT, not just
   drawn: the type switcher and the theme toggle both need to reconstruct a
   chart from scratch (Chart.js bakes colours and type in at construction). */
const CHART_REG = {};
function makeChart(id, cfg) {
  const el = document.getElementById(id);
  if (!el) return;
  CHART_REG[id] = { cfg, chart: new Chart(el, cfg) };
  CHARTS.push(CHART_REG[id].chart);
}
function killCharts() {
  CHARTS.forEach((c) => c.destroy());
  CHARTS = [];
  for (const k of Object.keys(CHART_REG)) delete CHART_REG[k];
}

/* Chart controls: a bar/line switch on every chart card. The switch changes
   HOW the same numbers are drawn — never which numbers. Customising the data
   would make two people looking at the same run see different figures, which
   in this product is a defect, not a feature. */
function chartControls(id) {
  return `<div class="cctl no-print">
    <select data-ctype="${id}" title="How to draw this chart" aria-label="Chart style">
      <option value="">Default</option>
      <option value="bar">Bars</option>
      <option value="line">Lines</option>
      <option value="area">Filled lines</option>
    </select>
  </div>`;
}

document.addEventListener("change", (e) => {
  const sel = e.target.closest("[data-ctype]");
  if (!sel) return;
  const reg = CHART_REG[sel.dataset.ctype];
  if (!reg) return;
  const want = sel.value;
  const cfg = reg.cfg;
  for (const ds of cfg.data.datasets) {
    if (!ds._origType) ds._origType = ds.type || cfg.type || "bar";
    if (!want) { ds.type = ds._origType; ds.fill = ds._origFill ?? ds.fill; continue; }
    if (ds._origFill === undefined) ds._origFill = ds.fill;
    ds.type = want === "area" ? "line" : want;
    ds.fill = want === "area";
  }
  const idx = CHARTS.indexOf(reg.chart);
  reg.chart.destroy();
  reg.chart = new Chart(document.getElementById(sel.dataset.ctype), cfg);
  if (idx >= 0) CHARTS[idx] = reg.chart;
});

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
  const claim = LUXSTATUS.proofClaim(t.consistent !== false, openItems,
    { closingCheckAvailable: t.closing_check_available });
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
    // Settled ones collapse behind a toggle — the audit trail stays, but the
    // document is not crammed with "Settled — no action" rows.
    const viList = m.variance_items || [];
    const rowHTML = (vi) => {
      const act = vi.action_required || "";
      const needs = /investigate/i.test(act) ? "warn"
                  : /confirm/i.test(act) ? "ok" : "mut";
      return `<tr class="vrow ${needs}">
        <td><span class="tag ${needs}">${esc(vi.group)}</span></td>
        <td>${esc(vi.description)}</td>
        <td class="amt">${naira(vi.amount)}</td>
        <td>${esc(vi.root_cause)}</td>
        <td><span class="act ${needs}">${esc(act)}</span></td>
        <td>${recTag(vi.recommendation)}</td>
      </tr>`;
    };
    const needsWork = viList.filter((vi) => /investigate|confirm/i.test(vi.action_required || ""));
    const settled = viList.filter((vi) => !/investigate|confirm/i.test(vi.action_required || ""));

    // Display-only grouping: repeated reversal/credit rows are one review class,
    // not twenty separate findings. Original rows remain inside the drill-down.
    const groupKey = (vi) => {
      const d = (vi.description || "").toUpperCase();
      const g = (vi.group || "").toLowerCase();
      // Only small, repeated reversals collapse — a material reversal stays an
      // individual row so a ₦6.7M LEO-IMPERIAL pair is never hidden in a sum.
      if ((g === "reversal" || g === "unrecorded_credit")
          && Math.abs(Number(vi.amount)) <= 500000
          && /REV|REVERSAL|FAILED|REFUND|RETURN/.test(d)) return "reversal";
      return "";
    };
    const groupedRows = (list, emptyClass = "mut") => {
      const groups = new Map(), singles = [];
      for (const vi of list) {
        const key = groupKey(vi);
        if (!key) { singles.push(vi); continue; }
        if (!groups.has(key)) groups.set(key, []);
        groups.get(key).push(vi);
      }
      const rows = singles.map((vi) => vi._feeDrill ? `
        <tr class="vrow mut">
          <td><span class="tag mut">fees</span></td>
          <td><details class="why-more"><summary>${esc(vi.description)}</summary>
            <div class="fee-drill">${vi._feeDrill.map((f) =>
              `<div>${esc(f.item_id || "")} · ${naira(f.amount)} · ${esc(f.description || "")}</div>`).join("")}
            </div></details></td>
          <td class="amt">${naira(vi.amount)}</td>
          <td>${esc(vi.root_cause)}</td>
          <td><span class="act mut">${esc(vi.action_required)}</span></td>
          <td>${recTag(vi.recommendation)}</td>
        </tr>` : rowHTML(vi));
      for (const [key, members] of groups) {
        const total = members.reduce((s, x) => s + Number(x.amount), 0);
        const first = members[0];
        rows.push(`<tr class="vrow ${emptyClass}">
          <td><span class="tag ${emptyClass}">${esc(key)}</span></td>
          <td colspan="2"><details class="why-more"><summary>${members.length} reversal/credit rows · ${naira(total)}</summary>
            <div class="fee-drill">${members.map((x) =>
              `<div>${esc(x.item_id || "")} · ${naira(x.amount)} · ${esc(x.description || "")}</div>`).join("")}</div>
          </details></td>
          <td>${esc(first.root_cause || "Repeated returned or reversal credits.")}</td>
          <td><span class="act ${emptyClass}">${esc(first.action_required || "Review as a group")}</span></td>
          <td>${recTag(first.recommendation)}</td>
        </tr>`);
      }
      return rows.join("");
    };
    const varianceRows = groupedRows(needsWork, "warn");

    // Roll the micro-fee dust in the settled pile into one summary row with a
    // drill-down — ₦50/₦3.75 commission/VAT rows are a rounding of the value.
    const FEE_CAP = 100;
    const bigSettled = [], feeSettled = [];
    for (const vi of settled) {
      if (Math.abs(Number(vi.amount)) <= FEE_CAP
          && /comm|vat|levy|charge|fee|nipfee|nipvat|stamp/i.test(vi.description || "")) {
        feeSettled.push(vi);
      } else bigSettled.push(vi);
    }
    const feeRows = feeSettled.length ? [{
      group: "fees", description: `${feeSettled.length} commission/VAT/levy rows (≤₦${FEE_CAP})`,
      amount: feeSettled.reduce((s, f) => s + Number(f.amount), 0).toFixed(2),
      root_cause: "Routine bank charges, commission, VAT and transfer levies.",
      action_required: "Settled — no action", _feeDrill: feeSettled,
    }] : [];
    const settledAll = [...bigSettled, ...feeRows];
    const settledRows = groupedRows(settledAll);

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
          <p class="hint">Items the books have but the bank has not cleared adjust
            the <b>bank</b>; items the bank has but the books never recorded
            adjust the <b>cashbook</b>. Applied, the two must meet.</p>
          <table class="ledger">
            <tr><td>To the bank — recorded in books, not yet cleared</td>
                <td class="amt">${naira(m.adjustment_to_bank)}</td></tr>
            <tr><td>To the cashbook — on the bank, not in the books</td>
                <td class="amt">${naira(m.adjustment_to_books)}</td></tr>
            <tr><td title="Pre-window activity is included in the opening balance, not treated as a January transaction">Opening balance difference at start of selected period</td>
                <td class="amt">${naira(m.opening_difference_brought_forward)}</td></tr>
          </table>
          <div class="adj-result">
            <div><b>Adjusted Bank Balance:</b> <span class="amt">${naira(m.adjusted_bank_balance)}</span></div>
            <div><b>Adjusted Cashbook Balance:</b> <span class="amt">${naira(m.adjusted_cashbook_balance)}</span></div>
            <div class="variance-line mut">
              <b>Both sides meet:</b> <span>${naira(m.adjusted_gap)}</span>
              <div class="hint">This equality is how the statement is
                constructed, not evidence the books are right — the items are
                built to sum to the difference, so it can never fail. The check
                that can fail is below.</div>
            </div>
            <div class="variance-line ${m.arithmetic_sound === false ? "bad" : "ok"}">
              <b>${m.arithmetic_sound === false
                    ? "ARITHMETIC FAULT — unaccounted plug of"
                    : "Nothing unaccounted for"}:</b>
              <span>${naira(m.unaccounted_plug || 0)}</span>
              ${m.arithmetic_sound === false ? `<div class="hint">The engine
                could not decompose the difference and inserted a balancing
                figure. This is a fault in this system, not a finding about the
                books — do not sign until it is fixed.</div>` : ""}
            </div>
          </div>
        </div>
        ${varianceRows ? `
        <div class="month-breakdown">
          <h4>Itemised Breakdown (Why)</h4>
          ${needsWork.length === 0 ? `<p class="hint">Nothing needs attention this month.</p>` : `
          <table class="grid">
            <tr><th>Grp</th><th>Description</th><th style="text-align:right">Amount</th><th>Root Cause</th><th>Action Required</th><th>Rec.</th></tr>
            ${varianceRows}
          </table>`}
          ${settledRows ? `
          <details class="settled-toggle">
            <summary>${settledAll.length} settled — no action needed${feeSettled.length ? ` (${feeSettled.length} fees rolled up)` : ""}</summary>
            <table class="grid">
              <tr><th>Grp</th><th>Description</th><th style="text-align:right">Amount</th><th>Root Cause</th><th>Action Required</th><th>Rec.</th></tr>
              ${settledRows}
            </table>
          </details>` : ""}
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

  // The run covers whatever months were chosen — saying "year end / 31
  // December" on a three-month run states a period the user did not pick and
  // the figures do not describe.
  const closeLabel = months.length
    ? monthName(months[months.length - 1].period)
    : "the period end";

  // ============= Year summary header =============
  const yearHeader = yearSummary.total_months ? `
    <div class="year-summary fade">
      <div class="ys-kpis">
        <div class="stat"><div class="stat-v">${yearSummary.months_that_tie} / ${yearSummary.total_months}</div>
          <div class="stat-l">months fully reconciled</div></div>
        <div class="stat"><div class="stat-v">${yearSummary.months_needing_review}</div>
          <div class="stat-l">months needing review</div></div>
        <div class="stat"><div class="stat-v">${naira(yearSummary.total_variance)}</div>
          <div class="stat-l">genuine gap to resolve · after offsetting${
            yearSummary.residual_overstates_gap ? ' <span class="warnmark">!</span>' : ""
          }</div></div>
        <div class="stat"><div class="stat-v">${naira(yearSummary.residual_gross
              ?? yearSummary.total_unreconciled_variance)}</div>
          <div class="stat-l">gross unexplained · real workload (${
            yearSummary.residual_items != null
              ? yearSummary.residual_items + " items" : "items"
          }) · ${yearSummary.residual_offsetting != null
            ? naira(yearSummary.residual_offsetting) + " offsets internally" : ""}</div></div>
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

  // The payroll tier's staff-level matches, shown per month: "510 of 534 staff
  // transfers matched to the schedule" — the difference is the not-paid list.
  const salDetail = (r.salary_months || []).filter((s) => s.staff_total)
    .map((s) => `<li><b>${esc(monthName(s.period))}</b> —
      ${esc(s.matched_staff)} of ${esc(s.staff_total)} staff transfers matched
      <span class="tag mut">${esc(s.verdict)}</span></li>`).join("");

  // If the chosen period left records out, say so up front — the calendar is
  // the user's intent, so anything outside it must be disclosed, never folded
  // in quietly.
  const wn = r.window_notice;
  const scopeText = yearSummary.period_from && yearSummary.period_to
    ? `Showing ${monthName(yearSummary.period_from)} to ${monthName(yearSummary.period_to)} only. Earlier activity is represented in the opening balance; later activity is excluded.`
    : "Showing the selected reconciliation period only.";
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
    <details class="notice warn fade">
      <summary>The unreconciled figure needs reading with care — ${naira(yearSummary.residual_offsetting)} of the unexplained items cancel against each other</summary>
      <div class="n-body"><ul><li>${esc(rc)}</li>
      <li>${esc(naira(yearSummary.residual_offsetting))} of the unexplained
      items cancel against each other — pair those first.</li></ul></div>
    </details>` : "";

  // Collapsed by default: the HEADLINE is the disclosure; the detail and the
  // rulings are one click away instead of a permanent wall above the report.
  const windowNotice = wn ? `
    <details class="notice warn fade">
      <summary>${esc(wn.headline)}</summary>
      <div class="n-body">
        <ul>${(wn.details || []).map((d) => `<li>${esc(d)}</li>`).join("")}</ul>
        ${wnChoices}
      </div>
    </details>` : "";

  $("#dash").innerHTML = `
  <div class="fade">
    ${tabsHTML(r)}

    <div class="tabpane" data-pane="dashboard">
    <div id="dash-status"></div>
    ${problemNotice}
    <p class="scope-summary">${esc(scopeText)}</p>
    ${windowNotice}
    ${residualCaveat}
    <div class="hero">
      <div class="label">Closing difference at ${esc(closeLabel)} · bank − cashbook</div>
      <div class="hero-num" id="heroGap">₦0.00</div>
      <div class="proof">${proof}<span class="sep">·</span>
        ${nTie} of ${months.length} months fully reconciled<span class="sep">·</span>
        run #${r.run_id}</div>
      <p class="hero-note">The gap at <b>one moment</b> — the end of
        ${esc(closeLabel)}. The &ldquo;still unexplained&rdquo; figures below are
        summed across every month in the run, so they run larger.${offsetNote}</p>
    </div>

    ${yearHeader}

    ${coverageHTML(monthly)}

    ${investigationHTML(r.investigation)}

    ${actionPlanHTML(monthly, r.review)}

    ${monthly.length ? `
    <div class="tcard">
      <h3>Month-by-Month Reconciliation</h3>
      <p class="hint">Click any month to expand the full standard accounting breakdown
        with balances, adjustments, variance, and corrective action items.</p>
      ${monthCards}
    </div>` : ""}

    </div><!-- /dashboard -->

    <div class="tabpane" data-pane="analytics" hidden>
    <div class="charts">
      <div class="chartcard span2">
        <h3>Monthly movement — books vs bank</h3>
        <div class="sub">Blue: the cashbook. Green: the bank statement.
          Red line: the gap between them.</div>
        ${chartControls("cMonths")}
        <canvas id="cMonths" height="100"></canvas></div>
      <div class="chartcard">
        <h3>The gap through the year</h3>
        <div class="sub">Running difference, books minus bank.</div>
        ${chartControls("cGap")}
        <canvas id="cGap" height="185"></canvas></div>
      <div class="chartcard">
        <h3>Flagged items by type</h3>
        <div class="sub">${r.exceptions ?? 0} items, risk-ranked.</div>
        ${chartControls("cKinds")}
        <canvas id="cKinds" height="185"></canvas></div>
      ${hasFlow ? `<div class="chartcard span2">
        <h3>Bank cash flow</h3>
        <div class="sub">Money in vs money out, per month.</div>
        ${chartControls("cFlow")}
        <canvas id="cFlow" height="100"></canvas></div>` : ""}
      ${sal.length ? `<div class="chartcard span2">
        <h3>Payroll vs bank</h3>
        <div class="sub">Green: found exactly in the bank. Amber: close, needs
          a human eye. Red: not paid from this account.</div>
        ${chartControls("cSalary")}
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

    </div><!-- /analytics -->

    <div class="tabpane" data-pane="payroll" hidden>
    <div class="tcard">
      <h3>Salary check</h3>
      <p class="hint">Did each month's payroll match the bank? "Not found"
         months were not paid from this account — ask where they were paid from.</p>
      <ul class="plain">${salList}</ul>
      ${salDetail ? `<h4 style="margin-top:12px">Staff transfers matched</h4>
        <ul class="plain">${salDetail}</ul>` : ""}
    </div>

    </div><!-- /payroll -->

    <div class="tabpane" data-pane="forensics" hidden>
    ${forensicsHTML(r)}
    <div class="tcard">
      <h3>For a human to review</h3>
      <p class="hint">The system flags these — it never fixes them. A person
         checks each one.</p>
      <table class="grid">
        <tr><th style="text-align:right">Risk</th><th>Type</th><th>Detail</th></tr>
        ${topRows}</table>
    </div>
    </div><!-- /forensics -->
  </div>`;

  reconcileStatusBanner();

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

/* The tenant's name for headers and the conversation banner. Comes from the
   server (ORG_NAME in the environment) via STATE.client_name — never hardcoded,
   so the same build serves any client. */
function orgName() {
  const cn = (STATE && STATE.client_name) || "";
  return cn || "Bank Reconciliation";
}

/* ---------- workflow rail ---------- */
function renderRail() {
  // The four-step panel it used to paint is gone — the conversation drives the
  // workflow now. What survives is the run headline and the download link,
  // which are statements about the run rather than controls over it.
  const s = STATE;
  const inp = s.inputs;
  const haveFiles = !!(inp && inp.statement_present && inp.cashbook_present);
  const plan = s.plan || {};
  const rec = s.reconcile;
  if (haveFiles) ensurePeriods();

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
  const sub = $("#brandSub");
  if (sub) sub.textContent = (STATE.client_name || "Bank Reconciliation");
  const who = $("#signedInAs");
  if (who) who.textContent = STATE.signed_in_as ? `Signed in as ${STATE.signed_in_as}` : "";
  const logout = $("#btnLogout");
  if (logout) logout.hidden = !STATE.signed_in_as;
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
  const logoutBtn = $("#btnLogout");
  if (logoutBtn) logoutBtn.addEventListener("click", async () => {
    await fetch("/logout", { method: "POST" });
    location.href = "/login";
  });
  const doUpload = async (files) => {
    if (!files || !files.length) return;
    const fd = new FormData();
    for (const f of files) fd.append("files", f);
    try {
      const out = await (await fetch("/api/upload", { method: "POST", body: fd })).json();
      toast(`Uploaded ${out.saved} file(s).`);
    } catch { toast("Upload failed.", "bad"); }
    refresh();
  };
  // The sidebar dropzone is gone; the composer owns attach and drag-drop. This
  // still listens because the composer clicks this same hidden input.
  $("#fileInput").onchange = (e) => doUpload(e.target.files);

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
  $("#planClose").onclick = () => { $("#planModal").hidden = true; };
  $("#planModal").onclick = (e) => { if (e.target.id === "planModal") $("#planModal").hidden = true; };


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

  // File removal and the per-file role picker moved to the conversation: it
  // asks which document is which, and the composer chips carry the ✕. The
  // sidebar list they were attached to is gone.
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
function gotoSettings() { history.pushState({}, "", "/settings"); renderRoute(); }
function gotoItem(period, amount) {
  history.pushState({}, "", `/item/${period}/${encodeURIComponent(amount)}`);
  renderRoute();
}
window.addEventListener("popstate", renderRoute);

/* Sidebar nav drives the same router. Report/Conversation/Settings map to the
   three standing views; the run list and statement links push their own URLs. */
document.addEventListener("click", (e) => {
  const b = e.target.closest(".navitem[data-view]");
  if (!b) return;
  const v = b.dataset.view;
  if (v === "convo") gotoConvo();
  else if (v === "settings") gotoSettings();
  else gotoReport();
});

/* One place decides what the URL means. Called on boot and on every nav.
   Surfaces: conversation (/), dashboard (/report), month statement
   (/month/YYYY-MM), settings (/settings), and one item's investigation
   (/item/YYYY-MM/<amount>). `data-route` on <body> drives the chrome. */
function renderRoute() {
  const path = location.pathname;
  const mMonth = path.match(/^\/month\/(\d{4}-\d{2})$/);
  const mItem = path.match(/^\/item\/(\d{4}-\d{2})\/(.+)$/);
  const route = mMonth ? "month" : mItem ? "item"
    : path === "/settings" ? "settings"
    : path === "/report" ? "report" : "convo";
  document.body.dataset.route = route;

  const el = (id) => $("#" + id);
  el("convo").hidden = route !== "convo";
  el("dash").hidden = route !== "report";
  el("statement").hidden = route !== "month";
  el("settings").hidden = route !== "settings";
  el("itemView").hidden = route !== "item";
  const nav = $("#reportNav");
  if (nav) nav.hidden = route !== "report";

  if (route === "month") renderStatement(mMonth[1]);
  else if (route === "item") renderItemView(mItem[1], decodeURIComponent(mItem[2]));
  else if (route === "settings") renderSettings();
  else el("statement").innerHTML = "";

  // reflect the active view in the sidebar nav
  document.querySelectorAll(".navitem[data-view]").forEach((b) => {
    const on = (b.dataset.view === "settings" && route === "settings")
      || (b.dataset.view === "convo" && route === "convo")
      || (b.dataset.view === "report" && (route === "report" || route === "month" || route === "item"));
    b.classList.toggle("on", on);
  });

  /* Chart.js freezes a canvas's pixel size at draw time; re-measure on entry
     so a chart drawn against the wrong container can't spill the page. */
  if (route === "report") CHARTS.forEach((c) => c.resize());
}

/* ===========================================================================
   SETTINGS — the effective configuration, read from /api/config. Values set by
   the environment (.env) are shown but marked read-only, because this is a
   commercial product where a client's identity and cost knobs live in config,
   not in a form a browser can quietly change. Theme is the one thing a person
   genuinely owns here, so it is the one control that writes.
   ======================================================================== */
async function renderSettings() {
  const el = $("#settings");
  el.innerHTML = `<div class="settings"><p class="hint">Loading\u2026</p></div>`;
  let cfg = {};
  try { cfg = await (await fetch("/api/config")).json(); } catch (e) { /* offline */ }
  const stored = (() => { try { return localStorage.getItem("luxeron_theme"); } catch (e) { return null; } })();
  const row = (k, v, env) => `<div class="set-row"><span class="set-k">${esc(k)}</span>
    <span class="set-v ${env ? "env" : ""}">${esc(v == null ? "\u2014" : v)}</span></div>`;

  /* The model pickers load the provider catalogue asynchronously; while it
     loads (or if it fails) they fall back to the current effective model so
     the screen is never blank or stuck. */
  let models = null, modelsErr = "";
  try {
    const m = await (await fetch("/api/models")).json();
    if (m && m.models && m.models.length) models = m.models;
    if (m && m.error) modelsErr = m.error;
  } catch (e) { modelsErr = "Could not reach the model list."; }

  /* Live AI readiness — a 1-token probe, so a dead key shows as dead
     instead of the healthy-looking catalogue above. */
  let aiStatus = null;
  try { aiStatus = await (await fetch("/api/ai-status")).json(); }
  catch (e) { aiStatus = { available: false, reason: "could not reach the server" }; }

  const modelRow = (label, role, current) => {
    const opts = models && models.length
      ? `<option value="">\u2014 keep \u00b7 ${esc(current)}</option>`
        + models.map((x) => `<option value="${esc(x.id)}">${esc(x.name)}</option>`).join("")
      : `<option value="">\u2014 ${esc(current)}</option>`;
    return `<div class="set-row" data-role="${esc(role)}"><span class="set-k">${esc(label)}</span>
      <span class="set-v"><select class="modelpick">${opts}</select></span></div>`;
  };

  el.innerHTML = `
  <div class="settings">
    <h1 style="margin-bottom:18px">Settings</h1>

    <div class="set-sec">
      <h3>Appearance</h3>
      <p class="hint">Follows your operating system until you choose here.</p>
      <div class="set-row"><span class="set-k">Theme</span>
        <span class="themeseg" id="themeSeg">
          <button data-theme-set="light" class="${stored === "light" ? "on" : ""}">Light</button>
          <button data-theme-set="dark" class="${stored === "dark" ? "on" : ""}">Dark</button>
          <button data-theme-set="system" class="${!stored ? "on" : ""}">System</button>
        </span></div>
    </div>

    <div class="set-sec">
      <h3>Organisation</h3>
      <p class="hint">Who this deployment serves. Set in the server environment.</p>
      ${row("Client name", cfg.client_name || "(not set)", true)}
      ${row("Context", cfg.client_context || "(not set)", true)}
      ${row("Country", cfg.client_country || "(not set)", true)}
      ${row("Currency", (cfg.currency_symbol || "") + " " + (cfg.currency_code || ""), true)}
      <div class="set-env-note">Change with ORG_NAME / ORG_CONTEXT / ORG_COUNTRY / ORG_CURRENCY_* in the server .env.</div>
    </div>

    <div class="set-sec">
      <h3>Reconciliation engine</h3>
      <p class="hint">The AI models that do the work. Choices are saved server-side
        and used by the next run; they override the OPENAI_* variables in the server .env.</p>
      ${modelRow("Investigator model", "accountant", cfg.accountant_model)}
      ${modelRow("Fast model (narration, parsing)", "fast", cfg.fast_model)}
      ${modelRow("Plan model", "plan", cfg.fast_model)}
      ${row("Provider", cfg.provider || "\u2014", true)}
      ${row("Reasoning effort", cfg.reasoning_effort, true)}
      <div class="set-row"><span class="set-k">AI status</span>
        <span class="set-v ${aiStatus && aiStatus.available ? "" : "env"}">
          ${aiStatus && aiStatus.available
            ? "working (" + esc((aiStatus.reason || "").slice(0, 60)) + ")"
            : "UNAVAILABLE \u2014 " + esc((aiStatus && (aiStatus.reason || "no key set")) || "unknown")}</span></div>
      <div class="set-env-note">${modelsErr ? esc(modelsErr) : "Model list from " + esc(cfg.provider || "the provider") + "."}</div>
      <div class="set-actions">
        <span class="set-saved" id="modelSaved" hidden>\u2713 Saved</span>
        <button class="btn" id="modelSave" type="button">Save models</button>
      </div>
    </div>

    <div class="set-sec">
      <h3>Security</h3>
      ${row("Password gate", cfg.password_set ? "enabled" : "OPEN \u2014 no password set", true)}
      ${row("Session length", (cfg.session_hours == null ? "\u2014" : cfg.session_hours) + " hours", true)}
      ${!cfg.password_set ? `<div class="set-env-note" style="color:var(--red)">
        Set OYORECON_PASSWORD before exposing this beyond localhost.</div>` : ""}
    </div>
  </div>`;

  const saveBtn = el.querySelector("#modelSave");
  if (saveBtn) saveBtn.addEventListener("click", async () => {
    const picks = [...el.querySelectorAll("select.modelpick")].map((s) => ({
      role: s.closest("[data-role]").dataset.role, model: s.value,
    }));
    const saved = el.querySelector("#modelSaved");
    try {
      for (const p of picks) await fetch("/api/models", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(p),
      });
      if (saved) { saved.hidden = false; setTimeout(() => { saved.hidden = true; }, 2500); }
    } catch (err) { /* the inline note already shows the failure */ }
  });

  const seg = el.querySelector("#themeSeg");
  if (seg) seg.addEventListener("click", (e) => {
    const b = e.target.closest("[data-theme-set]");
    if (!b || typeof LUXTHEME === "undefined") return;
    const choice = b.dataset.themeSet;
    try {
      if (choice === "system") localStorage.removeItem("luxeron_theme");
      else localStorage.setItem("luxeron_theme", choice);
    } catch (err) { /* private mode */ }
    LUXTHEME.init();
    renderSettings();
  });
}

/* ===========================================================================
   ITEM INVESTIGATION \u2014 the "explain this" dive. One line, its context, and a
   focused AI call that may reach into the records to explain just this item.
   A whole engagement is 80 turns; a single item is a question, and the
   accountant already answers questions (/api/ask) with the same grounded
   tools. Here we point that machinery at ONE line.
   ======================================================================== */
function findItem(period, amount) {
  const m = findMonth(period);
  if (!m) return null;
  const key = String(amount).replace(/,/g, "");
  return (m.reconciling_items || []).find(
    (i) => String(i.amount).replace(/,/g, "") === key) || null;
}

function renderItemView(period, amount) {
  const el = $("#itemView");
  const it = findItem(period, amount);
  if (!it) {
    el.innerHTML = `<div class="itemview"><button class="btn ghost sm" onclick="gotoReport()">\u2190 Back</button>
      <p class="verdict" data-status="NONE">That item isn't in the current run.</p></div>`;
    return;
  }
  const ruled = it.status === "EXPLAINED";
  el.innerHTML = `
  <div class="itemview">
    <button class="btn ghost sm no-print" onclick="history.back()">\u2190 Back</button>
    <div class="iv-head">
      <div class="iv-eyebrow">${esc(monthName(period))} \u00b7 investigating one line</div>
      <div class="iv-amt amt ${Number(it.amount) < 0 ? "neg" : "pos"}">${naira(it.amount)}</div>
      <div class="iv-desc">${esc(it.description || "(no narration)")}</div>
      <span class="tag ${ruled ? "ok" : "warn"}">${ruled ? "explained" : "unexplained"}</span>
    </div>

    <div class="iv-grid">
      <div class="iv-card">
        <h3>What the system already knows</h3>
        <div class="set-row"><span class="set-k">Root cause</span>
          <span class="set-v" style="font-family:inherit;text-align:right;max-width:60%">${esc(it.root_cause || "\u2014")}</span></div>
        <div class="set-row"><span class="set-k">Evidence</span>
          <span class="set-v" style="font-family:inherit;text-align:right;max-width:60%">${esc(it.evidence || "\u2014")}</span></div>
        <div class="set-row"><span class="set-k">Suggested action</span>
          <span class="set-v" style="font-family:inherit;text-align:right;max-width:60%">${esc(it.action || "\u2014")}</span></div>
        ${it.review ? `<div class="set-row"><span class="set-k">Reviewer</span>
          <span class="set-v" style="font-family:inherit">${esc(it.review.decision)} \u00b7 ${esc(it.review.by)}</span></div>` : ""}
      </div>

      <div class="iv-card">
        <h3>Explain this line</h3>
        <p class="hint">Ask the accountant to investigate just this item \u2014 it can
          read the narrations, search the other side and research the
          counterparty, then explain in plain words. It cannot invent a figure.</p>
        <button class="btn" id="ivExplain" type="button">Explain this line</button>
        <div id="ivAnswer" class="iv-answer" hidden></div>
      </div>
    </div>
  </div>`;

  const btn = el.querySelector("#ivExplain");
  if (btn) btn.addEventListener("click", async (e) => {
    const b = e.currentTarget;
    const ans = el.querySelector("#ivAnswer");
    busy(b, true, "Investigating\u2026");
    ans.hidden = false;
    ans.innerHTML = `<p class="hint">The accountant is working the tools \u2014 this can take up to a minute.</p>`;
    const question = `Explain this single reconciling item from ${monthName(period)}: `
      + `amount ${it.amount}, narration "${it.description || ""}". `
      + `What is it, is it a problem, and what should a person do about it? `
      + `Investigate with your tools; if you cannot establish it, say so plainly.`;
    try {
      const out = await (await fetch("/api/ask", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question }),
      })).json();
      busy(b, false);
      if (!out.ok) { ans.innerHTML = `<p class="verdict" data-status="BROKEN">${esc(out.error || "No answer.")}</p>`; return; }
      ans.innerHTML = `<div class="iv-summary">${esc(out.summary || out.answer || "(no answer)")}</div>`
        + ((out.unverified && out.unverified.length)
          ? `<p class="notice bad" style="margin-top:12px"><b>Contains figures no tool produced \u2014 unverified:</b> ${esc(out.unverified.join(", "))}</p>` : "");
    } catch (err) {
      busy(b, false);
      ans.innerHTML = `<p class="verdict" data-status="BROKEN">Could not reach the server.</p>`;
    }
  });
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
      <p class="org">${esc(orgName())}</p>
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

/* Section H, split into the tiers a reader actually needs. The findings and
   pending-confirmation tiers stay open — they are the work. The routine tier
   (bank charges, timing, reversals, direct credits, pass-throughs, opening
   differences) is settled accounting: it collapses behind a <details> header
   by default so the worklist persists on the page, with the count and total
   kept in the header so nothing is hidden from the summary. */
function tiersHTML(items, gap) {
  const routine = items.filter(isRoutine);
  const pending = items.filter(isPending);
  const findings = items.filter(isFinding);

  const tier = (cls, heading, sub, list, collapsible = false) => {
    if (!list.length) return "";
    const groups = {};
    for (const it of list) (groups[it.category] ||= []).push(it);
    const order = Object.keys(groups).sort(
      (a, b) => Math.abs(sumOf(groups[b])) - Math.abs(sumOf(groups[a])));
    const head = `
      <div class="tier-head">
        <h2>${esc(heading)}</h2>
        <span class="tier-count">${list.length} item${list.length === 1 ? "" : "s"}</span>
        <span class="tier-total amt">${naira(sumOf(list))}</span>
      </div>
      <p class="tier-sub">${esc(sub)}</p>`;
    // Collapsed by default, but the beforeprint hook opens every <details> so a
    // signed sheet still carries every line of evidence.
    return collapsible
      ? `<section class="stmt-sec tier ${cls}">
          <details class="tier-collapse">
            <summary>${head}</summary>
            ${order.map((c) => groupHTML(c, groups[c])).join("")}
          </details>
        </section>`
      : `<section class="stmt-sec tier ${cls}">
          ${head}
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
           routine, true)}
  </div>`;
}

/* ===========================================================================
   Tabs. The dashboard was one long scroll holding four unrelated jobs; these
   split it without inventing anything — every pane is fed by a field the run
   already produces, and a pane with no data says so rather than showing an
   empty frame that reads as "nothing wrong here".
   ======================================================================== */
const TABS = [
  { id: "dashboard", label: "Dashboard" },
  { id: "analytics", label: "Analytics" },
  { id: "forensics", label: "Forensics" },
  { id: "payroll",   label: "Payroll" },
];
let ACTIVE_TAB = "dashboard";

function tabsHTML(r) {
  const counts = {
    forensics: r.exceptions || 0,
    payroll: (r.salary_months || []).length,
  };
  return `<nav class="tabs no-print" role="tablist">${TABS.map((t) => `
    <button class="tab${t.id === ACTIVE_TAB ? " on" : ""}" data-tab="${t.id}"
            role="tab" aria-selected="${t.id === ACTIVE_TAB}">
      ${esc(t.label)}${counts[t.id] ? `<span class="tcount">${counts[t.id]}</span>` : ""}
    </button>`).join("")}</nav>`;
}

function showTab(id) {
  ACTIVE_TAB = id;
  document.querySelectorAll("[data-pane]").forEach(
    (p) => { p.hidden = p.dataset.pane !== id; });
  document.querySelectorAll("[data-tab]").forEach((b) => {
    const on = b.dataset.tab === id;
    b.classList.toggle("on", on);
    b.setAttribute("aria-selected", on ? "true" : "false");
  });
  // A chart built inside a hidden pane measures its canvas as zero and draws
  // nothing. Resizing on reveal is what makes tabbed charts work at all.
  CHARTS.forEach((c) => { try { c.resize(); } catch { /* chart already gone */ } });
}

document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-tab]");
  if (b) showTab(b.dataset.tab);
});

/* Forensic detectors, grouped by what they found. Counts are real: the run
   emits exceptions_by_kind. The wording avoids calling any of it fraud —
   a stale item is usually an ageing timing difference, and the detector cannot
   tell the difference. That judgement belongs to a person. */
function forensicsHTML(r) {
  const kinds = r.exceptions_by_kind || {};
  const entries = Object.entries(kinds).sort((a, b) => b[1] - a[1]);
  if (!entries.length)
    return `<div class="tcard"><h3>Detectors</h3>
      <p class="hint">No detector flagged anything on this run.</p></div>`;
  const MEANING = {
    STALE_OUTSTANDING: ["Outstanding too long",
      "Recorded on one side and never cleared on the other. Past a certain age this stops being timing and becomes a question."],
    ANOMALY: ["Unusual for its peers",
      "Far outside the normal size or pattern for its category. Unusual is not wrong — it is worth a look."],
    DUPLICATE: ["Possible duplicate posting",
      "The same amount, date and counterparty more than once. Often a genuine repeat payment; sometimes a double entry."],
    BENFORD: ["Digit distribution deviates",
      "The leading digits depart from what a natural ledger looks like."],
    MISSING: ["Expected but absent",
      "A recurring item that stopped appearing."],
    VELOCITY: ["Pattern break", "Volume or frequency shifted against its own baseline."],
    UNMATCHED: ["No counterpart found", "Often correct — a bank charge has no cashbook twin."],
    UNSUPPORTED: ["No supporting document", "A bulk figure with no schedule behind it."],
  };
  return `
  <div class="tcard">
    <h3>Detectors</h3>
    <p class="hint">What the deterministic checks flagged. None of this is a
      finding on its own — it is where to look.</p>
    <div class="fgrid">${entries.map(([k, n]) => {
      const [title, why] = MEANING[k] || [k, ""];
      return `<div class="fcell">
        <div class="fc-n">${n}</div>
        <div class="fc-t">${esc(title)}</div>
        <div class="fc-w">${esc(why)}</div>
      </div>`;
    }).join("")}</div>
  </div>`;
}

/* ===========================================================================
   THE INVESTIGATION — what the AI concluded, and how far to trust it.

   Everything the reconciliation now produces about MEANING comes from here:
   the engine computes the gap, the investigator says what it is and what to do.
   Until this existed the run emitted a verdict, a summary, findings and a
   per-item action plan, and the screen showed none of it.

   The load-bearing detail is `grounded`. A finding whose figures were NOT
   produced by any tool is stamped UNVERIFIED by record_finding, and that stamp
   must survive to the screen — an ungrounded finding that looks identical to a
   proven one is worse than no finding at all, because someone signs this.
   ======================================================================== */
function reconcileStatusBanner() {
  // The run's outcome ticket: a refused/failed reconcile is NOT cached (only
  // good runs are), so without this the dashboard silently keeps showing the
  // last good run and nobody knows a timeout killed the new one. Poll the
  // in-memory ticket once per render and surface it.
  fetch("/api/reconcile/status").then((r) => r.json()).then((st) => {
    const el = $("#dash-status");
    if (!el || !st || !st.state) return;
    if (st.state === "running") {
      const mins = st.elapsed_seconds ? Math.round(st.elapsed_seconds / 60) : 0;
      el.innerHTML = `<div class="notice fade"><b>Reconciliation running…</b>
        ${mins ? mins + " min elapsed" : ""} — the AI investigation can take
        20–40 min. This tab can close; the run continues on the server.</div>`;
    } else if (st.state === "refused" || st.state === "failed") {
      el.innerHTML = `<div class="notice bad fade"><b>Last reconciliation ${
        st.state === "refused" ? "was refused" : "failed"}.</b>
        ${esc(st.error || "")} — re-run it.</div>`;
    }
  }).catch(() => { /* the ticket is optional UI; never break the dashboard */ });
}

function investigationHTML(inv) {
  if (!inv) return "";
  const findings = inv.findings || [];

  const sevRank = { high: 0, critical: 0, medium: 1, low: 2 };

  // Dedupe by normalized title — the same claim investigated twice with
  // disagreeing grounded status is ONE finding. Keep the grounded copy; fold
  // any unverified duplicates' figures into it as a caution note.
  const norm = (s) => (s || "").toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
  const byTitle = new Map();
  for (const f of findings) {
    const k = norm(f.title);
    const prev = byTitle.get(k);
    if (!prev) { byTitle.set(k, { ...f }); continue; }
    if (f.grounded === false && prev.grounded !== false) {
      // keep the grounded one, note the unverified variant existed
      prev._hadUnverified = true;
    } else if (prev.grounded === false && f.grounded !== false) {
      // this copy is grounded — it replaces the unverified one
      f._hadUnverified = true;
      byTitle.set(k, { ...f });
    } else if (prev.grounded === false && f.grounded === false) {
      prev.ungrounded_figures = [...new Set([
        ...(prev.ungrounded_figures || []), ...(f.ungrounded_figures || [])])];
    }
  }
  const deduped = [...byTitle.values()];
  const shaky = deduped.filter((f) => f.grounded === false);

  const sorted = deduped.slice().sort(
    (a, b) => (sevRank[(a.severity || "").toLowerCase()] ?? 3)
            - (sevRank[(b.severity || "").toLowerCase()] ?? 3));

  const findingRows = sorted.map((f) => {
    const sev = (f.severity || "").toLowerCase();
    const cls = sev === "high" || sev === "critical" ? "bad"
              : sev === "medium" ? "warn" : "mut";
    const ungrounded = (f.ungrounded_figures || []).join(", ");
    return `<tr class="${cls}">
      <td><span class="tag ${cls}">${esc(f.severity || "—")}</span></td>
      <td class="desc"><b>${esc(f.title || "")}</b>${f._hadUnverified ? ` <span class="tag mut">duplicate removed</span>` : ""}
        <div class="f-detail">${esc(f.detail || "")}</div>
        ${f.grounded === false ? `
        <div class="f-ungrounded">UNVERIFIED figures: <b>${esc(ungrounded || "see detail")}</b>
          — not produced by any tool this run; re-check before relying.</div>` : ""}</td>
      <td>${f.grounded === false
            ? `<span class="tag bad" title="Figures in this finding were not produced by any tool this run">UNVERIFIED</span>`
            : `<span class="tag ok">${CHECK} proven</span>`}</td>
    </tr>`;
  }).join("");

  const u = inv.usage || {};
  // The cache-hit rate is a COST dial, shown so a broken prompt prefix is
  // noticed as a number, not discovered on an invoice. Near-zero on a long
  // run means every turn re-paid for the same history.
  const cachePct = u.prompt ? Math.round(100 * (u.cached || 0) / u.prompt) : null;
  const cost = (u.prompt || u.completion)
    ? `${(u.prompt || 0).toLocaleString()} in / ${(u.completion || 0).toLocaleString()} out tokens`
      + (cachePct !== null ? ` · ${cachePct}% of input served from cache` : "")
    : "";

  return `
  <div class="tcard invcard">
    <h3>The investigation</h3>
    <p class="hint">The engine computed the difference; this is what the
      investigator established it <b>means</b>, and what it could not.
      ${inv.attached != null
        ? `<b>${inv.attached}</b> item${inv.attached === 1 ? "" : "s"} received an explanation.`
        : ""}</p>

    ${inv.unavailable ? `
      <div class="notice bad fade"><b>No investigation.</b>
      ${esc(inv.incomplete_reason || "The AI investigator could not run.")}
      The statement below is the deterministic engine's result — items carry
      shape-based causes only and remain UNEXPLAINED. Re-run once an AI key
      is configured.</div>` : inv.complete === false ? `
      <div class="notice bad fade"><b>Investigation stopped early.</b>
      ${esc(inv.incomplete_reason || "It ended before every item was ruled.")}
      The statement below is <b>partial</b> — re-run the reconciliation to
      continue.</div>` : ""}
    ${inv.coverage && inv.coverage.residual_items != null ? `
      <p class="hint"><b>Coverage:</b> ${inv.coverage.ruled_items} of
        ${inv.coverage.residual_items} residual items ruled
        (${inv.coverage.pct_of_gross_ruled}% of gross)
        ${inv.coverage.open_items ? `· ${inv.coverage.open_items} still open` : ""}.</p>` : ""}

    ${shaky.length ? `<p class="notice bad"><b>${shaky.length} finding${
      shaky.length === 1 ? " quotes a figure" : "s quote figures"} no tool
      produced.</b> Treat as unverified — re-check before relying on
      ${shaky.length === 1 ? "it" : "them"}.${(() => {
        const nums = shaky.flatMap((f) => f.ungrounded_figures || []);
        return nums.length ? ` Figures: <b>${esc(nums.join(", "))}</b>` : "";
      })()}</p>` : ""}

    ${inv.summary ? `
      <details class="inv-summary">
        <summary>Investigation summary — expand to read</summary>
        <div class="inv-summary-full">${esc(inv.summary)}</div>
      </details>` : ""}

    ${findings.length ? `
      <table class="items findings">
        <thead><tr><th>Severity</th><th>Finding</th><th>Evidence</th></tr></thead>
        <tbody>${findingRows}</tbody>
      </table>` : `<p class="hint">No findings were recorded.</p>`}

    <p class="inv-meta">${inv.verdict ? `Verdict: <b>${esc(inv.verdict)}</b>` : ""}
      ${inv.turns ? ` · ${inv.turns} turns` : ""}${cost ? ` · ${esc(cost)}` : ""}</p>
  </div>`;
}

/* The worklist: what a person actually has to DO, straight from the
   investigation. Ordered by amount, because that is the order the work is worth
   doing in. An item the investigator could not settle stays on the list saying
   so, rather than dropping off and looking finished. */
function actionPlanHTML(monthly, review) {
  // Derived from reconciling_items — the list the server arbitrates — NOT from
  // the stored action_plan copy, which a reviewer's rejection would not touch.
  // Every status-bearing item is a ruling awaiting or carrying a verdict.
  const all = [];
  for (const m of monthly)
    for (const it of (m.reconciling_items || []))
      if (it.status) all.push({ ...it, period: m.period });
  if (!all.length) return "";

  // Roll up the micro-fee dust: commission/VAT/levy rows of ₦100 or less are
  // the bulk of the row count but a rounding of the value. Collapse them into
  // one summary line with a drill-down, so the review queue reads as items,
  // not as a thousand ₦50 rows.
  const FEE_CAP = 100;
  const big = [], fees = [];
  for (const it of all) {
    if (Math.abs(Number(it.amount)) <= FEE_CAP
        && /comm|vat|levy|charge|fee|nipfee|nipvat|stamp/i.test(it.description || "")) {
      fees.push(it);
    } else big.push(it);
  }
  const feeTotal = fees.reduce((s, f) => s + Number(f.amount), 0);
  const feeRow = fees.length ? [{
    period: fees[0].period, amount: String(feeTotal),
    description: `${fees.length} commission/VAT/levy rows (≤₦${FEE_CAP})`,
    root_cause: "Bank charges, commission, VAT and transfer levies — routine fees.",
    action: "Settled — no action", status: "EXPLAINED", _feeDrill: fees,
  }] : [];
  const all2 = [...big, ...feeRow];
  const reversalRows = [], reversalGroups = new Map();
  for (const it of all2) {
    const d = (it.description || "").toUpperCase();
    const g = (it.group || "").toLowerCase();
    // Only small repeated reversals collapse; material ones stay individual.
    if (!it._feeDrill && (g === "reversal" || g === "unrecorded_credit")
        && Math.abs(Number(it.amount)) <= 500000
        && /REV|REVERSAL|FAILED|REFUND|RETURN/.test(d)) {
      const key = `${it.period}|reversal`;
      if (!reversalGroups.has(key)) reversalGroups.set(key, []);
      reversalGroups.get(key).push(it);
    } else reversalRows.push(it);
  }
  for (const [key, members] of reversalGroups) {
    reversalRows.push({
      period: members[0].period,
      amount: String(members.reduce((s, x) => s + Number(x.amount), 0)),
      description: `${members.length} reversal/credit items`,
      root_cause: "Repeated returned or reversal credits.",
      action: "Review details",
      status: "EXPLAINED",
      _groupDrill: members,
    });
  }
  const all3 = reversalRows;
  all3.sort((x, y) => Math.abs(Number(y.amount)) - Math.abs(Number(x.amount)));
  const open = all3.filter((a2) => !a2._feeDrill && !a2._groupDrill && a2.status === "UNEXPLAINED").length;
  const undecided = all3.filter((a2) => !a2._feeDrill && !a2._groupDrill && !a2.review).length;
  const rv = review || {};

  const decideCell = (it) => {
    if (it.review) {
      const rej = it.review.decision === "reject";
      return `<span class="tag ${rej ? "bad" : "ok"}"
        title="${esc(it.review.by)} · ${esc(it.review.at || "")}${
          it.review.note ? " — " + esc(it.review.note) : ""}">
        ${rej ? "rejected" : "accepted"}</span>`;
    }
    // item_id names exactly one item; the amount is carried too only as a
    // fallback for a run produced before item ids existed.
    return `<span class="decide">
      <button class="btn sm ok-btn" data-rule="accept"
        data-item-id="${esc(it.item_id || "")}" data-amount="${esc(it.amount)}"
        data-period="${esc(it.period)}"
        title="The explanation stands — put your name on it">Accept</button>
      <button class="btn ghost sm" data-rule="reject"
        data-item-id="${esc(it.item_id || "")}" data-amount="${esc(it.amount)}"
        data-period="${esc(it.period)}"
        title="Wrong or not established — back to the worklist, with your reason">Reject</button>
    </span>`;
  };

  return `
  <details class="tcard rulings-card" id="reviewCard">
    <summary>
      <h3>Review the rulings — ${undecided} awaiting your verdict</h3>
      <p class="hint">The investigator proposes; <b>you</b> dispose — nothing is
        settled until a person rules on it.${rv.decided ? ` · ${rv.accepted} accepted · ${rv.rejected} rejected` : ""}${
        open ? ` · ${open} the investigator itself could not settle` : ""}</p>
    </summary>
    <table class="items plan">
      <thead><tr><th>Month</th><th class="amt">Amount</th><th>Item</th>
        <th>What it is</th><th>Action</th><th>State</th><th>Your verdict</th></tr></thead>
      <tbody>${all3.slice(0, 80).map((it) => {
        if (it._groupDrill) {
          return `<tr class="${it.status === "UNEXPLAINED" ? "warn" : ""}">
            <td>${esc(monthName(it.period))}</td>
            <td class="amt">${naira(it.amount)}</td>
            <td class="desc">
              <details class="why-more group-drill"><summary>${esc(it.description)} — expand each item</summary>
                <div class="fee-drill">${it._groupDrill.map((x) =>
                  `<div class="gd-item">
                    <span class="item-ref">${esc(x.item_id || "")}</span>
                    ${naira(x.amount)} · ${esc(x.description || "")}
                    <span class="gd-actions">${decideCell(x)}</span>
                  </div>`).join("")}
                </div>
              </details>
            </td>
            <td class="why">${esc(it.root_cause || "")}</td>
            <td class="do">${esc(it.action || "")}</td>
            <td><span class="tag mut">grouped</span></td>
            <td><span class="tag mut">expand</span></td>
          </tr>`;
        }
        return `<tr class="${it.status === "UNEXPLAINED" ? "warn" : ""}">
          <td>${esc(monthName(it.period))}</td>
          <td class="amt">${naira(it.amount)}</td>
          <td class="desc">
            ${it._feeDrill ? `<details class="why-more"><summary>${esc(it.description)}</summary>
              <div class="fee-drill">${it._feeDrill.map((f) =>
                `<div>${esc(f.period)} · ${naira(f.amount)} · ${esc(f.description || "")}</div>`).join("")}
              </div></details>`
            : `<button class="linkbtn" data-item-amount="${esc(it.amount)}"
              data-item-period="${esc(it.period)}"
              title="${esc(it.item_id || "")} — open this line and ask the accountant to explain it">${
              esc(it.description || "(no narration)")}</button>`}
            ${it.item_id ? `<span class="item-ref">${esc(it.item_id)}</span>` : ""}</td>
          <td class="why">${(() => {
            const why = (it.root_cause || "").trim();
            if (!why) return "";
            const short = why.length > 180 ? why.slice(0, 180).trimEnd() + "…" : why;
            return `<span class="why-short">${esc(short)}</span>${
              why.length > 180 ? ` <details class="why-more"><summary>more</summary>${esc(why)}</details>` : ""
            }${it.evidence ? `<div class="ev">${esc(it.evidence)}</div>` : ""}`;
          })()}</td>
          <td class="do">${esc(it.action || "")} ${recTag(it.recommendation)}</td>
          <td><span class="tag ${it.status === "UNEXPLAINED" ? "warn" : "ok"}">${
            esc(it.status === "UNEXPLAINED" ? "unexplained" : "explained")}</span></td>
          <td>${it._feeDrill ? `<span class="tag mut">rolled up</span>` : decideCell(it)}</td>
        </tr>`;
      }).join("")}</tbody>
    </table>
    ${all3.length > 80 ? `<p class="hint">…and ${all3.length - 80} more (biggest first).</p>` : ""}
  </details>`;
}

/* Click a line's narration anywhere -> open its investigation view. */
document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-item-amount]");
  if (!b) return;
  gotoItem(b.dataset.itemPeriod, b.dataset.itemAmount);
});

/* One handler for every Accept/Reject. Reject requires a reason: sending an
   item back to the worklist is a judgement about the books, and the next
   reader needs to know what was wrong with the explanation. */
document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-rule]");
  if (!b) return;
  const decision = b.dataset.rule;
  let note = "";
  if (decision === "reject") {
    note = (prompt("Why is this ruling wrong? (required — it goes on the record)") || "").trim();
    if (!note) return;
  }
  b.disabled = true;
  try {
    const out = await (await fetch("/api/ruling", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ item_id: b.dataset.itemId || undefined,
                             amount: b.dataset.amount, period: b.dataset.period,
                             decision, note }),
    })).json();
    if (!out.ok) { toast(out.error || "Could not record the verdict.", "bad"); b.disabled = false; return; }
    toast(decision === "accept" ? "Accepted — your name is on it." : "Rejected — back to the worklist.");
    if (typeof refresh === "function") refresh(false);
  } catch { toast("Could not reach the server.", "bad"); b.disabled = false; }
})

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
        ${row("Accounted for", matched, `${pct(matched, bank)} of bank lines — paired, schedule-documented, payroll-matched or rule-classified`, "ok")}
        ${row("Bank lines outstanding", bankOut, "no cashbook counterpart found", bankOut ? "warn" : "")}
        ${row("Cashbook rows outstanding", cbOut, "no bank counterpart found", cbOut ? "warn" : "")}
        ${row("Still unexplained", unex, "identified, but no reason yet — the worklist",
              unex ? "bad" : "ok")}
      </tbody>
    </table>
  </div>`;
}

function recTag(rec) {
  // The structured recommendation every ruling carries. Rendered as a small
  // tag so the worklist reads as actions ("187 to post, 9 timing, 3 client
  // records") instead of prose to re-read. The value is fixed by the
  // accountant's enum; unknown values degrade to a plain tag.
  const meta = {
    post_to_cashbook: ["ok", "post"],
    timing: ["mut", "timing"],
    research: ["warn", "research"],
    needs_client_records: ["warn", "client recs"],
    exception: ["bad", "exception"],
  }[rec] || ["mut", rec || "—"];
  return `<span class="tag ${meta[0]}" title="recommendation">${meta[1]}</span>`;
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
        <td class="why">${esc(i.root_cause || "")}${
          // What ESTABLISHED the cause, not just what the cause is. A reader
          // who cannot see the basis has to take the explanation on trust.
          i.evidence ? `<div class="ev">${esc(i.evidence)}</div>` : ""}</td>
        <td class="do">${esc(i.action || "")} ${recTag(i.recommendation)}${
          i.status === "UNEXPLAINED"
            ? ` <span class="tag warn">unexplained</span>` : ""}</td>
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
   @media print cannot reliably override. So open every group AND the collapsed
   routine tier before printing and restore afterwards — a signed sheet must
   never omit evidence. */
let _reopen = [];
window.addEventListener("beforeprint", () => {
  _reopen = [...document.querySelectorAll(
    "#statement details.group:not([open]), #statement details.tier-collapse:not([open]), "
    + "#statement details.settled-toggle:not([open])")];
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

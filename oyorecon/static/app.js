/* ===== OYO Recon — frontend app =====
   Talks to the JSON API in oyorecon/web.py. All maths happened server-side
   in exact Decimal — this file only draws what the code already proved. */
"use strict";

const $ = (sel) => document.querySelector(sel);
let STATE = null;
let CHARTS = [];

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

/* ---------- count-up animation ---------- */
function countUp(el, target, fmt) {
  const t0 = performance.now(), dur = 1100;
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
  Chart.defaults.color = "#8fa1bd";
  Chart.defaults.font.family =
    '"Segoe UI Variable","Segoe UI",system-ui,sans-serif';
  Chart.defaults.borderColor = "rgba(148,163,184,.08)";
  Chart.defaults.plugins.legend.labels.boxWidth = 12;
  Chart.defaults.plugins.legend.labels.boxHeight = 12;
}
const moneyTip = { callbacks: { label: (c) =>
  (c.dataset.label ? c.dataset.label + ": " : "") +
  naira(c.parsed.y ?? c.parsed) } };
const moneyAxis = { ticks: { callback: (v) => short(v) },
                    grid: { color: "rgba(148,163,184,.07)" } };

function makeChart(id, cfg) {
  const el = document.getElementById(id);
  if (!el) return;
  CHARTS.push(new Chart(el, cfg));
}
function killCharts() { CHARTS.forEach((c) => c.destroy()); CHARTS = []; }

function grad(id, c1, c2) {
  const ctx = document.getElementById(id).getContext("2d");
  const g = ctx.createLinearGradient(0, 0, 0, 280);
  g.addColorStop(0, c1); g.addColorStop(1, c2);
  return g;
}

/* ---------- dashboard rendering ---------- */
function skeletonDash() {
  $("#dash").innerHTML = `
    <div class="skeleton sk-hero"></div>
    <div class="kpis">${'<div class="skeleton sk-kpi"></div>'.repeat(5)}</div>
    <div class="charts">
      <div class="skeleton sk-chart span2"></div>
      <div class="skeleton sk-chart"></div>
      <div class="skeleton sk-chart"></div>
    </div>`;
}

function emptyDash(msg) {
  $("#dash").innerHTML = `
    <div class="empty fade-up">
      <div class="ico">📊</div>
      <p><b>No reconciliation yet.</b></p>
      <p>${esc(msg)}</p>
    </div>`;
}

function renderDash(r) {
  killCharts();
  if (!r) {
    const s = STATE || {};
    const msg = !s.inputs || !s.inputs.statement_present
      ? "Start with Step 1 on the left — add the bank statement and cashbook."
      : !s.plan?.approved
        ? "Build and approve the plan (Steps 2–3), then run Step 4."
        : "Everything is approved — press “Run reconciliation” on the left.";
    emptyDash(msg);
    return;
  }
  if (!r.ok) { emptyDash(r.error || "The last run was refused."); return; }

  const t = r.tieout || {};
  const months = t.months || [];
  const nTie = months.filter((m) => m.status === "TIES").length;
  const nRev = t.months_to_review ?? 0;
  const sal = r.salary_months || [];
  const nExact = sal.filter((s) => s.verdict === "EXACT").length;
  const hasFlow = months.length && months[0].bank_in !== undefined;
  const gapNum = Number(t.closing_difference || 0);

  const proof = t.consistent
    ? '<span class="ok">✓ Every naira of the gap is accounted for</span>'
    : '<span class="bad">✗ The gap does not add up — investigate</span>';

  const monthRows = months.map((m) => {
    const d = Number(m.difference);
    const cls = d > 0 ? "pos" : d < 0 ? "neg" : "";
    const chip = m.status === "TIES" ? "ok"
      : m.status === "REVIEW" ? "warn" : "info";
    return `<tr><td>${esc(m.period)}</td>
      <td class="amt">${naira(m.books_net)}</td>
      <td class="amt">${naira(m.bank_net)}</td>
      <td class="amt ${cls}">${naira(m.difference)}</td>
      <td><span class="chip ${chip}">${esc(m.status)}</span></td></tr>`;
  }).join("");

  const topRows = (r.top || []).map((e) =>
    `<tr><td class="amt">${e.risk}</td><td>${esc(e.kind)}</td>
     <td>${esc(e.detail)}</td></tr>`).join("");

  const salList = (r.salary_lines || []).map((s) => `<li>${esc(s)}</li>`).join("");

  $("#dash").innerHTML = `
  <div class="stagger">
    <div class="hero">
      <div class="label">The books and the bank disagree at year-end by</div>
      <div class="big" id="heroGap">₦0.00</div>
      <div class="proof">${proof} &nbsp;·&nbsp; <b>${nTie}</b> month(s) tie,
        <b>${nRev}</b> need review &nbsp;·&nbsp; run #${r.run_id}</div>
    </div>

    <div class="kpis">
      <div class="kpi ${gapNum === 0 ? "good" : "bad"}">
        <div class="kpi-v">${naira(t.closing_difference)}</div>
        <div class="kpi-l">year-end gap, books vs bank</div></div>
      <div class="kpi ${nTie ? "good" : "warn"}">
        <div class="kpi-v">${nTie} / ${months.length}</div>
        <div class="kpi-l">months that tie exactly</div></div>
      <div class="kpi ${nExact ? "good" : "warn"}">
        <div class="kpi-v">${nExact} of ${sal.length || "—"}</div>
        <div class="kpi-l">payrolls found exactly in the bank</div></div>
      <div class="kpi warn"><div class="kpi-v">${r.exceptions ?? 0}</div>
        <div class="kpi-l">items flagged for review</div></div>
      <div class="kpi"><div class="kpi-v">${r.matches ?? 0}</div>
        <div class="kpi-l">lines matched book-to-bank</div></div>
    </div>

    <div class="charts">
      <div class="chartcard span2">
        <h3>Books vs bank — how much moved each month</h3>
        <div class="sub">Blue: your cashbook. Teal: the bank statement.
          Red line: the gap between them.</div>
        <canvas id="cMonths" height="105"></canvas></div>
      <div class="chartcard">
        <h3>The gap, growing over the year</h3>
        <canvas id="cGap" height="190"></canvas></div>
      <div class="chartcard">
        <h3>What was flagged, by type</h3>
        <canvas id="cKinds" height="190"></canvas></div>
      ${hasFlow ? `<div class="chartcard span2">
        <h3>Bank cash flow — money in vs money out</h3>
        <canvas id="cFlow" height="105"></canvas></div>` : ""}
      ${sal.length ? `<div class="chartcard span2">
        <h3>Payroll vs bank — green found exactly, red not found</h3>
        <canvas id="cSalary" height="105"></canvas></div>` : ""}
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
      <p class="hint">Did each month's payroll match the bank?
         (Green months tied to the kobo; “NOT FOUND” months were not paid
         from this account — ask where they were paid from.)</p>
      <ul style="font-size:13.5px;line-height:1.9">${salList}</ul>
    </div>

    <div class="tcard">
      <h3>Top things for a human to review</h3>
      <p class="hint">The system flags these — it never fixes them. A person
         checks each one.</p>
      <table class="grid">
        <tr><th style="text-align:right">Risk</th><th>Type</th><th>Detail</th></tr>
        ${topRows}</table>
    </div>
  </div>`;

  countUp($("#heroGap"), gapNum, naira);

  /* charts */
  const labels = months.map((m) => m.period);
  makeChart("cMonths", {
    data: { labels, datasets: [
      { type: "bar", label: "Books moved", borderRadius: 6,
        backgroundColor: grad("cMonths", "rgba(59,130,246,.95)", "rgba(59,130,246,.45)"),
        data: months.map((m) => Number(m.books_net)) },
      { type: "bar", label: "Bank moved", borderRadius: 6,
        backgroundColor: grad("cMonths", "rgba(34,211,238,.9)", "rgba(34,211,238,.4)"),
        data: months.map((m) => Number(m.bank_net)) },
      { type: "line", label: "Gap", borderColor: "#f87171", tension: .35,
        pointRadius: 3, pointBackgroundColor: "#f87171",
        data: months.map((m) => Number(m.difference)) }]},
    options: { plugins: { tooltip: moneyTip }, scales: { y: moneyAxis } } });

  makeChart("cGap", {
    type: "line",
    data: { labels, datasets: [{
      label: "Running gap (books minus bank)", fill: true, tension: .3,
      borderColor: "#fbbf24", pointRadius: 3, pointBackgroundColor: "#fbbf24",
      backgroundColor: grad("cGap", "rgba(251,191,36,.30)", "rgba(251,191,36,.02)"),
      data: months.map((m) => Number(m.running ?? 0)) }]},
    options: { plugins: { tooltip: moneyTip, legend: { display: false } },
               scales: { y: moneyAxis } } });

  const kinds = r.exceptions_by_kind || {};
  if (Object.keys(kinds).length) {
    makeChart("cKinds", {
      type: "doughnut",
      data: { labels: Object.keys(kinds), datasets: [{
        data: Object.values(kinds), borderWidth: 0, hoverOffset: 6,
        backgroundColor: ["#3b82f6", "#f87171", "#fbbf24", "#34d399",
                          "#a78bfa", "#22d3ee", "#94a3b8", "#f472b6"] }]},
      options: { cutout: "62%", plugins: { legend: { position: "right" } } } });
  }

  if (hasFlow) {
    makeChart("cFlow", {
      type: "bar",
      data: { labels, datasets: [
        { label: "Money in", borderRadius: 6, backgroundColor: "rgba(52,211,153,.8)",
          data: months.map((m) => Number(m.bank_in)) },
        { label: "Money out", borderRadius: 6, backgroundColor: "rgba(248,113,113,.8)",
          data: months.map((m) => Number(m.bank_out)) }]},
      options: { plugins: { tooltip: moneyTip }, scales: { y: moneyAxis } } });
  }

  if (sal.length) {
    const VC = { EXACT: "#34d399", INDIVIDUAL: "#3b82f6",
                 NEAR: "#fbbf24", NOT_FOUND: "#f87171" };
    makeChart("cSalary", {
      type: "bar",
      data: { labels: sal.map((s) => s.period), datasets: [{
        label: "Payroll total", borderRadius: 8,
        backgroundColor: sal.map((s) => VC[s.verdict] || "#94a3b8"),
        data: sal.map((s) => Number(s.support_total)) }]},
      options: { plugins: { legend: { display: false }, tooltip: { callbacks: {
          label: (c) => naira(c.parsed.y) + " — " + sal[c.dataIndex].verdict } } },
        scales: { y: moneyAxis } } });
  }
}

/* ---------- workflow rail ---------- */
function setStep(id, state, chipText, chipKind) {
  const el = $(id);
  el.classList.toggle("done", state === "done");
  el.classList.toggle("active", state === "active");
  if (state === "done") el.querySelector("[data-dot]").textContent = "✓";
  const chip = el.querySelector("[data-chip]");
  chip.textContent = chipText;
  chip.className = "chip " + (chipKind || "");
}

function renderRail() {
  const s = STATE;
  const inp = s.inputs;
  const haveFiles = !!(inp && inp.statement_present && inp.cashbook_present);

  if (inp) {
    const name = (p) => esc(String(p).split(/[\\/]/).pop());
    $("#fileList").innerHTML =
      `🏦 <b>${inp.statement_file ? name(inp.statement_file) : "<i>no statement yet</i>"}</b><br>` +
      `📒 <b>${inp.cashbook_file ? name(inp.cashbook_file) : "<i>no cashbook yet</i>"}</b><br>` +
      `📑 ${inp.adhoc_files.length} support file(s)`;
  } else {
    $("#fileList").innerHTML = `<i>${esc(s.error || "could not read the folder")}</i>`;
  }

  const plan = s.plan || {};
  const rec = s.reconcile;

  setStep("#step-files", haveFiles ? "done" : "active",
          haveFiles ? "ready" : "needed", haveFiles ? "ok" : "warn");
  setStep("#step-plan",
          plan.exists ? "done" : haveFiles ? "active" : "",
          plan.exists ? "built" : "not built", plan.exists ? "ok" : "");
  setStep("#step-approve",
          plan.approved ? "done" : plan.exists ? "active" : "",
          plan.approved ? "approved" : "waiting", plan.approved ? "ok" : plan.exists ? "warn" : "");
  setStep("#step-recon",
          rec && rec.ok ? "done" : plan.approved ? "active" : "",
          rec && rec.ok ? "run #" + rec.run_id : "ready",
          rec && rec.ok ? "ok" : "");

  $("#btnPlan").disabled = !haveFiles;
  $("#btnApprove").disabled = !(plan.exists && !plan.approved);
  $("#btnReconcile").disabled = !plan.approved;
  $("#btnViewPlan").hidden = !plan.text;

  const top = $("#topStatus");
  if (rec && rec.ok) { top.textContent = `Run #${rec.run_id} — reconciled ✓`; top.className = "chip big ok"; }
  else if (plan.approved) { top.textContent = "Plan approved — ready to reconcile"; top.className = "chip big info"; }
  else if (plan.exists) { top.textContent = "Plan built — awaiting your approval"; top.className = "chip big warn"; }
  else if (haveFiles) { top.textContent = "Files ready — build the plan"; top.className = "chip big info"; }
  else { top.textContent = "Add your files to begin"; top.className = "chip big"; }

  $("#btnDownload").hidden = !s.report_ready;
}

/* ---------- state ---------- */
async function refresh(showSkeleton = false) {
  if (showSkeleton) skeletonDash();
  const r = await fetch("/api/state");
  STATE = await r.json();
  renderRail();
  renderDash(STATE.reconcile);
}

/* ---------- actions ---------- */
function wire() {
  $("#btnUpload").onclick = () => $("#fileInput").click();
  $("#fileInput").onchange = async (e) => {
    const fd = new FormData();
    for (const f of e.target.files) fd.append("files", f);
    busy($("#btnUpload"), true, "Uploading…");
    try {
      const out = await (await fetch("/api/upload", { method: "POST", body: fd })).json();
      toast(`Uploaded ${out.saved} file(s).`, "ok");
    } catch { toast("Upload failed.", "bad"); }
    busy($("#btnUpload"), false);
    refresh();
  };

  $("#btnPlan").onclick = async () => {
    busy($("#btnPlan"), true, "Reading the records…");
    toast("Building the plan — the AI is reading the records (up to a minute).");
    try {
      const out = await (await fetch("/api/plan", { method: "POST" })).json();
      if (out.ok) { toast(`Plan #${out.plan_id} built — read it, then approve.`, "ok"); openPlan(out.text); }
      else toast(out.error, "bad");
    } catch { toast("Plan failed — is the server still running?", "bad"); }
    busy($("#btnPlan"), false);
    refresh();
  };

  $("#btnApprove").onclick = approve;
  $("#planApprove").onclick = () => { $("#planModal").hidden = true; approve(); };
  $("#btnViewPlan").onclick = () => openPlan(STATE.plan.text);
  $("#planClose").onclick = () => { $("#planModal").hidden = true; };
  $("#planModal").onclick = (e) => { if (e.target.id === "planModal") $("#planModal").hidden = true; };

  $("#btnReconcile").onclick = async () => {
    busy($("#btnReconcile"), true, "Reconciling…");
    skeletonDash();
    toast("Reconciling books vs bank — this takes a minute or two.");
    try {
      const out = await (await fetch("/api/reconcile", { method: "POST" })).json();
      if (out.ok) toast("Reconciliation complete.", "ok");
      else toast(out.error || "Reconciliation refused.", "bad");
    } catch { toast("Reconcile failed — is the server still running?", "bad"); }
    busy($("#btnReconcile"), false);
    refresh();
  };

  $("#askForm").onsubmit = ask;
}

async function approve() {
  const out = await (await fetch("/api/approve", { method: "POST" })).json();
  if (out.ok) toast(`Plan #${out.plan_id} approved — you can reconcile now.`, "ok");
  else toast(out.error, "bad");
  refresh();
}

function openPlan(text) {
  $("#planText").textContent = text || "(no plan text)";
  $("#planApprove").hidden = !!STATE?.plan?.approved;
  $("#planModal").hidden = false;
}

/* ---------- ask the accountant ---------- */
function bubble(html, cls) {
  const el = document.createElement("div");
  el.className = "msg " + cls;
  el.innerHTML = html;
  $("#chat").appendChild(el);
  el.scrollIntoView({ behavior: "smooth", block: "end" });
  return el;
}

async function ask(e) {
  e.preventDefault();
  const q = $("#askInput").value.trim();
  if (!q) return;
  $("#askInput").value = "";
  bubble(esc(q), "user");
  const wait = bubble(
    `<div class="typing"><i></i><i></i><i></i></div>
     <div class="hint">investigating with the checking tools — can take a
     minute or two…</div>`, "bot");
  $("#askBtn").disabled = true;
  try {
    const out = await (await fetch("/api/ask", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: q }) })).json();
    if (!out.ok) { wait.innerHTML = `<b>Problem:</b> ${esc(out.error)}`; }
    else {
      const ver = out.unverified.length
        ? `<span class="verified no">⚠ careful — not tool-proven:
           ${esc(out.unverified.join(", "))}</span>`
        : `<span class="verified ok">✓ every figure checked by the code</span>`;
      const trail = out.trail.length
        ? `<details><summary>How it checked (${out.trail.length} tool calls)
           </summary>${out.trail.map((t) => "· " + esc(t)).join("<br>")}</details>`
        : "";
      wait.innerHTML = `${esc(out.answer)}<br>${ver}${trail}`;
    }
  } catch { wait.innerHTML = "<b>Problem:</b> the request failed — is the server running?"; }
  $("#askBtn").disabled = false;
}

/* ---------- boot ---------- */
chartDefaults();
wire();
skeletonDash();
refresh();

/* ===== OYO Recon — frontend app =====
   Talks to the JSON API in oyorecon/web.py. All maths happened server-side
   in exact Decimal — this file only draws what the code already proved. */
"use strict";

const $ = (sel) => document.querySelector(sel);
let STATE = null;
let CHARTS = [];

/* ---------- palette (one ink, one accent, semantic red/amber) ---------- */
const INK = "#1c1917", INK2 = "#57534e", MUT = "#a09a92";
const GREEN = "#15803d", RED = "#b91c1c", AMBER = "#b45309";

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
  Chart.defaults.borderColor = "#f1efec";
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
                    grid: { color: "#f1efec" } };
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

  const proof = t.consistent
    ? `<span class="ok">${CHECK} Every naira of the gap is accounted for</span>`
    : '<span class="bad">The gap does not add up — investigate</span>';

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

  $("#dash").innerHTML = `
  <div class="fade">
    <div class="hero">
      <div class="label">Year-end difference · books vs bank</div>
      <div class="hero-num" id="heroGap">₦0.00</div>
      <div class="proof">${proof}<span class="sep">·</span>
        ${nTie} of ${months.length} months tie<span class="sep">·</span>
        run #${r.run_id}</div>
    </div>

    <div class="stats">
      <div class="stat"><div class="stat-v">${naira(t.opening_difference)}</div>
        <div class="stat-l">gap already there at opening</div></div>
      <div class="stat"><div class="stat-v ${nTie ? "good" : ""}">${nTie} / ${months.length}</div>
        <div class="stat-l">months that tie exactly</div></div>
      <div class="stat"><div class="stat-v ${nExact ? "good" : ""}">${nExact} of ${sal.length || "—"}</div>
        <div class="stat-l">payrolls found exactly in the bank</div></div>
      <div class="stat"><div class="stat-v">${r.exceptions ?? 0}</div>
        <div class="stat-l">items flagged for review</div></div>
      <div class="stat"><div class="stat-v">${r.matches ?? 0}</div>
        <div class="stat-l">lines matched book-to-bank</div></div>
    </div>

    <div class="charts">
      <div class="chartcard span2">
        <h3>Monthly movement — books vs bank</h3>
        <div class="sub">Dark: the cashbook. Green: the bank statement.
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
      <p class="hint">Did each month's payroll match the bank? “Not found”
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
      { type: "bar", label: "Books", backgroundColor: INK,
        borderRadius: 2, maxBarThickness: 18,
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
        backgroundColor: [INK, INK2, MUT, "#d8d5cf", AMBER, RED, GREEN] }]},
      options: { cutout: "68%", plugins: { legend: { position: "right" } } } });
  }

  if (hasFlow) {
    makeChart("cFlow", {
      type: "bar",
      data: { labels, datasets: [
        { label: "Money in", backgroundColor: GREEN, borderRadius: 2,
          maxBarThickness: 18, data: months.map((m) => Number(m.bank_in)) },
        { label: "Money out", backgroundColor: "#dcd9d3", borderRadius: 2,
          maxBarThickness: 18, data: months.map((m) => Number(m.bank_out)) }]},
      options: { plugins: { tooltip: moneyTip },
                 scales: { y: moneyAxis, x: plainAxis } } });
  }

  if (sal.length) {
    const VC = { EXACT: GREEN, INDIVIDUAL: INK, NEAR: AMBER, NOT_FOUND: RED };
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
    const name = (p) => String(p).split(/[\\/]/).pop();
    const row = (lbl, path) => path
      ? `<div class="frow"><span class="lbl">${lbl}</span>
         <b>${esc(name(path))}</b>
         <button class="frm" data-rm="${esc(name(path))}"
                 title="Remove this file">✕</button></div>`
      : `<div class="frow"><span class="lbl">${lbl}</span><i>none yet</i></div>`;
    let h = row("Statement", inp.statement_file) +
            row("Cashbook", inp.cashbook_file);
    if (inp.adhoc_files.length)
      inp.adhoc_files.forEach((f) => { h += row("Support", f); });
    else h += row("Support", null);
    $("#fileList").innerHTML = h;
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
  $("#btnReconcile").disabled = !(plan.approved && haveFiles);
  $("#btnViewPlan").hidden = !plan.text;

  const top = $("#topStatus");
  if (rec && rec.ok) top.textContent = `Run #${rec.run_id} — reconciled`;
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

  $("#btnUpload").onclick = () => $("#fileInput").click();
  $("#fileInput").onchange = async (e) => {
    const fd = new FormData();
    for (const f of e.target.files) fd.append("files", f);
    busy($("#btnUpload"), true, "Uploading…");
    try {
      const out = await (await fetch("/api/upload", { method: "POST", body: fd })).json();
      toast(`Uploaded ${out.saved} file(s).`);
    } catch { toast("Upload failed.", "bad"); }
    busy($("#btnUpload"), false);
    refresh();
  };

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
  $("#planApprove").onclick = () => { $("#planModal").hidden = true; approve(); };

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
    busy($("#btnReconcile"), true, "Reconciling…");
    skeletonDash();
    toast("Reconciling books vs bank — this takes a minute or two.");
    try {
      const out = await (await fetch("/api/reconcile", { method: "POST" })).json();
      if (out.ok) toast("Reconciliation complete.");
      else toast(out.error || "Reconciliation refused.", "bad");
    } catch { toast("Reconcile failed — is the server still running?", "bad"); }
    busy($("#btnReconcile"), false);
    refresh();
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

/* ---------- boot ---------- */
chartDefaults();
wire();
skeletonDash();
refresh();

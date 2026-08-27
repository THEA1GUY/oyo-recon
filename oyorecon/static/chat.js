/* ============================================================================
   LUXERON — the chat-first shell.

   The front door is a conversation. The accountant describes the job, attaches
   the documents, and the agent runs the workflow that the left rail used to
   drive by hand. The dashboard and the month statement are unchanged — they are
   now what the agent PRODUCES, reached from the conversation.

   WHAT IS REAL vs WHAT IS SIMULATED — read this before trusting the screen:

     REAL  · every figure. All numbers come from /api/state and /api/runs/:id.
             Nothing here computes, rounds, guesses or hardcodes money.
     REAL  · the workflow. "Reconcile my account" genuinely calls /api/plan,
             then /api/approve (only after you approve), then /api/reconcile.
     REAL  · the inline questions. Approving the plan and choosing the period
             are decisions the backend actually requires.
     REAL  · free-text questions. They go to /api/ask (the checked accountant)
             and carry its own verified / not-tool-proven badge.
     MOCK  · the fine-grained progress steps inside a phase ("reading the
             cashbook…"). The server does not stream progress yet, so these are
             indicative labels on a real, running request. They are marked as
             such in the UI and are produced by ONE function —
             `subscribeToRunProgress` — which is where a real stream plugs in.

   Loaded after app.js, so app.js's top-level declarations (naira, esc,
   monthName, statementHTML, …) are in scope. Everything here lives in an IIFE
   and publishes exactly one global: `window.CHAT`.
   ========================================================================= */
"use strict";

(function () {

const q = (sel, root) => (root || document).querySelector(sel);
const LUX = () => window.LUX || {};

/* A session can expire mid-workflow — the auth cookie is signed with the
   password, so a server restart or a timeout invalidates it. When that happens
   a write returns 401, and showing the raw "Not signed in" strands the user on
   a half-finished plan. Instead: bounce to /login, remembering where they were,
   so they sign in and land back here. Every write goes through this. */
async function api(url, opts) {
  const r = await fetch(url, opts);
  if (r.status === 401) {
    const back = encodeURIComponent(location.pathname + location.search);
    location.href = "/login?next=" + back;
    throw new Error("session expired");     // stop the caller cleanly
  }
  return r.json();
}

/* app.js owns the formatters; never re-implement money formatting. */
const money = (v) => LUX().naira(v);
const safe = (s) => LUX().esc(s);
const mName = (p) => LUX().monthName(p);

const ICON_PLUS = `<svg viewBox="0 0 20 20" width="17" height="17" aria-hidden="true">
  <path d="M10 4.5v11M4.5 10h11" stroke="currentColor" stroke-width="1.8"
        stroke-linecap="round"/></svg>`;
const ICON_SEND = `<svg viewBox="0 0 20 20" width="16" height="16" aria-hidden="true">
  <path d="M4 10h11M10.5 5.5 15 10l-4.5 4.5" stroke="currentColor"
        stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"
        fill="none"/></svg>`;

const ROLE_WORD = {
  statement: "bank statement",
  cashbook: "cashbook",
  adhoc: "support / payroll",
  ignore: "ignored",
  unknown: "role not detected",
};

let STATE = null;         // the last /api/state payload
let RUNS = [];            // the run archive, newest first
let busyRun = false;      // a workflow run is in flight
let seq = 0;              // ids for progress panels / question cards

/* ===========================================================================
   Transcript primitives
   ======================================================================== */

function thread() { return q("#convoThread"); }

function atBottom() {
  const s = q("#convoScroll");
  return !s || s.scrollHeight - s.scrollTop - s.clientHeight < 80;
}
function scrollDown(force) {
  const s = q("#convoScroll");
  if (!s) return;
  if (force || atBottom()) s.scrollTop = s.scrollHeight;
}

function openingGone() {
  const o = q("#convoOpen");
  if (o) o.remove();
}

/** Append a block to the transcript and return its element. */
function push(cls, html) {
  openingGone();
  const el = document.createElement("div");
  el.className = "m " + cls;
  el.innerHTML = html;
  thread().appendChild(el);
  scrollDown(true);
  return el;
}

function sayUser(text) { return push("m-user", safe(text)); }

/** The agent speaking. `html` is trusted markup assembled here, never raw input. */
function sayAgent(html) {
  return push("m-agent", `<span class="who">Luxeron</span>${html}`);
}

/* ===========================================================================
   Agent progress panel.
   ======================================================================== */

function makeSteps(title) {
  const id = "sp" + (++seq);
  const el = push("", `
    <details class="steps-panel" id="${id}" open>
      <summary>
        <span class="pulse" aria-hidden="true"></span>
        <span class="sp-now">${safe(title)}</span>
        <span class="sp-toggle"></span>
      </summary>
      <div class="sp-body">
        <p class="sp-note">Step labels are indicative — the server does not
          stream progress yet, so these mark the stage of a real request rather
          than reporting the engine's exact position. Every figure that follows
          comes from the server.</p>
        <ol class="steplog"></ol>
      </div>
    </details>`);

  const list = q("ol.steplog", el);
  const now = q(".sp-now", el);

  /* A long request (a full ingest is minutes) outruns the scripted labels and
     the panel then looks frozen. An elapsed clock is honest — it claims only
     that we are still waiting, which is exactly what we know — and it tells the
     user the difference between "working" and "hung". */
  const t0 = Date.now();
  const elapsed = document.createElement("span");
  elapsed.className = "sp-elapsed";
  q("summary", el).insertBefore(elapsed, q(".sp-toggle", el));
  const tick = setInterval(() => {
    const s = Math.round((Date.now() - t0) / 1000);
    const mm = String(Math.floor(s / 60)).padStart(2, "0");
    const ss = String(s % 60).padStart(2, "0");
    elapsed.textContent = `${mm}:${ss}`;
    // Past a minute, say plainly that this is expected rather than broken.
    if (s === 60) {
      const li = document.createElement("li");
      li.dataset.state = "run";
      li.innerHTML = `<span class="tick">·</span><span class="sp-slow">Still
        working — reading every page of the statement takes a few minutes.</span>`;
      list.appendChild(li);
    }
  }, 1000);

  const api = {
    /** Mark the previous step done and start a new one. */
    step(text) {
      const prev = list.lastElementChild;
      if (prev && prev.dataset.state === "run") {
        prev.dataset.state = "done";
        q(".tick", prev).textContent = "✓";
      }
      const li = document.createElement("li");
      li.dataset.state = "run";
      li.innerHTML = `<span class="tick">·</span><span>${safe(text)}</span>`;
      list.appendChild(li);
      now.textContent = text;
      scrollDown();
    },
    /** Close the panel out: "done" or "fail". */
    finish(state, text) {
      clearInterval(tick);                    // stop the elapsed clock
      const last = list.lastElementChild;
      if (last && last.dataset.state === "run") {
        last.dataset.state = state === "fail" ? "fail" : "done";
        q(".tick", last).textContent = state === "fail" ? "✕" : "✓";
      }
      now.textContent = text;
      const dot = q(".pulse", el);
      if (dot) dot.remove();
      q("details", el).open = false;
    },
  };
  return api;
}

/* ---------------------------------------------------------------------------
   ▓▓▓ PLUG POINT — REAL PROGRESS STREAM GOES HERE ▓▓▓

   This is the ONLY source of the fine-grained step labels. Today it replays a
   fixed script on a timer while a real request is in flight; nothing it emits
   is derived from the engine.

   To make progress real, keep this signature and swap the body for a stream —
   e.g. an EventSource on a future `GET /api/progress` — calling `onStep(text)`
   per event and resolving the returned stop function on close. No other code
   needs to change, and the "indicative" note in `makeSteps` should then be
   deleted, because the labels would no longer be indicative.

   No such endpoint exists yet; none is invented here.
   ------------------------------------------------------------------------ */
const MOCK_STEPS = {
  plan: [
    "Opening the input folder",
    "Reading the bank statement",
    "Reading the cashbook",
    "Sampling narrations and date formats",
    "Drafting the reconciliation plan",
  ],
  reconcile: [
    "Bucketing entries by month",
    "Matching cashbook lines to bank lines",
    "Classifying the unmatched remainder",
    "Building each month's statement",
    "Proving the variance sums to the gap",
  ],
};

function subscribeToRunProgress(phase, onStep) {
  const script = MOCK_STEPS[phase] || [];
  let i = 0, timer = null;
  const tick = () => {
    if (i >= script.length) return;
    onStep(script[i++]);
    timer = setTimeout(tick, 2200 + Math.random() * 1600);
  };
  tick();
  return () => { if (timer) clearTimeout(timer); };
}

/* ===========================================================================
   Inline questions — the agent asking mid-run.
   ======================================================================== */

/**
 * Render a question card. `opts.buttons` is [{label, kind, value}] and
 * `opts.answer` adds a free-text reply box. Resolves with
 * {choice, text} once the human decides.
 */
function askInline(opts) {
  return new Promise((resolve) => {
    const btns = (opts.buttons || []).map((b, n) =>
      `<button class="btn ${b.kind || "ghost"} sm" data-choice="${n}">${safe(b.label)}</button>`
    ).join("");
    const answer = opts.answer
      ? `<div class="q-answer">
           <input type="text" data-answer placeholder="${safe(opts.answer)}"
                  autocomplete="off" aria-label="${safe(opts.answer)}">
           <button class="btn ghost sm" data-choice="answer">Send reply</button>
         </div>`
      : "";

    const el = push("", `
      <div class="qcard" role="group" aria-label="Question from the agent">
        <h3>${safe(opts.title)}</h3>
        <div class="q-body">${opts.bodyHTML || safe(opts.body || "")}</div>
        <div class="q-actions">${btns}</div>
        ${answer}
      </div>`);

    const card = q(".qcard", el);
    const input = q("[data-answer]", card);

    const settle = (choice, text, echo) => {
      card.dataset.answered = "true";
      q(".q-actions", card).remove();
      const box = q(".q-answer", card);
      if (box) box.remove();
      const p = document.createElement("p");
      p.className = "q-chosen";
      p.textContent = "You answered: " + echo;
      card.appendChild(p);
      // `card` goes back with the answer so the caller can read any inputs it
      // put inside the question body (e.g. the month range).
      resolve({ choice, text, card });
    };

    card.addEventListener("click", (e) => {
      const b = e.target.closest("[data-choice]");
      if (!b || card.dataset.answered) return;
      if (b.dataset.choice === "answer") {
        const t = (input.value || "").trim();
        if (!t) { input.focus(); return; }
        settle("answer", t, t);
        return;
      }
      const chosen = opts.buttons[Number(b.dataset.choice)];
      settle(chosen.value, "", chosen.label);
    });

    if (input) {
      input.addEventListener("keydown", (e) => {
        if (e.key === "Enter") { e.preventDefault(); q('[data-choice="answer"]', card).click(); }
      });
    }
    if (opts.focus !== false && input) input.focus();
    scrollDown(true);
  });
}

/* ===========================================================================
   Attached documents
   ======================================================================== */

/* A real folder holds thirty payroll sheets. Showing all of them would push the
   composer off the screen, so the chips collapse to the documents that decide
   whether a run can start (statement + cashbook) plus a count. */
const CHIP_LIMIT = 6;
let chipsExpanded = false;

function chipHTML(f) {
  /* A preflight flag that names this file gets a small inline badge on the
     chip — the accountant sees "duplicate month" / "mislabelled" before any
     run is attempted, instead of after the AI already tripped over it. */
  const pf = (STATE && STATE.inputs && STATE.inputs.preflight) || { flags: [] };
  const mine = pf.flags.filter((fl) => (fl.files || []).includes(f.name));
  const badges = mine.map((fl) => {
    const cls = fl.severity === "error" ? "pf-err" : "pf-warn";
    return `<span class="pf-badge ${cls}" title="${safe(fl.message)}">${safe(fl.kind.replace(/_/g, " "))}</span>`;
  }).join("");
  return `
    <span class="chip" data-role="${safe(f.role || "unknown")}">
      <span class="c-name" title="${safe(f.name)}">${safe(f.name)}</span>
      <span class="c-role">${safe(ROLE_WORD[f.role] || f.role || "unknown")}</span>
      ${badges}
      <button class="c-rm" data-rm="${safe(f.name)}" type="button"
              aria-label="Remove ${safe(f.name)}" title="Remove">✕</button>
    </span>`;
}

function renderChips() {
  const box = q("#composerChips");
  if (!box) return;
  const files = (STATE && STATE.inputs && STATE.inputs.files) || [];
  box.classList.toggle("expanded", chipsExpanded);

  if (chipsExpanded || files.length <= CHIP_LIMIT) {
    box.innerHTML = files.map(chipHTML).join("") + (files.length > CHIP_LIMIT
      ? `<button class="chip more" data-chips-toggle type="button">Show fewer</button>` : "");
    return;
  }
  /* Rank so the two files the run actually needs are never the ones hidden. */
  const rank = { statement: 0, cashbook: 1, unknown: 2, adhoc: 3, ignore: 4 };
  const shown = files.slice()
    .sort((a, b) => (rank[a.role] ?? 5) - (rank[b.role] ?? 5))
    .slice(0, CHIP_LIMIT);
  box.innerHTML = shown.map(chipHTML).join("") +
    `<button class="chip more" data-chips-toggle type="button"
             aria-expanded="false">${files.length - shown.length} more attached</button>`;
}

async function uploadFiles(fileList) {
  if (!fileList || !fileList.length) return;
  const fd = new FormData();
  for (const f of fileList) fd.append("files", f);
  const names = [...fileList].map((f) => f.name);
  const box = q(".composer-box");
  if (box) box.classList.add("loading");
  try {
    const out = await (await fetch("/api/upload", { method: "POST", body: fd })).json();
    if (out && out.ok) {
      await LUX().refresh();               // re-reads roles from the server
      sayAgent(`<p>Attached ${out.saved} document${out.saved === 1 ? "" : "s"}:
        ${names.map((n) => "<b>" + safe(n) + "</b>").join(", ")}.</p>
        <p class="quiet">The role beside each chip is what the pipeline resolved
        from the file itself. If one is wrong, change it under
        <b>Manual controls</b> in the left rail — the reconciliation uses the
        role, not the file name.</p>`);
    } else {
      LUX().toast("Upload failed.", "bad");
    }
  } catch {
    LUX().toast("Upload failed — is the server still running?", "bad");
  }
  if (box) box.classList.remove("loading");
}

/* ===========================================================================
   The result card — a run resolving into the report.
   ======================================================================== */

/**
 * One figure in the result card. `kind` is "money" or "count" — a count must
 * never be run through the naira formatter, and a figure the run did not
 * report renders as an em dash rather than a substituted number.
 */
function figure(value, label, kind, cls) {
  const missing = value === null || value === undefined || value === "";
  const v = missing
    ? `<span class="rc-v" style="color:var(--mut)">—</span>`
    : `<span class="rc-v ${cls || ""}">${
        kind === "money" ? money(value) : safe(String(value))}</span>`;
  return `<div class="rc-fig">${v}<div class="rc-l">${safe(label)}</div></div>`;
}

/**
 * Build the compact result card from a REAL reconcile payload. Any figure the
 * run did not report is rendered as an em dash — never substituted, never
 * derived. (A raw bank−cashbook difference is NOT the unreconciled variance.)
 */
function resultCardHTML(rec) {
  const ys = rec.year_summary || {};
  const months = rec.monthly_results || [];
  const review = months.filter((m) => m.status !== "TIES");

  const diff = ys.total_difference !== undefined
    ? ys.total_difference
    : (rec.tieout && rec.tieout.closing_difference);
  const unrec = ys.total_unreconciled_variance;

  const unrecCls = unrec === undefined ? "" : (Number(unrec) === 0 ? "good" : "bad");

  const monthLinks = review.length ? `
    <div class="rc-months">
      ${review.slice(0, 12).map((m) => `
        <button class="mlink" data-month="${safe(m.period)}" type="button">
          <span class="ml-name">${safe(mName(m.period))}</span>
          <span class="ml-amt">${money(m.variance)}</span>
          <span class="tag ${LUXSTATUS.severityClass(m)}">${safe(LUXSTATUS.label(m.status))}</span>
        </button>`).join("")}
      ${review.length > 12
        ? `<p class="rc-l" style="padding:6px 10px">…and ${review.length - 12} more in the full report.</p>`
        : ""}
    </div>` : "";

  return `
  <div class="rescard">
    <div class="rc-head">
      <h3>Run #${safe(rec.run_id)} — ${safe(LUXSTATUS.runState(rec).headline)}</h3>
      <p>${months.length} month${months.length === 1 ? "" : "s"} processed${
        ys.period_from ? " · " + safe(ys.period_from) + " → " + safe(ys.period_to) : ""}</p>
    </div>
    <div class="rc-figs">
      ${figure(diff, "closing difference at year end · bank − cashbook", "money")}
      ${figure(unrec, "still unexplained · total across all months", "money", unrecCls)}
      ${figure(ys.months_needing_review, "months needing review", "count")}
    </div>
    ${monthLinks}
    <div class="rc-foot">
      <button class="btn sm" data-open-report type="button">Open the full report</button>
      <button class="btn sm" data-review-rulings type="button">Review the rulings</button>
      <button class="btn ghost sm" data-print-all type="button">Print report</button>
      ${STATE && STATE.report_ready
        ? `<a class="btn link sm" href="/download">Download Excel</a>` : ""}
    </div>
  </div>`;
}

/* ===========================================================================
   The workflow, driven from the conversation. Every call below is real.
   ======================================================================== */

async function runWorkflow() {
  if (busyRun) { sayAgent("<p>A run is already in progress — one at a time.</p>"); return; }

  const inp = (STATE && STATE.inputs) || {};
  if (!inp.statement_present || !inp.cashbook_present) {
    const missing = [
      !inp.statement_present ? "the bank statement" : null,
      !inp.cashbook_present ? "the cashbook (the office's own record of money in and out)" : null,
    ].filter(Boolean).join(" and ");
    sayAgent(`<p>I can't start yet — I'm missing ${missing}.</p>
      <p class="quiet">Use the <b>+</b> button below to attach the files. A PDF or
      spreadsheet bank statement and an .xlsx cashbook are the minimum; payroll
      and other support files are optional.</p>`);
    return;
  }

  /* Pre-flight gate: name-level data traps (duplicate same-month files,
     mislabelled months) block the run — an AI run must not reconcile against
     a folder that's known to be broken. Warnings don't block. */
  const pf = (inp.preflight) || { ok: true, flags: [] };
  const pfErrors = (pf.flags || []).filter((fl) => fl.severity === "error");
  if (pfErrors.length) {
    const items = pfErrors.slice(0, 4).map((fl) => `<li>${safe(fl.message)}</li>`).join("");
    const more = pfErrors.length > 4 ? `<li class="quiet">…and ${pfErrors.length - 4} more</li>` : "";
    sayAgent(`<p>I can't start yet — the data folder has ${pfErrors.length} problem${
        pfErrors.length === 1 ? "" : "s"} that would corrupt the run.</p>
      <ul>${items}${more}</ul>
      <p class="quiet">Remove, rename or pin the affected files (the badges on the
      chips show which), then try again.</p>`);
    return;
  }

  busyRun = true;
  setComposerBusy(true);
  try {
    /* ---- question 1: WHICH MONTHS — asked BEFORE the plan is drafted ------
       The period is a statement of intent, and the plan is written about it.
       Asked afterwards, the planner described the whole dataset and the human
       approved a plan for months they then narrowed — so the approved plan and
       the executed work disagreed. The calendar comes first; everything after
       it is scoped to the answer. */
    const span = await askPeriod();
    if (span === null) { sayAgent("<p>Cancelled — no reconciliation was run.</p>"); return; }

    /* ---- phase 1: the plan, scoped to the chosen period ---- */
    const p = makeSteps("Reading the records");
    const stopP = subscribeToRunProgress("plan", p.step);
    let plan;
    try {
      plan = await api("/api/plan", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ period_from: span.from, period_to: span.to }),
      });
    } catch {
      stopP(); p.finish("fail", "Could not reach the server");
      sayAgent("<p>The request failed — is the server still running?</p>");
      return;
    }
    stopP();
    if (!plan.ok) {
      p.finish("fail", "Planning refused");
      sayAgent(`<p>The planner refused: ${safe(plan.error || "no reason given")}</p>`);
      return;
    }
    p.finish("done", "Plan drafted");

    /* ---- question 2: approve the plan (a real backend gate) ---- */
    const approved = await planApprovalLoop(plan, span);
    if (!approved) {
      sayAgent(`<p>Stopped before reconciling. Nothing was run — say
        <b>reconcile</b> whenever you want to pick this back up.</p>`);
      return;
    }

    /* ---- phase 2: reconcile, as a BACKGROUND job -------------------------
       The run includes the AI engagement (15-60 min). Held open in one fetch
       it died with whatever gave up first — browser, proxy, wifi — so the
       POST only starts it and this loop polls the ticket. Closing the tab no
       longer kills the run; reopening resumes watching the same ticket. */
    const r = makeSteps("Reconciling books against bank");
    const stopR = subscribeToRunProgress("reconcile", r.step);
    let start;
    try {
      start = await api("/api/reconcile", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ period_from: span.from, period_to: span.to }),
      });
    } catch {
      stopR(); r.finish("fail", "Could not reach the server");
      sayAgent("<p>The reconcile request failed — is the server still running?</p>");
      return;
    }
    if (!start.ok) {
      stopR(); r.finish("fail", "Not started");
      sayAgent(`<p>${safe(start.error || "The run could not be started.")}</p>`);
      return;
    }

    sayAgent(`<p class="quiet">Running — the engine reconciles first, then the
      investigator explains what it finds. This can take a while; you can keep
      using the app, and the result will appear here.</p>`);

    let st = { state: "running" };
    while (st.state === "running") {
      await new Promise((ok) => setTimeout(ok, 5000));
      try {
        st = await (await fetch("/api/reconcile/status")).json();
      } catch { /* transient — keep polling, the run is server-side */ }
    }
    stopR();

    if (st.state !== "done") {
      r.finish("fail", st.state === "refused" ? "Refused" : "Failed");
      sayAgent(`<p>The reconciliation was ${st.state === "refused"
        ? "refused" : "not completed"}: ${safe(st.error || "no reason given")}</p>`);
      return;
    }
    r.finish("done", "Reconciled");

    await LUX().refresh();
    const out = (typeof STATE !== "undefined" && STATE && STATE.reconcile) || { ok: true };
    push("", resultCardHTML(out));
    sayAgent(`<p class="quiet">Every figure above is the engine's own — the
      itemised proof for each month is in its statement, which is the sheet that
      gets signed. <b>Review the rulings</b> below — nothing is settled until a
      person rules on each one.</p>`);
  } finally {
    busyRun = false;
    setComposerBusy(false);
    await refreshRuns();
  }
}

const ROLE_OPTIONS = [
  ["statement", "Bank statement"], ["cashbook", "Cashbook"],
  ["adhoc", "Support / payroll"], ["ignore", "Ignore this file"],
  ["", "Auto (guess by name)"],
];

/** The file-role table, shown inside the approval card.
 *  A misread role is the single most damaging input error — it silently
 *  reconciles against the wrong document — so it is answerable at the exact
 *  moment the plan asks about it. */
function roleCheckHTML() {
  // STATE is script-scoped in app.js, not global — read it through the export.
  const st = LUX().state;
  const files = (st && st.inputs && st.inputs.files) || [];
  if (!files.length) return "";
  const rows = files.map((f) => {
    const opts = ROLE_OPTIONS.map(([v, label]) =>
      `<option value="${v}"${(f.role || "") === v ? " selected" : ""}>${safe(label)}</option>`
    ).join("");
    return `<tr>
      <td class="rc-name" title="${safe(f.name)}">${safe(f.name)}</td>
      <td><select class="rc-sel" data-file="${safe(f.name)}">${opts}</select></td>
    </tr>`;
  }).join("");
  return `<details class="rolecheck">
    <summary>Check the file roles (${files.length}) — the plan asks you to confirm these</summary>
    <table class="rc-table"><tbody>${rows}</tbody></table>
    <p class="rc-note">Change one and I'll re-read that file on the next draft.</p>
  </details>`;
}

/* Role changes post to the same endpoint the manual list uses, so there is one
   source of truth for what a file is. */
document.addEventListener("change", async (e) => {
  const sel = e.target.closest(".rc-sel");
  if (!sel) return;
  const name = sel.dataset.file, role = sel.value;
  sel.disabled = true;
  try {
    await fetch("/api/role", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, role }),
    });
    await LUX().refresh();
    sayAgent(`<p>Noted — <b>${safe(name)}</b> is now
      <b>${safe((ROLE_OPTIONS.find((o) => o[0] === role) || ["", role])[1])}</b>.
      Reply <b>redraft</b> if you want the plan rebuilt with that in mind.</p>`);
  } catch {
    sayAgent("<p>Could not change that file's role — is the server still running?</p>");
  } finally {
    sel.disabled = false;
  }
});

/** Approve / revise / stop, looping while the human keeps asking for changes. */
async function planApprovalLoop(plan, span) {
  let current = plan;
  for (;;) {
    const ans = await askInline({
      title: "The plan is drafted — do you approve it?",
      // The plan always asks the human to confirm the file roles, so the roles
      // must be answerable HERE. Burying them in a collapsed panel asks a
      // question the interface will not let you answer.
      bodyHTML: `<p style="margin:0 0 10px">Nothing reconciles until you approve.
        Reply with a change and I'll redraft it.</p>
        <pre class="q-plan">${safe(current.text || "(no plan text)")}</pre>
        ${roleCheckHTML()}`,
      buttons: [
        { label: "Approve", kind: "", value: "approve" },
        { label: "Stop here", kind: "ghost", value: "stop" },
      ],
      answer: "Want changes? e.g. “focus on March; ignore bank fees”",
      focus: false,
    });

    if (ans.choice === "stop") return false;

    if (ans.choice === "approve") {
      const out = await api("/api/approve", { method: "POST" });
      if (!out.ok) {
        sayAgent(`<p>Approval failed: ${safe(out.error || "unknown error")}</p>`);
        return false;
      }
      sayAgent(`<p>Plan #${safe(out.plan_id)} approved.</p>`);
      await LUX().refresh();
      return true;
    }

    /* a free-text reply = revise the plan (real: POST /api/plan {feedback}) */
    const rv = makeSteps("Redrafting with your reply");
    const stop = subscribeToRunProgress("plan", rv.step);
    let redraft;
    try {
      redraft = await api("/api/plan", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ feedback: ans.text,
                              period_from: span && span.from,
                              period_to: span && span.to }),
      });
    } catch {
      stop(); rv.finish("fail", "Could not reach the server");
      return false;
    }
    stop();
    if (!redraft.ok) {
      rv.finish("fail", "Redraft refused");
      sayAgent(`<p>The redraft was refused: ${safe(redraft.error || "no reason given")}</p>`);
      return false;
    }
    rv.finish("done", `Plan #${redraft.plan_id} redrafted`);
    current = redraft;
    await LUX().refresh();
  }
}

/** Ask which months to reconcile, defaulting to the span actually in the data. */
async function askPeriod() {
  let span = { from: "", to: "" };
  try {
    const p = await (await fetch("/api/periods")).json();
    if (p.ok && p.from) span = { from: p.from, to: p.to };
  } catch { /* no span detected — the engine will use its full default */ }

  const known = span.from
    ? `The data covers <b>${safe(mName(span.from))}</b> to
       <b>${safe(mName(span.to))}</b>. The pickers start there — pick any month
       and year you like, they are not a limit.`
    : `I could not read a month range from the files, so I'll use the engine's
       full span unless you set one.`;

  // Native <input type="month"> hides the year behind a fiddly spinner and made
  // it feel like the year was locked. Plain month + year <select>s put the year
  // one obvious click away. The year range spans the detected data comfortably
  // and a few years either side, so any real period is selectable.
  const MONTHS = ["January", "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December"];
  const years = (() => {
    const now = new Date().getFullYear();
    const lo = Math.min(now - 3, span.from ? +span.from.slice(0, 4) - 1 : now - 3);
    const hi = Math.max(now + 1, span.to ? +span.to.slice(0, 4) + 1 : now + 1);
    const out = []; for (let y = hi; y >= lo; y--) out.push(y); return out;
  })();
  const monthOpts = (sel) => MONTHS.map((m, i) =>
    `<option value="${String(i + 1).padStart(2, "0")}"${
      sel === i + 1 ? " selected" : ""}>${m}</option>`).join("");
  const yearOpts = (sel) => years.map((y) =>
    `<option value="${y}"${sel === y ? " selected" : ""}>${y}</option>`).join("");
  const picker = (which, ym) => {
    const y = ym ? +ym.slice(0, 4) : years[Math.floor(years.length / 2)];
    const m = ym ? +ym.slice(5, 7) : 1;
    return `<span class="ymsel">
      <select data-${which}-m>${monthOpts(m)}</select>
      <select data-${which}-y>${yearOpts(y)}</select></span>`;
  };

  const fullLabel = span.from
    ? `Ignore the pickers — do all of ${safe(mName(span.from))} to ${safe(mName(span.to))}`
    : "Reconcile everything";

  const ans = await askInline({
    title: "Which months should I reconcile?",
    bodyHTML: `<p style="margin:0 0 10px">${known}</p>
      <div class="q-range">
        <label>From ${picker("from", span.from)}</label>
        <label>To ${picker("to", span.to)}</label>
      </div>`,
    buttons: [
      { label: "Reconcile the months above", kind: "", value: "range" },
      { label: fullLabel, kind: "ghost", value: "full" },
      { label: "Cancel", kind: "ghost", value: "cancel" },
    ],
    focus: false,
  });

  if (ans.choice === "cancel") return null;
  if (ans.choice === "full") return { from: span.from, to: span.to };

  const val = (w) => {
    const mo = q(`[data-${w}-m]`, ans.card), yr = q(`[data-${w}-y]`, ans.card);
    return (mo && yr) ? `${yr.value}-${mo.value}` : "";
  };
  const from = val("from") || span.from;
  const to = val("to") || span.to;
  if (from && to && from > to) {
    sayAgent("<p>The <b>From</b> month is after the <b>To</b> month — using the full span instead.</p>");
    return { from: span.from, to: span.to };
  }
  // Say so out loud when the chosen window reaches past the data. It is a legal
  // choice (those months simply come out empty), but a silent empty month looks
  // identical to a month that genuinely balanced to nothing.
  if (span.from && from && to && (from < span.from || to > span.to)) {
    sayAgent(`<p>Noted — <b>${safe(mName(from))}</b> to <b>${safe(mName(to))}</b>
      reaches outside the ${safe(mName(span.from))}–${safe(mName(span.to))} the
      files actually cover. I'll run it as asked; the months with no data will
      come back empty rather than balanced.</p>`);
  }
  return { from, to };
}

/* ===========================================================================
   Free-text questions → /api/ask (the checked accountant). Real.
   ======================================================================== */

async function askAccountant(question) {
  const p = makeSteps("Investigating with the checking tools");
  const stop = subscribeToRunProgress("reconcile", p.step);
  setComposerBusy(true);
  let out;
  try {
    out = await (await fetch("/api/ask", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question }),
    })).json();
  } catch {
    stop(); p.finish("fail", "Could not reach the server");
    sayAgent("<p>The request failed — is the server still running?</p>");
    setComposerBusy(false);
    return;
  }
  stop();
  setComposerBusy(false);

  if (!out.ok) {
    p.finish("fail", "No answer");
    sayAgent(`<p>${safe(out.error || "The accountant could not answer that.")}</p>`);
    return;
  }
  p.finish("done", "Answered");

  const badge = (out.unverified && out.unverified.length)
    ? `<span class="vbadge no">Careful — not tool-proven: ${safe(out.unverified.join(", "))}</span>`
    : `<span class="vbadge ok">Every figure checked by the code</span>`;
  const trail = (out.trail && out.trail.length)
    ? `<details class="trail"><summary>How it checked (${out.trail.length} tool calls)</summary>
       <div>${out.trail.map((t) => "· " + safe(t)).join("<br>")}</div></details>`
    : "";
  sayAgent(`<p>${safe(out.answer).replace(/\n{2,}/g, "</p><p>").replace(/\n/g, "<br>")}</p>
    ${badge}${trail}`);
}

/* ===========================================================================
   Intent routing. A small, explicit router — not a language model. If it is
   not clearly a workflow command, the question goes to the real /api/ask.
   ======================================================================== */

const RUN_RE = /\b(reconcile|reconciliation|run it|start the run|do the recon|balance the books)\b/i;
const REPORT_RE = /\b(show|open|see|view)\b.*\b(report|dashboard|results?)\b/i;

async function handleSend(text) {
  sayUser(text);

  if (REPORT_RE.test(text)) {
    if (STATE && STATE.reconcile && STATE.reconcile.ok) {
      sayAgent("<p>Opening the full report.</p>");
      LUX().gotoReport();
    } else {
      sayAgent(`<p>There is no completed run to show yet. Attach the documents
        and say <b>reconcile my account</b> and I'll produce one.</p>`);
    }
    return;
  }

  if (RUN_RE.test(text)) { await runWorkflow(); return; }

  await askAccountant(text);
}

/* ===========================================================================
   Run versions — immutable, like commits.
   ======================================================================== */

async function refreshRuns() {
  try {
    const out = await (await fetch("/api/runs")).json();
    RUNS = (out.runs || []).filter((r) => r.has_result);
  } catch { RUNS = []; }
  renderRuns();
}

function renderRuns() {
  const box = q("#runList");
  if (!box) return;
  if (!RUNS.length) {
    box.innerHTML = `<p class="empty-note">No completed runs yet.</p>`;
    return;
  }
  const currentId = STATE && STATE.reconcile ? String(STATE.reconcile.run_id) : null;
  box.innerHTML = RUNS.slice(0, 10).map((r) => {
    const isCur = String(r.id) === currentId;
    /* `status` and `label` come straight from the runs table — shown verbatim.
       Nothing is inferred about approval that the database did not record. */
    const marks = [
      isCur ? "current" : null,
      r.status ? String(r.status) : null,
      r.label ? String(r.label) : null,
    ].filter(Boolean).join(" · ");
    return `<button class="runrow" type="button" data-run="${safe(r.id)}"
              aria-current="${isCur}">
        <span class="rr-id">Run #${safe(r.id)}</span>
        <span class="rr-when">${safe(String(r.created_at || "").slice(0, 16))}</span>
        ${marks ? `<span class="rr-state">${safe(marks)}</span>` : ""}
      </button>`;
  }).join("");
}

async function openRun(id) {
  try {
    const out = await (await fetch("/api/runs/" + id)).json();
    if (out.ok === false) { LUX().toast(out.error, "bad"); return; }
    LUX().renderDash(out);
    LUX().gotoReport();
    LUX().toast(`Showing run #${id} from the archive.`);
  } catch { LUX().toast("Could not load that run.", "bad"); }
}

/* ---------------------------------------------------------------------------
   ▓▓▓ PLUG POINT — COMPARE RUNS ▓▓▓

   `oyorecon/rundiff.py` already computes `diff_runs(a, b)` and
   `agreement_report(a, b)`: where two runs disagree on an item's category, that
   disagreement is ranked by money and phrased as a question for the accountant.

   There is deliberately NO frontend for it yet, because there is no HTTP
   endpoint exposing it — rundiff is importable Python only. Wiring a fake one
   would be worse than leaving the gap visible.

   When a backend route exists (e.g. `GET /api/runs/{a}/diff/{b}` returning
   `agreement_report`), the view plugs in here: fetch it, then render each
   `questions[]` entry through `askInline()` — the affordance already exists and
   already handles accept / reject / free-text answers.
   ------------------------------------------------------------------------ */
function compareRuns(/* runA, runB */) {
  LUX().toast("Comparing runs needs a backend endpoint for rundiff.py — not built yet.");
}

/* ===========================================================================
   Whole-report printing.
   ======================================================================== */

function printWholeReport() {
  const rec = STATE && STATE.reconcile;
  if (!rec || !rec.ok) { LUX().toast("No completed run to print yet.", "bad"); return; }
  const months = rec.monthly_results || [];
  if (!months.length) { LUX().toast("This run has no monthly statements.", "bad"); return; }

  const ys = rec.year_summary || {};
  const rowOf = LUX().row;

  const cover = `
    <section class="pa-cover">
      <h1>Bank Reconciliation Report</h1>
      <p class="org">${safe((STATE && STATE.client_name) || "Bank Reconciliation")}</p>
      <p class="meta">${ys.period_from ? safe(ys.period_from) + " → " + safe(ys.period_to)
                                        : months.length + " months"}
        &nbsp;·&nbsp; Run #${safe(rec.run_id)}
        &nbsp;·&nbsp; ${months.length} monthly statement${months.length === 1 ? "" : "s"}</p>
      <div class="pa-rows">
        ${ys.total_difference !== undefined
          ? rowOf("Difference — bank less cashbook at close", ys.total_difference) : ""}
        ${ys.total_explained !== undefined
          ? rowOf("Explained by routine reconciling items", ys.total_explained) : ""}
        ${ys.total_unreconciled_variance !== undefined
          ? rowOf("Unreconciled variance", ys.total_unreconciled_variance, "subtotal") : ""}
      </div>
      <p class="meta" style="margin-top:18px">Months that tie:
        ${safe(String(ys.months_that_tie ?? "—"))} of ${safe(String(ys.total_months ?? months.length))}
        &nbsp;·&nbsp; needing review: ${safe(String(ys.months_needing_review ?? "—"))}</p>
    </section>`;

  /* Each month reuses the EXACT statement renderer, minus its screen nav —
     so the printed sheets are the same document as /month/:period. */
  const sheets = months.map((m) => LUX().statementHTML(m.period, false) || "").join("");

  const box = q("#printall");
  box.innerHTML = cover + sheets;
  /* A collapsed <details> is hidden by UA rules that print CSS cannot override,
     so every group is opened before the print box appears. */
  box.querySelectorAll("details").forEach((d) => { d.open = true; });

  document.body.classList.add("printing-all");
  const cleanup = () => {
    document.body.classList.remove("printing-all");
    box.innerHTML = "";
    window.removeEventListener("afterprint", cleanup);
  };
  window.addEventListener("afterprint", cleanup);
  window.print();
  /* Safari/Firefox fire afterprint reliably; this is the belt-and-braces path
     for browsers that do not. */
  setTimeout(() => { if (document.body.classList.contains("printing-all")) cleanup(); }, 2000);
}

/* ===========================================================================
   Composer
   ======================================================================== */

function setComposerBusy(on) {
  const send = q("#btnSend"), input = q("#convoInput");
  if (send) send.disabled = on;
  if (input) input.setAttribute("aria-busy", on ? "true" : "false");
}

function autoGrow(el) {
  el.style.height = "auto";
  el.style.height = Math.min(el.scrollHeight, 180) + "px";
}

/* ===========================================================================
   Boot
   ======================================================================== */

function build() {
  const host = q("#convo");
  if (!host) return;
  host.innerHTML = `
  <div class="convo">
    <div class="convo-scroll" id="convoScroll">
      <div class="convo-inner">
        <div class="convo-open" id="convoOpen">
          <h1>What are we reconciling?</h1>
          <p>Describe the account and attach the documents — the bank statement,
             the cashbook (the office's own record of money in and out), and any
             payroll or support schedules. I'll draft a plan, wait for your
             approval, then reconcile month by month and produce the statements
             that get signed.</p>
          <div class="starters">
            <button class="starter" type="button" data-fill="Reconcile the Running Cost Account for the full period in these files.">Reconcile my account</button>
            <button class="starter" type="button" data-fill="Where did the difference between the bank and the cashbook come from?">Where did the difference come from?</button>
            <button class="starter" type="button" data-fill="Was the payroll for each month actually paid from this account?">Was the payroll actually paid?</button>
          </div>
        </div>
        <div class="thread" id="convoThread"></div>
      </div>
    </div>

    <div class="composer-wrap">
      <form class="composer" id="composer">
        <div class="chips" id="composerChips"></div>
        <div class="composer-box">
          <button class="icon-btn" id="btnAttach" type="button"
                  aria-label="Attach documents"
                  title="Attach a bank statement, cashbook or payroll file">${ICON_PLUS}</button>
          <textarea id="convoInput" rows="1" autocomplete="off"
                    aria-label="Message Luxeron"
                    placeholder="Describe the account, or ask a question…"></textarea>
          <button class="icon-btn send" id="btnSend" type="submit"
                  aria-label="Send">${ICON_SEND}</button>
        </div>
        <p class="composer-note">
          <span>Every figure is computed exactly — the AI never invents a number.</span>
          <span class="k">Enter to send · Shift + Enter for a new line</span>
        </p>
      </form>
    </div>
  </div>`;

  const form = q("#composer"), input = q("#convoInput"), box = q(".composer-box");

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const t = input.value.trim();
    if (!t || q("#btnSend").disabled) return;
    input.value = ""; autoGrow(input);
    handleSend(t);
  });

  input.addEventListener("input", () => autoGrow(input));
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); form.requestSubmit(); }
  });

  /* attach: reuse the existing hidden file input so uploads take one path */
  const picker = q("#fileInput");
  q("#btnAttach").addEventListener("click", () => picker.click());

  /* drag files anywhere onto the composer */
  ["dragover", "dragenter"].forEach((ev) =>
    box.addEventListener(ev, (e) => { e.preventDefault(); box.classList.add("drag"); }));
  ["dragleave", "dragend"].forEach((ev) =>
    box.addEventListener(ev, () => box.classList.remove("drag")));
  box.addEventListener("drop", (e) => {
    e.preventDefault(); box.classList.remove("drag");
    uploadFiles(e.dataTransfer.files);
  });

  q("#composerChips").addEventListener("click", async (e) => {
    if (e.target.closest("[data-chips-toggle]")) {
      chipsExpanded = !chipsExpanded;
      renderChips();
      return;
    }
    const b = e.target.closest("[data-rm]");
    if (!b) return;
    const name = b.dataset.rm;
    if (!confirm(`Remove "${name}"?`)) return;
    try {
      const out = await (await fetch("/api/remove", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name }) })).json();
      if (!out.ok) LUX().toast(out.error, "bad");
    } catch { LUX().toast("Remove failed.", "bad"); }
    await LUX().refresh();
  });

  q("#convoScroll").addEventListener("click", (e) => {
    // A starter chip SENDS. Filling the box and waiting for a second Enter
    // reads as "nothing happened" — the chip looks like a button that did
    // nothing, which is exactly how this was first reported.
    const starter = e.target.closest("[data-fill]");
    if (starter) {
      input.value = starter.dataset.fill;
      autoGrow(input);
      if (!q("#btnSend").disabled) form.requestSubmit();
      else input.focus();          // a run is in flight; leave it queued
      return;
    }
    const m = e.target.closest("[data-month]");
    if (m) { LUX().gotoMonth(m.dataset.month); return; }
    if (e.target.closest("[data-open-report]")) { LUX().gotoReport(); return; }
    if (e.target.closest("[data-review-rulings]")) {
      // jump to the report, open the collapsed rulings card, and bring it
      // into view — the single most important next action after a run.
      LUX().gotoReport();
      setTimeout(() => {
        const card = document.querySelector("#reviewCard");
        if (!card) return;
        card.open = true;
        card.scrollIntoView({ behavior: "smooth", block: "start" });
      }, 80);
      return;
    }
    if (e.target.closest("[data-print-all]")) { printWholeReport(); return; }
  });

  /* left rail: run versions */
  const runBox = q("#runList");
  if (runBox) {
    runBox.addEventListener("click", (e) => {
      const b = e.target.closest("[data-run]");
      if (b) openRun(b.dataset.run);
    });
  }
  const nr = q("#btnNewRun");
  if (nr) nr.addEventListener("click", () => {
    LUX().gotoConvo();
    q("#convoInput").focus();
  });

  /* report view: back to the conversation + print everything */
  document.addEventListener("click", (e) => {
    if (e.target.closest("[data-back-convo]")) LUX().gotoConvo();
    if (e.target.closest("[data-print-report]")) printWholeReport();
  });

  refreshRuns();
}

/* app.js calls this after every /api/state refresh. */
function onState(state) {
  STATE = state;
  renderChips();
  renderRuns();
}

window.CHAT = { build, onState, refreshRuns, printWholeReport, compareRuns };

})();

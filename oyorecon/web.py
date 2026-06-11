"""A friendly local web screen over the reconciliation workflow.

One page, four steps, in plain language for someone who is NOT a programmer or
an accountant:
    1. Add files   — the bank statement (PDF), the books/cashbook (xlsx), support
    2. Build plan  — the AI looks for problems; the code checks every number
    3. Approve     — you read it and click Approve (nothing runs until you do)
    4. Reconcile   — compares books vs bank, shows the result, makes the Excel

Runs entirely on your machine (http://127.0.0.1:8000). Nothing is uploaded to
the internet. The browser is just a friendlier face for `oyorecon.service`.

Start it with:  python -m oyorecon.web
"""
from __future__ import annotations

import html
import json
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fastapi import FastAPI, Form, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from . import service
from .config import settings

app = FastAPI(title="OYO Recon")

# last results to show after a redirect (single local user, so module state is fine)
_LAST: dict = {"plan_text": None, "reconcile": None, "flash": None, "ask": None}


def _esc(x) -> str:
    return html.escape(str(x))


def _naira(s) -> str:
    """'30590523.20' -> '₦30,590,523.20' (handles negatives)."""
    try:
        d = Decimal(str(s))
    except (InvalidOperation, ValueError, TypeError):
        return _esc(s)
    sign = "−" if d < 0 else ""
    return f"{sign}₦{abs(d):,.2f}"


# the dashboard script: Chart.js (served locally — nothing goes online) over
# the reconcile result. __DATA__ is replaced with the run's JSON at render time.
_DASHBOARD_JS = """
<script src="/static/chart.js"></script>
<script>
const D = __DATA__;
const naira = v => '\\u20a6' + Number(v).toLocaleString('en-NG',
                   {minimumFractionDigits: 2, maximumFractionDigits: 2});
const short = v => {
  const a = Math.abs(v);
  if (a >= 1e9) return (v/1e9).toFixed(1) + 'B';
  if (a >= 1e6) return (v/1e6).toFixed(1) + 'M';
  if (a >= 1e3) return (v/1e3).toFixed(0) + 'K';
  return String(v);
};
const moneyTip = {callbacks: {label: c =>
  (c.dataset.label ? c.dataset.label + ': ' : '') + naira(c.parsed.y ?? c.parsed)}};
const moneyAxis = {ticks: {callback: v => short(v)}};
Chart.defaults.font.family = 'system-ui, Segoe UI, Arial, sans-serif';

const months = D.months || [];
if (months.length) {
  new Chart(document.getElementById('chartMonths'), {
    data: {labels: months.map(m => m.period), datasets: [
      {type: 'bar', label: 'Books moved', backgroundColor: '#2563eb',
       data: months.map(m => Number(m.books_net))},
      {type: 'bar', label: 'Bank moved', backgroundColor: '#1e3a8a',
       data: months.map(m => Number(m.bank_net))},
      {type: 'line', label: 'Gap', borderColor: '#b42318', tension: .3,
       backgroundColor: '#b42318', data: months.map(m => Number(m.difference))},
    ]},
    options: {plugins: {tooltip: moneyTip}, scales: {y: moneyAxis}}});

  new Chart(document.getElementById('chartGap'), {
    type: 'line',
    data: {labels: months.map(m => m.period), datasets: [
      {label: 'Running gap (books minus bank)', fill: true, tension: .25,
       borderColor: '#9a6700', backgroundColor: 'rgba(154,103,0,.15)',
       data: months.map(m => Number(m.running ?? 0))}]},
    options: {plugins: {tooltip: moneyTip}, scales: {y: moneyAxis}}});
}

const sal = D.salary || [];
if (sal.length) {
  const VC = {EXACT: '#1a7f37', INDIVIDUAL: '#2563eb',
              NEAR: '#9a6700', NOT_FOUND: '#b42318'};
  new Chart(document.getElementById('chartSalary'), {
    type: 'bar',
    data: {labels: sal.map(s => s.period), datasets: [
      {label: 'Payroll total', data: sal.map(s => Number(s.support_total)),
       backgroundColor: sal.map(s => VC[s.verdict] || '#57606a')}]},
    options: {plugins: {legend: {display: false}, tooltip: {callbacks: {
        label: c => naira(c.parsed.y) + ' \\u2014 ' + sal[c.dataIndex].verdict}}},
      scales: {y: moneyAxis}}});
}

const kinds = D.kinds || {};
if (Object.keys(kinds).length) {
  new Chart(document.getElementById('chartKinds'), {
    type: 'doughnut',
    data: {labels: Object.keys(kinds), datasets: [{
      data: Object.values(kinds),
      backgroundColor: ['#2563eb','#b42318','#9a6700','#1a7f37',
                        '#6b21a8','#0e7490','#57606a','#be185d']}]},
    options: {plugins: {legend: {position: 'right'}}}});
}
</script>
"""


# status -> (badge colour, plain-English meaning)
_STATUS = {
    "TIES": ("#1a7f37", "Books and bank match this month"),
    "REVIEW": ("#9a6700", "Books and bank differ — needs a human to explain"),
    "NO_BANK": ("#57606a", "No bank data this month"),
    "NO_CASHBOOK": ("#57606a", "No books data this month"),
}


def _tieout_verdict_html(t: dict) -> str:
    """The headline: the year-end gap in big naira, with the arithmetic proof."""
    if not t:
        return ""
    consistent = t["consistent"]
    proof = ("<span class='ok'>✓ Every naira of the gap is accounted for</span>"
             if consistent else
             "<span class='bad'>✗ The gap does not add up — investigate</span>")
    n_tie = sum(1 for m in t["months"] if m["status"] == "TIES")
    n_review = t["months_to_review"]
    return f"""
      <div class="verdict">
        <div class="big">
          <div>The books say the account moved differently from the bank by</div>
          <div class="bignum">{_naira(t['closing_difference'])}</div>
          <div class="muted">(difference between the books and the bank at year-end)</div>
        </div>
        <div class="proofline">{proof} &nbsp;·&nbsp;
           <b>{n_tie}</b> month(s) match, <b>{n_review}</b> need review</div>
      </div>"""


def _tieout_table_html(t: dict) -> str:
    """The month-by-month detail table behind the charts."""
    if not t:
        return ""
    rows = ""
    for m in t["months"]:
        colour, _meaning = _STATUS.get(m["status"], ("#57606a", ""))
        badge = (f"<span class='pill' style='background:{colour}'>"
                 f"{_esc(m['status'])}</span>")
        gap = m["difference"]
        gap_cls = "pos" if Decimal(gap) > 0 else ("neg" if Decimal(gap) < 0 else "")
        rows += (f"<tr><td>{_esc(m['period'])}</td>"
                 f"<td class='num'>{_naira(m['books_net'])}</td>"
                 f"<td class='num'>{_naira(m['bank_net'])}</td>"
                 f"<td class='num {gap_cls}'>{_naira(gap)}</td>"
                 f"<td>{badge}</td></tr>")
    return f"""
      <details><summary>Month-by-month numbers (the table behind the charts)</summary>
      <p class="explain">For each month: how much money moved according to
         the <b>books</b> (your cashbook) versus the <b>bank</b> (the statement),
         and the <b>gap</b> between them. A gap doesn't always mean a mistake — it
         can be timing (recorded one month, cleared the next), or the cashbook
         only covering part of the account. Anything amber is for a person to
         look at and explain.</p>
      <table class="grid">
        <tr><th>Month</th><th>Books moved</th><th>Bank moved</th>
            <th>Gap</th><th>Status</th></tr>
        {rows}
      </table></details>"""


def _page() -> str:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    if _LAST["reconcile"] is None:        # survive a restart: reload the last run
        cache = settings.output_dir / "_last_reconcile.json"
        if cache.exists():
            try:
                _LAST["reconcile"] = json.loads(cache.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001 — a stale cache must never break the page
                pass
    try:
        inputs = service.list_inputs()
    except Exception as e:  # noqa: BLE001 - show parse errors in the page, don't crash
        inputs = None
        _LAST["flash"] = f"Could not read inputs: {type(e).__name__}: {e}"

    status = service.plan_status()
    report = settings.output_dir / "oyo_reconciliation.xlsx"
    report_ready = report.exists()

    # ---- inputs summary (filenames only — no parsing here, must stay instant) ----
    if inputs:
        adhoc = "".join(f"<li>{_esc(Path(f).name)}</li>"
                        for f in inputs["adhoc_files"]) or "<li><i>none yet</i></li>"
        unknown = ("<p class='warn'>Files I didn't recognise (ignored): "
                   + ", ".join(_esc(Path(f).name) for f in inputs["unknown_files"])
                   + "</p>") if inputs["unknown_files"] else ""
        stmt = (_esc(Path(inputs['statement_file']).name)
                if inputs.get('statement_file') else "<i>none yet — add the PDF</i>")
        cb = (_esc(Path(inputs['cashbook_file']).name)
              if inputs.get('cashbook_file') else "<i>none yet — add the .xlsx</i>")
        inputs_html = f"""
          <ul class="filelist">
            <li>🏦 <b>Bank statement:</b> {stmt}</li>
            <li>📒 <b>Books / cashbook:</b> {cb}</li>
            <li>📑 <b>Support files</b> ({len(inputs['adhoc_files'])}):
                <ul>{adhoc}</ul></li>
          </ul>{unknown}"""
    else:
        inputs_html = "<p><i>No files read yet — add them below.</i></p>"

    # ---- step gating (so the order is obvious and you can't skip) ----
    have_inputs = bool(inputs and inputs.get("statement_present")
                       and inputs.get("cashbook_present"))
    plan_btn = "" if have_inputs else "disabled"
    approve_btn = "" if status["exists"] and not status["approved"] else "disabled"
    recon_btn = "" if status["approved"] else "disabled"

    if not status["exists"]:
        plan_state, plan_cls = "not built yet", "muted"
    elif status["approved"]:
        plan_state, plan_cls = "APPROVED ✓", "ok"
    else:
        plan_state, plan_cls = "built — waiting for your approval", "amber"

    def _done(ok):  # little step tick
        return "✓" if ok else "•"
    s1, s2, s3, s4 = (_done(have_inputs), _done(status["exists"]),
                      _done(status["approved"]), _done(report_ready))

    flash = (f"<div class='flash'>{_esc(_LAST['flash'])}</div>"
             if _LAST["flash"] else "")
    _LAST["flash"] = None

    plan_block = (f"<details open><summary>Read the draft plan</summary>"
                  f"<pre>{_esc(_LAST['plan_text'])}</pre></details>"
                  if _LAST["plan_text"] else "")

    recon_block = ""
    if _LAST["reconcile"]:
        r = _LAST["reconcile"]
        if r.get("ok"):
            t0 = r.get("tieout") or {}
            verdict = _tieout_verdict_html(t0)
            table = _tieout_table_html(t0)
            sal = "".join(f"<li>{_esc(s)}</li>" for s in r["salary_lines"]) \
                or "<li><i>no salary support files matched a month</i></li>"
            top = "".join(
                f"<tr><td class='num'>{e['risk']}</td><td>{_esc(e['kind'])}</td>"
                f"<td>{_esc(e['detail'])}</td></tr>" for e in r["top"])
            dl = ("<a class='btn big-btn' href='/download'>⬇ Download the full Excel report</a>"
                  if report_ready else "")

            # ---- KPI cards ----
            n_tie = sum(1 for m in t0.get("months", []) if m["status"] == "TIES")
            n_review = t0.get("months_to_review", 0)
            sal_months = r.get("salary_months", [])
            n_exact = sum(1 for s in sal_months if s["verdict"] == "EXACT")
            kpis = f"""
              <div class="kpis">
                <div class="kpi"><div class="v">{_naira(t0.get('closing_difference', 0))}</div>
                  <div class="l">year-end gap, books vs bank</div></div>
                <div class="kpi"><div class="v">{n_tie} / {n_tie + n_review}</div>
                  <div class="l">months that tie exactly</div></div>
                <div class="kpi"><div class="v">{n_exact} of {len(sal_months) or '—'}</div>
                  <div class="l">payrolls found exactly in the bank</div></div>
                <div class="kpi"><div class="v">{r.get('exceptions', 0)}</div>
                  <div class="l">items flagged for review</div></div>
                <div class="kpi"><div class="v">{r.get('matches', 0)}</div>
                  <div class="l">lines matched book-to-bank</div></div>
              </div>"""

            # ---- charts (data injected into the local Chart.js script) ----
            dash = json.dumps({"months": t0.get("months", []),
                               "salary": sal_months,
                               "kinds": r.get("exceptions_by_kind", {})},
                              default=str)
            charts = f"""
              <div class="charts">
                <div class="chartcard span2">
                  <h4>Books vs bank — how much moved each month</h4>
                  <canvas id="chartMonths" height="110"></canvas></div>
                <div class="chartcard">
                  <h4>The gap, growing over the year</h4>
                  <canvas id="chartGap" height="170"></canvas></div>
                <div class="chartcard">
                  <h4>What was flagged, by type</h4>
                  <canvas id="chartKinds" height="170"></canvas></div>
                <div class="chartcard span2">
                  <h4>Payroll vs bank — green found exactly, red not found</h4>
                  <canvas id="chartSalary" height="110"></canvas></div>
              </div>
              {_DASHBOARD_JS.replace("__DATA__", dash)}"""

            recon_block = f"""
              <h3>Result (run #{r['run_id']})</h3>
              {verdict}
              {kpis}
              {charts}
              {table}
              <h4>Salary check</h4>
              <p class="explain">Did each month's staff payroll match a single
                 bulk transfer in the bank? (January matched to the kobo; later
                 months were likely paid in several transfers.)</p>
              <ul>{sal}</ul>
              <h4>Top things for a human to review</h4>
              <p class="explain">The system flagged these (reversals, big
                 payments not in the books). It does <b>not</b> fix them — a
                 person checks each.</p>
              <table class="grid"><tr><th>Risk</th><th>Type</th><th>Detail</th></tr>
                {top}</table>
              <p class="downloadrow">{dl}</p>"""
        else:
            recon_block = f"<div class='warn'>{_esc(r['error'])}</div>"

    # ---- the "ask the accountant" answer card ----
    ask_block = ""
    if _LAST["ask"]:
        a = _LAST["ask"]
        rep = a["rep"]
        if rep.error:
            body = f"<div class='warn'>{_esc(rep.error)}</div>"
        else:
            caution = ""
            if rep.unverified_summary_figures:
                caution = ("<p class='warn'>⚠ Careful — these figures in the "
                           "answer were <b>not</b> produced by the checking "
                           "code: "
                           + _esc(", ".join(rep.unverified_summary_figures))
                           + "</p>")
            trail = "".join(f"<li>{_esc(t['tool'])}</li>" for t in rep.tool_log)
            body = (f"<p class='explain'><b>Answer:</b> {_esc(rep.summary)}</p>"
                    f"{caution}"
                    f"<details><summary>How it checked "
                    f"({len(rep.tool_log)} tool calls)</summary>"
                    f"<ul>{trail}</ul></details>")
        ask_block = f"<h4>Q: {_esc(a['question'])}</h4>{body}"

    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>OYO Recon</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><text y='.9em' font-size='90'>🧾</text></svg>">
<style>
  :root {{ --blue:#2563eb; --ink:#1a1a1a; --line:#e3e6ea; --bg:#f4f6f9; }}
  * {{ box-sizing: border-box; }}
  body {{ font-family: system-ui, -apple-system, Segoe UI, Arial, sans-serif;
         max-width: 920px; margin: 0 auto; padding: 0 16px 64px; color: var(--ink);
         background: var(--bg); }}
  header.top {{ background: linear-gradient(120deg,#1e3a8a,#2563eb); color:#fff;
        margin: 0 -16px 20px; padding: 26px 24px; border-radius: 0 0 16px 16px; }}
  header.top h1 {{ margin:0; font-size: 26px; }}
  header.top p {{ margin:6px 0 0; opacity:.92; }}
  .card {{ background:#fff; border:1px solid var(--line); border-radius:14px;
           padding: 18px 22px; margin: 16px 0; box-shadow: 0 1px 3px rgba(0,0,0,.04); }}
  .step {{ display:inline-flex; align-items:center; gap:8px; font-size:13px;
           color:#fff; background:var(--blue); border-radius:20px;
           padding:3px 12px; font-weight:600; }}
  .tick {{ display:inline-block; width:20px; height:20px; border-radius:50%;
           background:#1a7f37; color:#fff; text-align:center; line-height:20px;
           font-size:12px; margin-right:6px; }}
  h2 {{ font-size:18px; margin:10px 0 6px; }}
  h3 {{ font-size:20px; margin:22px 0 6px; }}
  h4 {{ font-size:15px; margin:20px 0 4px; color:#374151; }}
  .btn {{ display:inline-block; background:var(--blue); color:#fff; border:0;
          padding:11px 18px; border-radius:9px; font-size:15px; cursor:pointer;
          text-decoration:none; font-weight:600; }}
  .btn[disabled] {{ background:#b9bfc7; cursor:not-allowed; }}
  .big-btn {{ font-size:16px; padding:13px 22px; }}
  .muted {{ color:#6b7280; }} .ok {{ color:#1a7f37; font-weight:700; }}
  .amber {{ color:#9a6700; font-weight:700; }} .bad {{ color:#b42318; font-weight:700; }}
  .warn {{ background:#fff4e5; border:1px solid #ffd9a8; padding:12px;
           border-radius:10px; }}
  .flash {{ background:#e7f3ff; border:1px solid #b6dbff; padding:12px;
            border-radius:10px; margin:8px 0; }}
  .filelist {{ list-style:none; padding-left:0; }} .filelist > li {{ margin:6px 0; }}
  .filelist ul {{ margin:4px 0; }}
  pre {{ background:#0d1117; color:#d1d9e0; padding:14px; border-radius:10px;
         overflow:auto; max-height:380px; font-size:12px; line-height:1.45; }}
  details summary {{ cursor:pointer; font-weight:600; color:var(--blue); margin:8px 0; }}
  .explain {{ color:#4b5563; font-size:14px; background:#f8fafc;
              border-left:3px solid var(--blue); padding:8px 12px; border-radius:6px; }}
  table.grid {{ border-collapse:collapse; width:100%; font-size:14px; margin-top:8px; }}
  table.grid th {{ background:#eef2f7; text-align:left; }}
  table.grid td, table.grid th {{ border:1px solid var(--line); padding:7px 10px; }}
  td.num {{ text-align:right; font-variant-numeric: tabular-nums; white-space:nowrap; }}
  td.pos {{ color:#1a7f37; }} td.neg {{ color:#b42318; }}
  .pill {{ color:#fff; border-radius:20px; padding:2px 10px; font-size:12px;
           font-weight:600; }}
  .verdict {{ background:#f0f7ff; border:1px solid #cfe3ff; border-radius:12px;
              padding:18px 20px; text-align:center; }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr));
           gap:12px; margin:14px 0; }}
  .kpi {{ background:#fff; border:1px solid var(--line); border-radius:12px;
          padding:14px 10px; text-align:center;
          box-shadow:0 1px 3px rgba(0,0,0,.04); }}
  .kpi .v {{ font-size:21px; font-weight:800; color:#1e3a8a;
             font-variant-numeric:tabular-nums; }}
  .kpi .l {{ font-size:12px; color:#6b7280; margin-top:4px; }}
  .charts {{ display:grid; grid-template-columns:1fr 1fr; gap:14px; margin:14px 0; }}
  .chartcard {{ background:#fff; border:1px solid var(--line); border-radius:12px;
                padding:12px 14px; }}
  .chartcard h4 {{ margin:2px 0 8px; }}
  .span2 {{ grid-column:1 / -1; }}
  @media (max-width:720px) {{ .charts {{ grid-template-columns:1fr; }} }}
  .verdict .bignum {{ font-size:34px; font-weight:800; color:#1e3a8a; margin:4px 0; }}
  .proofline {{ margin-top:10px; font-size:14px; }}
  .downloadrow {{ margin-top:18px; }}
</style></head><body>
<header class="top">
  <h1>OYO Recon</h1>
  <p>Checks your office books against the bank statement. Runs only on this
     computer — your files never go online.</p>
</header>
{flash}

<div class="card">
  <span class="step"><span class="tick">{s1}</span> Step 1</span>
  <h2>Add your files</h2>
  {inputs_html}
  <form action="/upload" method="post" enctype="multipart/form-data">
    <p class="muted">Pick the bank statement (PDF), the cashbook (.xlsx), and any
       support files. You can select several at once.</p>
    <input type="file" name="files" multiple>
    <button class="btn" type="submit">Upload files</button>
  </form>
</div>

<div class="card">
  <span class="step"><span class="tick">{s2}</span> Step 2</span>
  <h2>Build the plan</h2>
  <p>The AI looks for problems in the data; the code then checks every number it
     reports. Status: <span class="{plan_cls}">{plan_state}</span>.</p>
  <form action="/plan" method="post">
    <button class="btn" type="submit" {plan_btn}>Build / rebuild plan</button>
  </form>
  {plan_block}
</div>

<div class="card">
  <span class="step"><span class="tick">{s3}</span> Step 3</span>
  <h2>Approve it (your decision)</h2>
  <p>Nothing is reconciled until you approve. Read the plan above first, then
     approve to unlock the next step.</p>
  <form action="/approve" method="post">
    <button class="btn" type="submit" {approve_btn}>Approve plan</button>
  </form>
</div>

<div class="card">
  <span class="step"><span class="tick">{s4}</span> Step 4</span>
  <h2>Reconcile</h2>
  <p>Compares the books against the bank, flags what to review, and builds the
     Excel report.</p>
  <form action="/reconcile" method="post">
    <button class="btn big-btn" type="submit" {recon_btn}>Run reconciliation</button>
  </form>
  {recon_block}
</div>

<div class="card">
  <h2>💬 Ask the accountant</h2>
  <p class="muted">Ask anything about the records — e.g. “where did the gap
     come from?” or “was the March payroll actually paid?”. The AI investigates
     with the same code-checked tools before answering, and any figure it
     can't prove is flagged. <b>This can take a minute or two — leave the page
     to load.</b></p>
  <form action="/ask" method="post">
    <input type="text" name="question" required placeholder="Type your question…"
           style="width:68%;padding:11px;border:1px solid var(--line);
                  border-radius:9px;font-size:15px">
    <button class="btn" type="submit">Ask</button>
  </form>
  {ask_block}
</div>
</body></html>"""


@app.get("/", response_class=HTMLResponse)
def home() -> str:
    return _page()


@app.post("/upload")
async def upload(files: list[UploadFile]):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    saved = 0
    for f in files:
        if not f.filename:
            continue
        dest = settings.data_dir / Path(f.filename).name   # strip any path
        dest.write_bytes(await f.read())
        saved += 1
    _LAST["flash"] = f"Uploaded {saved} file(s)."
    return RedirectResponse("/", status_code=303)


@app.post("/plan")
def plan():
    try:
        out = service.make_plan(with_ai=True)
        _LAST["plan_text"] = out["text"]
        _LAST["flash"] = f"Plan #{out['plan_id']} built. Read it, then approve."
    except Exception as e:  # noqa: BLE001
        _LAST["flash"] = f"Plan failed: {type(e).__name__}: {e}"
    return RedirectResponse("/", status_code=303)


@app.post("/approve")
def approve():
    out = service.approve_plan()
    _LAST["flash"] = (f"Plan #{out['plan_id']} approved — you can reconcile now."
                      if out["approved"] else "No plan to approve — build one first.")
    return RedirectResponse("/", status_code=303)


@app.post("/reconcile")
def reconcile():
    out = service.run_reconcile()
    _LAST["reconcile"] = out
    if out.get("ok"):
        cache = settings.output_dir / "_last_reconcile.json"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(out, default=str), encoding="utf-8")
    _LAST["flash"] = ("Reconciliation complete — see the result below." if out.get("ok")
                      else "Reconciliation refused.")
    return RedirectResponse("/", status_code=303)


@app.post("/ask")
def ask(question: str = Form(...)):
    """One investigated answer. Synchronous on purpose — single local user;
    the accountant may take a minute while it works the tools."""
    from .accountant import run_accountant
    rep = run_accountant(question=question)
    _LAST["ask"] = {"question": question, "rep": rep}
    _LAST["flash"] = ("The accountant answered — see the bottom card."
                      if not rep.error else
                      f"The accountant hit a problem: {rep.error}")
    return RedirectResponse("/", status_code=303)


@app.get("/static/chart.js")
def chartjs():
    """Chart.js served from disk — the dashboard works with no internet."""
    return FileResponse(str(Path(__file__).parent / "static" / "chart.umd.min.js"),
                        media_type="application/javascript")


@app.get("/download")
def download():
    report = settings.output_dir / "oyo_reconciliation.xlsx"
    if not report.exists():
        return RedirectResponse("/", status_code=303)
    return FileResponse(str(report),
                        media_type="application/vnd.openxmlformats-"
                        "officedocument.spreadsheetml.sheet",
                        filename="oyo_reconciliation.xlsx")


def main() -> None:
    import uvicorn
    try:                                  # Windows console is cp1252 by default
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    print("OYO Recon screen -> open http://127.0.0.1:8000 in your browser")
    print("(leave this window open; press Ctrl+C to stop)")
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")


if __name__ == "__main__":
    main()

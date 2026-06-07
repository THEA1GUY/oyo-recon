"""A small local web screen over the reconciliation workflow.

One page, four steps, in order:
    1. Upload   — drop the bank statement (PDF), cashbook (xlsx), support files
    2. Plan     — build the draft plan (AI finds discrepancies, code verifies)
    3. Approve  — a human reads the plan and clicks Approve (the HITL gate)
    4. Reconcile — runs only after approval; produces the Excel + a summary

Runs entirely on your machine (http://127.0.0.1:8000). Nothing is uploaded to
the internet. The browser is just a friendlier front for `oyorecon.service`.

Start it with:  python -m oyorecon.web
"""
from __future__ import annotations

import html
from pathlib import Path

from fastapi import FastAPI, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from . import service
from .config import settings

app = FastAPI(title="OYO Recon")

# last results to show after a redirect (single local user, so module state is fine)
_LAST: dict = {"plan_text": None, "reconcile": None, "flash": None}


def _esc(x) -> str:
    return html.escape(str(x))


def _page() -> str:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    try:
        inputs = service.list_inputs()
    except Exception as e:  # noqa: BLE001 - show parse errors in the page, don't crash
        inputs = None
        _LAST["flash"] = f"Could not read inputs: {type(e).__name__}: {e}"

    status = service.plan_status()
    report = settings.output_dir / "oyo_reconciliation.xlsx"
    report_ready = report.exists()

    # ---- inputs summary ----
    if inputs:
        adhoc = "".join(f"<li>{_esc(Path(f).name)}</li>" for f in inputs["adhoc_files"])
        unknown = ("<p class='warn'>Unrecognised files: "
                   + ", ".join(_esc(Path(f).name) for f in inputs["unknown_files"])
                   + "</p>") if inputs["unknown_files"] else ""
        inputs_html = f"""
          <ul>
            <li><b>Bank statement:</b> {_esc(Path(inputs['statement_file']).name)
                if inputs['statement_file'] else '<i>none yet</i>'}
                ({inputs['statement_lines']} lines)</li>
            <li><b>Cashbook:</b> {inputs['cashbook_entries']} entries</li>
            <li><b>Support files:</b> {inputs['adhoc_tables']} tables<ul>{adhoc}</ul></li>
          </ul>{unknown}"""
    else:
        inputs_html = "<p><i>No inputs read yet — upload files below.</i></p>"

    # ---- step states (gate the buttons so the order is obvious) ----
    have_inputs = bool(inputs and inputs["statement_lines"])
    plan_btn = "" if have_inputs else "disabled"
    approve_btn = "" if status["exists"] and not status["approved"] else "disabled"
    recon_btn = "" if status["approved"] else "disabled"

    plan_state = ("not built yet" if not status["exists"]
                  else ("APPROVED ✓" if status["approved"]
                        else "built — awaiting your approval"))

    flash = (f"<div class='flash'>{_esc(_LAST['flash'])}</div>"
             if _LAST["flash"] else "")
    _LAST["flash"] = None

    plan_block = (f"<h3>Draft plan (read this, then approve)</h3>"
                  f"<pre>{_esc(_LAST['plan_text'])}</pre>"
                  if _LAST["plan_text"] else "")

    recon_block = ""
    if _LAST["reconcile"]:
        r = _LAST["reconcile"]
        if r.get("ok"):
            sal = "".join(f"<li>{_esc(s)}</li>" for s in r["salary_lines"])
            top = "".join(
                f"<tr><td>{e['risk']}</td><td>{_esc(e['kind'])}</td>"
                f"<td>{_esc(e['detail'])}</td></tr>" for e in r["top"])
            dl = ("<p><a class='btn' href='/download'>⬇ Download the Excel report</a></p>"
                  if report_ready else "")
            recon_block = f"""
              <h3>Reconciliation result (run #{r['run_id']})</h3>
              <ul>
                <li>Partition holds (every line accounted for): <b>{r['partition_holds']}</b></li>
                <li>Matches: <b>{r['matches']}</b> &nbsp; Exceptions: <b>{r['exceptions']}</b></li>
              </ul>
              <p><b>Salary tie-out:</b></p><ul>{sal}</ul>
              {dl}
              <h4>Top things to review</h4>
              <table><tr><th>Risk</th><th>Kind</th><th>Detail</th></tr>{top}</table>"""
        else:
            recon_block = f"<div class='warn'>{_esc(r['error'])}</div>"

    return f"""<!doctype html><html><head><meta charset="utf-8">
<title>OYO Recon</title>
<style>
  body {{ font-family: system-ui, Arial, sans-serif; max-width: 880px;
         margin: 24px auto; padding: 0 16px; color: #1a1a1a; }}
  h1 {{ margin-bottom: 0; }}
  .sub {{ color: #666; margin-top: 4px; }}
  .card {{ border: 1px solid #ddd; border-radius: 10px; padding: 16px 20px;
           margin: 16px 0; }}
  .step {{ font-size: 13px; color: #fff; background:#2563eb; border-radius: 12px;
           padding: 2px 10px; }}
  .btn {{ display:inline-block; background:#2563eb; color:#fff; border:0;
          padding:10px 16px; border-radius:8px; font-size:15px; cursor:pointer;
          text-decoration:none; }}
  .btn[disabled] {{ background:#aaa; cursor:not-allowed; }}
  pre {{ background:#f6f8fa; padding:12px; border-radius:8px; overflow:auto;
         max-height:360px; font-size:12px; }}
  table {{ border-collapse: collapse; width:100%; font-size: 13px; }}
  td,th {{ border:1px solid #e2e2e2; padding:6px 8px; text-align:left; }}
  .warn {{ background:#fff4e5; border:1px solid #ffd9a8; padding:10px;
           border-radius:8px; }}
  .flash {{ background:#e7f5ff; border:1px solid #a5d8ff; padding:10px;
            border-radius:8px; margin:10px 0; }}
</style></head><body>
<h1>OYO Recon</h1>
<p class="sub">Bank reconciliation — runs on your computer only. Files never leave this machine.</p>
{flash}

<div class="card">
  <span class="step">Step 1</span> <b>Files in the data folder</b>
  {inputs_html}
  <form action="/upload" method="post" enctype="multipart/form-data">
    <p>Add files (statement PDF, cashbook .xlsx, support .xlsx — pick several):</p>
    <input type="file" name="files" multiple>
    <button class="btn" type="submit">Upload</button>
  </form>
</div>

<div class="card">
  <span class="step">Step 2</span> <b>Build the plan</b>
  <p>The AI looks for discrepancies; the code verifies every number. Plan status:
     <b>{plan_state}</b>.</p>
  <form action="/plan" method="post">
    <button class="btn" type="submit" {plan_btn}>Build / rebuild plan</button>
  </form>
  {plan_block}
</div>

<div class="card">
  <span class="step">Step 3</span> <b>Approve (your decision)</b>
  <p>Nothing reconciles until you approve. Read the plan above first.</p>
  <form action="/approve" method="post">
    <button class="btn" type="submit" {approve_btn}>Approve plan</button>
  </form>
</div>

<div class="card">
  <span class="step">Step 4</span> <b>Reconcile</b>
  <p>Runs the full match + checks and writes the Excel report.</p>
  <form action="/reconcile" method="post">
    <button class="btn" type="submit" {recon_btn}>Run reconciliation</button>
  </form>
  {recon_block}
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
        _LAST["flash"] = f"Plan #{out['plan_id']} built (not approved yet)."
    except Exception as e:  # noqa: BLE001
        _LAST["flash"] = f"Plan failed: {type(e).__name__}: {e}"
    return RedirectResponse("/", status_code=303)


@app.post("/approve")
def approve():
    out = service.approve_plan()
    _LAST["flash"] = (f"Plan #{out['plan_id']} approved."
                      if out["approved"] else "No plan to approve — build one first.")
    return RedirectResponse("/", status_code=303)


@app.post("/reconcile")
def reconcile():
    out = service.run_reconcile()
    _LAST["reconcile"] = out
    _LAST["flash"] = ("Reconciliation complete." if out.get("ok")
                      else "Reconciliation refused.")
    return RedirectResponse("/", status_code=303)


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
    print("OYO Recon screen → open http://127.0.0.1:8000 in your browser")
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")


if __name__ == "__main__":
    main()

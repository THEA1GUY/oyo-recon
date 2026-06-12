"""The local web app over the reconciliation workflow.

The browser side is a real single-page app (oyorecon/static/) — fintech-style
dashboard, charts, skeleton loaders — talking to the small JSON API below.
The API is a thin skin over `oyorecon.service` and `oyorecon.accountant`:
no maths happens here.

Runs entirely on your machine (http://127.0.0.1:8000). Nothing is uploaded to
the internet — even Chart.js is served from disk.

Start it with:  python -m oyorecon.web
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi import Body, FastAPI, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from . import service
from .config import settings

app = FastAPI(title="OYO Recon")

_STATIC = Path(__file__).parent / "static"
# only these files are ever served — no path tricks
_STATIC_FILES = {
    "app.css": "text/css",
    "app.js": "application/javascript",
    "chart.js": "application/javascript",
}


def _reconcile_cache() -> Path:
    return settings.output_dir / "_last_reconcile.json"


def _plan_text_cache() -> Path:
    return settings.output_dir / "_last_plan.txt"


@app.get("/", response_class=HTMLResponse)
def home() -> str:
    return (_STATIC / "index.html").read_text(encoding="utf-8")


@app.get("/static/{name}")
def static_file(name: str):
    media = _STATIC_FILES.get(name)
    if media is None:
        return RedirectResponse("/", status_code=303)
    path = _STATIC / ("chart.umd.min.js" if name == "chart.js" else name)
    return FileResponse(str(path), media_type=media)


# ---- the JSON API the app talks to ------------------------------------------

@app.get("/api/state")
def api_state() -> dict:
    """Everything the screen needs to draw itself, in one call."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    error = None
    try:
        inputs = service.list_inputs()
    except Exception as e:  # noqa: BLE001 — show the problem on screen, don't 500
        inputs, error = None, f"Could not read inputs: {type(e).__name__}: {e}"

    plan = service.plan_status()
    if _plan_text_cache().exists():
        plan["text"] = _plan_text_cache().read_text(encoding="utf-8")
    else:
        plan["text"] = None

    reconcile = None
    if _reconcile_cache().exists():
        try:
            reconcile = json.loads(_reconcile_cache().read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — a stale cache must never break the page
            reconcile = None

    return {
        "inputs": inputs,
        "plan": plan,
        "reconcile": reconcile,
        "report_ready": (settings.output_dir / "oyo_reconciliation.xlsx").exists(),
        "error": error,
    }


@app.post("/api/upload")
async def api_upload(files: list[UploadFile]) -> dict:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    saved = 0
    for f in files:
        if not f.filename:
            continue
        dest = settings.data_dir / Path(f.filename).name   # strip any path
        dest.write_bytes(await f.read())
        saved += 1
    return {"ok": True, "saved": saved}


@app.post("/api/remove")
def api_remove(payload: dict = Body(...)) -> dict:
    """Delete an input file from the data folder. Only bare file names inside
    the data folder are accepted — no paths, nothing outside it."""
    name = Path(str(payload.get("name", ""))).name     # strip any path tricks
    if not name:
        return {"ok": False, "error": "No file named."}
    src = settings.data_dir / name
    if not src.is_file():
        return {"ok": False, "error": f"'{name}' is not in the data folder."}
    src.unlink()
    return {"ok": True, "removed": name}


@app.post("/api/plan")
def api_plan(payload: dict = Body(default={})) -> dict:
    """Build (or rebuild) the draft plan. `feedback` in the body is the
    human's reply to the previous draft — their instruction is applied."""
    feedback = str(payload.get("feedback", "")).strip() or None
    try:
        out = service.make_plan(with_ai=True, feedback=feedback)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"Plan failed: {type(e).__name__}: {e}"}
    _plan_text_cache().parent.mkdir(parents=True, exist_ok=True)
    _plan_text_cache().write_text(out["text"], encoding="utf-8")
    return {"ok": True, "plan_id": out["plan_id"], "text": out["text"]}


@app.post("/api/approve")
def api_approve() -> dict:
    out = service.approve_plan()
    return {"ok": out["approved"], "plan_id": out["plan_id"],
            "error": None if out["approved"] else "No plan to approve — build one first."}


@app.post("/api/reconcile")
def api_reconcile() -> dict:
    try:
        out = service.run_reconcile()
    except Exception as e:  # noqa: BLE001 — a bad input file must not 500 the app
        return {"ok": False, "error": f"Reconcile failed: {type(e).__name__}: {e}"}
    if out.get("ok"):
        _reconcile_cache().parent.mkdir(parents=True, exist_ok=True)
        _reconcile_cache().write_text(json.dumps(out, default=str),
                                      encoding="utf-8")
    return out


@app.get("/api/runs")
def api_runs() -> dict:
    """Past runs, newest first — the archive."""
    return {"runs": service.list_runs()}


@app.get("/api/runs/{run_id}")
def api_run(run_id: int) -> dict:
    out = service.get_run_result(run_id)
    if out is None:
        return {"ok": False, "error": f"Run #{run_id} has no stored result."}
    return out


@app.post("/api/ask")
def api_ask(payload: dict = Body(...)) -> dict:
    """One investigated answer. Synchronous on purpose — single local user;
    the accountant may take a minute while it works the tools."""
    from .accountant import run_accountant
    question = str(payload.get("question", "")).strip()
    if not question:
        return {"ok": False, "error": "Type a question first."}
    rep = run_accountant(question=question)
    return {
        "ok": not rep.error,
        "error": rep.error,
        "question": question,
        "verdict": rep.verdict,
        "answer": rep.summary,
        "unverified": rep.unverified_summary_figures,
        "trail": [t["tool"] for t in rep.tool_log],
        "findings": [{"severity": f.severity, "title": f.title,
                      "detail": f.detail, "grounded": f.grounded}
                     for f in rep.findings],
    }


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

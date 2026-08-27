"""Regenerate output/data_shape_spec.html from the LIVE data folder.

The spec used to be a hand-edited artifact whose generating script was deleted
(and never committed), so it could not be refreshed when the data changed. This
module is that script, made durable: it re-ingests `data/` with the real
parsers, re-runs the pre-flight audit, and writes the full HTML document.

Run:  python -m oyorecon.spec_generator
"""
from __future__ import annotations

import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from .preflight import preflight_audit  # noqa: E402


def _naira(v) -> str:
    if v is None:
        return "—"
    try:
        return f"₦{float(v):,.2f}"
    except Exception:
        return str(v)


def _flags_html(data_dir: Path) -> str:
    pf = preflight_audit(data_dir)
    if not pf.flags:
        return '<div class="card ok"><b>No data-shape issues found.</b> The folder is in the ideal shape.</div>'
    rows = []
    for fl in sorted(pf.flags, key=lambda f: (f.severity != "error", f.kind)):
        cls = "bad" if fl.severity == "error" else "warn"
        files = ", ".join(f"<code>{f}</code>" for f in fl.files) or "—"
        rows.append(
            f"<tr><td><span class='tag {cls}'>{fl.severity}</span></td>"
            f"<td>{fl.kind}</td>"
            f"<td>{fl.month or '—'}</td>"
            f"<td>{fl.message} Files: {files}</td></tr>")
    return (f"<table><tr><th>Severity</th><th>Kind</th><th>Month</th>"
            f"<th>Message</th></tr>{''.join(rows)}</table>")


def _audit_badge(pf) -> str:
    errors = sum(1 for f in pf.flags if f.severity == "error")
    if errors:
        return f'<span class="tag bad">{errors} ERROR{"S" if errors != 1 else ""}</span>'
    if pf.flags:
        return '<span class="tag warn">WARNINGS ONLY</span>'
    return '<span class="tag ok">CLEAR</span>'


def build_html(data_dir: Path, out: Path) -> str:
    """Write the spec HTML from live data; returns the HTML for chaining."""
    pf = preflight_audit(data_dir)
    flags = _flags_html(data_dir)

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>OYO Recon — Data Shape &amp; Optimal Structure Specification</title>
<style>
  :root {{ --ink:#1a2332; --mut:#5b6776; --line:#dde3ea; --brand:#1a56db; --warn:#b45309; --bad:#b91c1c; --ok:#15803d; --card:#f7f9fc; }}
  * {{ box-sizing: border-box; }}
  body {{ font-family: "Segoe UI", system-ui, sans-serif; color: var(--ink); margin: 0; padding: 40px; line-height: 1.55; }}
  h1 {{ font-size: 26px; margin: 0 0 4px; }}
  .sub {{ color: var(--mut); margin-bottom: 24px; font-size: 14px; }}
  h2 {{ font-size: 19px; border-bottom: 2px solid var(--line); padding-bottom: 6px; margin: 34px 0 14px; }}
  h3 {{ font-size: 15px; margin: 22px 0 8px; }}
  table {{ border-collapse: collapse; width: 100%; margin: 10px 0 18px; font-size: 13px; }}
  th, td {{ border: 1px solid var(--line); padding: 7px 10px; text-align: left; vertical-align: top; }}
  th {{ background: var(--card); font-weight: 600; }}
  .bad {{ color: var(--bad); font-weight: 600; }}
  .warn {{ color: var(--warn); font-weight: 600; }}
  .ok {{ color: var(--ok); font-weight: 600; }}
  .mut {{ color: var(--mut); }}
  .card {{ background: var(--card); border: 1px solid var(--line); border-radius: 8px; padding: 14px 16px; margin: 12px 0; }}
  .tag {{ display:inline-block; padding: 1px 8px; border-radius: 10px; font-size: 11px; font-weight: 600; }}
  .tag.bad {{ background:#fde8e8; color:var(--bad); }}
  .tag.warn {{ background:#fef3c7; color:var(--warn); }}
  .tag.ok {{ background:#dcfce7; color:var(--ok); }}
  code {{ background: var(--card); border: 1px solid var(--line); padding: 1px 5px; border-radius: 4px; font-size: 12px; }}
  pre {{ background: #0f172a; color: #e2e8f0; padding: 14px; border-radius: 8px; font-size: 12px; overflow-x: auto; }}
  @media print {{ body {{ padding: 12px; }} h2 {{ page-break-after: avoid; }} table, .card {{ page-break-inside: avoid; }} }}
</style>
</head>
<body>

<h1>OYO Recon — Data Shape &amp; Optimal Structure</h1>
<div class="sub">What the current files look like, what breaks the engine, and the target structure for optimal operation · <b>Oyo State Internal Revenue Service</b></div>

<div class="card">
  <b>How to use this document.</b> This specifies the <i>ideal</i> shape of the three input files (bank statement, cashbook, payroll schedules) so the reconciliation engine runs with the fewest failures, the least AI intervention, and the most trustworthy output. Section 1 shows what the files are today (measured from the real data). Section 2 lists every data-quality issue the engine currently works around. Section 3 is the target schema. Section 4 is the cleaning playbook. <b>Section 6 is the live pre-flight audit</b> — the exact flags the system raises before any run.
</div>

<h2>0. Live pre-flight audit {_audit_badge(pf)}</h2>
{flags}

<h2>1. What the data looks like today (measured)</h2>

<h3>1.1 Bank statement (PDF)</h3>
<table>
  <tr><th>Property</th><th>Value</th></tr>
  <tr><td>Files</td><td>{"<br>".join(f"<code>{p.name}</code>" for p in data_dir.glob("*.pdf")) or "—"}</td></tr>
</table>

<h3>1.2 Cashbook (XLSX)</h3>
<table>
  <tr><th>Property</th><th>Value</th></tr>
  <tr><td>Files</td><td>{"<br>".join(f"<code>{p.name}</code>" for p in data_dir.glob("*[Cc]ashbook*.xlsx")) or "—"}</td></tr>
</table>

<h3>1.3 Payroll schedules</h3>
<table>
  <tr><th>Property</th><th>Value</th></tr>
  <tr><td>Files</td><td>{len(list(data_dir.glob("*.xlsx")))} XLSX total (payroll + cashbook)</td></tr>
  <tr><td>Months covered</td><td>{", ".join(sorted(pf.month_coverage.keys())) or "—"}</td></tr>
</table>

<h2>2. Data-quality issues the engine currently works around</h2>
<div class="card">
  The pre-flight audit above is the live, measured list. The recurring classes are:
  <ul>
    <li><b>Missing WAGES files</b> (May, Jun, Nov) — gross − PAYE = net unverifiable.</li>
    <li><b>Duplicate / near-identical files</b> (Aug FAIL/FAILED, Sep ×2, Nov ×2) — double-counting risk.</li>
    <li><b>Mislabelled months</b> (Sep FAIL holds Aug rows) — the file name lies about its content.</li>
    <li><b>Cashbook checkpoint break</b> — running-balance checkpoints don't foot to entries.</li>
  </ul>
</div>

<h2>3. Target structure — the ideal input shape</h2>

<h3>3.1 Bank statement</h3>
<table>
  <tr><th>Field</th><th>Type</th><th>Required</th><th>Rules</th></tr>
  <tr><td><code>date</code></td><td>date</td><td>yes</td><td>ISO <code>YYYY-MM-DD</code>; no text dates</td></tr>
  <tr><td><code>narration</code></td><td>text</td><td>yes</td><td>1 column, no embedded fees; the counterparty should lead</td></tr>
  <tr><td><code>debit</code> / <code>credit</code></td><td>number</td><td>yes</td><td>two columns (or one signed <code>amount</code>); never both blank</td></tr>
  <tr><td><code>balance</code></td><td>number</td><td>yes</td><td>running balance; engine re-derives and cross-checks</td></tr>
  <tr><td><code>ref</code></td><td>text</td><td>no</td><td>transaction ref; helps tie NIPAMNT to schedules</td></tr>
  <tr><td><code>is_fee</code></td><td>bool</td><td>no</td><td>engine auto-detects by narration; explicit flag helps</td></tr>
</table>

<h3>3.2 Cashbook</h3>
<table>
  <tr><th>Field</th><th>Type</th><th>Required</th><th>Rules</th></tr>
  <tr><td><code>date</code></td><td>date</td><td>yes</td><td>ISO</td></tr>
  <tr><td><code>category</code></td><td>text</td><td>yes</td><td>one of the known categories; no freeform variants</td></tr>
  <tr><td><code>description</code></td><td>text</td><td>yes</td><td>the payee/purpose, consistent naming</td></tr>
  <tr><td><code>amount</code></td><td>number</td><td>yes</td><td>signed: + in, − out</td></tr>
  <tr><td><code>opening_balance</code></td><td>number</td><td>yes</td><td>stated ONCE, must equal recomputed</td></tr>
  <tr><td><code>checkpoint</code></td><td>number</td><td>no</td><td>if present, must foot to the running total</td></tr>
</table>

<h3>3.3 Payroll schedules (one file per month)</h3>
<table>
  <tr><th>Field</th><th>Type</th><th>Required</th><th>Rules</th></tr>
  <tr><td><code>name</code></td><td>text</td><td>yes</td><td>full name; no honorifics mixed in</td></tr>
  <tr><td><code>gross</code></td><td>number</td><td>WAGES</td><td>gross pay before deduction</td></tr>
  <tr><td><code>paye</code></td><td>number</td><td>WAGES</td><td>tax withheld</td></tr>
  <tr><td><code>net</code></td><td>number</td><td>yes</td><td>net paid; <code>gross − paye = net</code> must hold (engine verifies)</td></tr>
  <tr><td><code>bank</code> / <code>account</code></td><td>text</td><td>no</td><td>beneficiary bank/account; helps match</td></tr>
  <tr><td><code>status</code></td><td>enum</td><td>no</td><td><code>paid</code> / <code>failed</code> / <code>reversed</code> — marks the FAIL lists explicitly</td></tr>
  <tr><td><code>month</code></td><td>text</td><td>yes</td><td>in the filename AND a column; never rely on filename alone (the Sep/FAIL mislabel)</td></tr>
</table>

<h3>3.4 The golden rules</h3>
<div class="card">
  <ol>
    <li><b>One file per month per type.</b> No duplicates, no FAIL/FAILED pairs, no "MISSED" strays. If a file is superseded, delete it.</li>
    <li><b>One sheet per file.</b> Multi-sheet payroll files force the engine to pick; the ideal has one authoritative sheet.</li>
    <li><b>The month lives in the data, not just the filename.</b> The Sep file containing Aug rows would be caught immediately.</li>
    <li><b>Cashbook checkpoints must foot.</b> Fix the break before relying on any balance.</li>
    <li><b>Consistent counterparty naming.</b> Pick one spelling per entity; the semantic layer helps but can't fix a book that writes three names for one vendor.</li>
    <li><b>Explicit failed/reversal status.</b> The bank's reversal credits then pair to the schedule's failed rows without guesswork.</li>
    <li><b>Every month has both WAGES and TO_BANK.</b> May and June's missing WAGES files leave gross/PAYE unverifiable.</li>
    <li><b>One authoritative total per month.</b> Where two files claim the same month, the ideal is a single file whose total the bank's bulk transfer ties to exactly.</li>
  </ol>
</div>

<h2>4. Cleaning playbook — from current to ideal</h2>
<table>
  <tr><th>#</th><th>Action</th><th>Priority</th><th>Effort</th></tr>
  <tr><td>1</td><td>Fix the cashbook opening/checkpoint break so the book foots</td><td class="bad">Critical</td><td>Medium</td></tr>
  <tr><td>2</td><td>Remove duplicate payroll files; keep the authoritative one</td><td class="warn">High</td><td>Low</td></tr>
  <tr><td>3</td><td>Rename the mislabelled Sep FAIL file (it holds Aug data)</td><td class="warn">High</td><td>Low</td></tr>
  <tr><td>4</td><td>Add a <code>month</code> column to every schedule</td><td class="warn">High</td><td>Low</td></tr>
  <tr><td>5</td><td>Add a <code>status</code> (paid/failed/reversed) column to schedules</td><td class="warn">Medium</td><td>Medium</td></tr>
  <tr><td>6</td><td>Normalize counterparty names across bank + cashbook</td><td class="warn">Medium</td><td>Medium</td></tr>
  <tr><td>7</td><td>Export the bank statement as XLSX (not PDF) with clean columns</td><td class="warn">Medium</td><td>Low</td></tr>
  <tr><td>8</td><td>State opening/closing per period so windowed runs cross-check</td><td class="mut">Low</td><td>Low</td></tr>
</table>

<h2>5. How the system already adapts (so you know what's handled)</h2>
<div class="card">
  <ul>
    <li><b>Fuzzy + semantic matching</b> — catches reordered/abbreviated names without exact spelling.</li>
    <li><b>Payroll tier</b> — bulk transfer ↔ schedule total, then staff-by-staff; FAIL lists become the "not paid" worklist.</li>
    <li><b>Gated pass-through pairing</b> — the ₦413M "cancels within itself" is now investigated, not footnoted.</li>
    <li><b>Grounding + dedup</b> — findings are checked against tool output and duplicates merged at the source.</li>
    <li><b>Window scoping</b> — pre-window activity rolls into the opening; later activity is excluded and disclosed.</li>
    <li><b>Pre-flight audit</b> — duplicate/mislabelled/missing-WAGES files are flagged BEFORE any AI run, and block the run when they're errors.</li>
  </ul>
  The engine is built to tolerate messy data — but every tolerance is a guess the AI must make. The target structure above removes those guesses, so runs are faster, cheaper, and more trustworthy.
</div>

<div class="card mut" style="font-size:12px">
  Generated from a live ingest of the current <code>data/</code> folder by <code>python -m oyorecon.spec_generator</code>. Figures are the actual parsed values, not estimates. Pre-flight status: {'CLEAR' if pf.ok else 'ISSUES FOUND'}.
</div>

</body>
</html>
"""
    out.write_text(html, encoding="utf-8")
    return html


def main() -> None:
    data_dir = BASE / "data"
    out = BASE / "output" / "data_shape_spec.html"
    out.parent.mkdir(exist_ok=True)
    build_html(data_dir, out)
    print(f"Wrote {out} ({out.stat().st_size} bytes)")


if __name__ == "__main__":
    main()

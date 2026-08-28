"""Tests for oyorecon/static/luxeron.js — the client toolkit.

Behavioural coverage of the *pure* helpers (no DOM needed). The DOM-touching
parts of Lux (mountShell, openDrawer, etc.) are exercised by the JS pages
themselves and inspected manually / via the live app; their content presence
is asserted in test_web.py.

The toolkit is plain JS that exports its pure helpers to module.exports when
require()'d. We shell out to `node` to run the assertions in a real JS
runtime — no extra Python deps.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS = Path(__file__).resolve().parent.parent / "oyorecon" / "static" / "luxeron.js"


def _node(*args):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not on PATH; Lux pure-helper tests require it")
    import os
    proc = subprocess.run(
        [node, "-e", *args], capture_output=True, timeout=20,
        env={**os.environ, "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8"},
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"node exited {proc.returncode}\nSTDOUT:\n{proc.stdout!r}\n"
            f"STDERR:\n{proc.stderr!r}"
        )
    return proc.stdout.decode("utf-8").strip()


def _assert_eq(actual, expected, label):
    if actual != expected:
        raise AssertionError(f"{label}: expected {expected!r}, got {actual!r}")


def test_luxeron_js_is_served_as_javascript():
    """The static route serves luxeron.js with the right mime type."""
    from fastapi.testclient import TestClient
    from oyorecon import web
    c = TestClient(web.app)
    r = c.get("/static/luxeron.js")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/javascript")
    # the file MUST attach the global `Lux` namespace
    assert "window.Lux" in r.text or "root.Lux" in r.text


def test_esc_escapes_html_specials():
    out = _node(
        f"const {{esc}}=require({json.dumps(str(JS))});"
        "process.stdout.write(JSON.stringify(esc('<script>\"hi\" & bye</script>')))"
    )
    assert json.loads(out) == "&lt;script&gt;&quot;hi&quot; &amp; bye&lt;/script&gt;"


def test_fmt_money_uses_naira_and_kobo():
    out = _node(
        f"const {{fmtMoney}}=require({json.dumps(str(JS))});"
        "process.stdout.write(JSON.stringify(fmtMoney('1234567.5')))"
    )
    # ₦1,234,567.50
    assert json.loads(out) == "\u20a61,234,567.50"


def test_fmt_money_handles_negatives_and_pence_padding():
    out = _node(
        f"const {{fmtMoney}}=require({json.dumps(str(JS))});"
        f"process.stdout.write(JSON.stringify("
        f"[fmtMoney('-29486.67'), fmtMoney('100'), fmtMoney('100.5')]))"
    )
    assert json.loads(out) == ["\u20a6-29,486.67", "\u20a6100.00", "\u20a6100.50"]


def test_fmt_money_strips_thousands_separators_in_input():
    """The parser must not become a float and lose precision."""
    out = _node(
        f"const {{fmtMoney}}=require({json.dumps(str(JS))});"
        f"process.stdout.write(JSON.stringify(fmtMoney('1,234,567.89')))"
    )
    assert json.loads(out) == "\u20a61,234,567.89"


def test_fmt_int_drops_fractional_part():
    out = _node(
        f"const {{fmtInt}}=require({json.dumps(str(JS))});"
        f"process.stdout.write(JSON.stringify([fmtInt(42), fmtInt('1234567'), fmtInt('-1000')]))"
    )
    assert json.loads(out) == ["42", "1,234,567", "-1,000"]


def test_fmt_elapsed_formats_seconds_minutes_hours():
    out = _node(
        f"const {{fmtElapsed}}=require({json.dumps(str(JS))});"
        f"process.stdout.write([fmtElapsed(500), fmtElapsed(65000), fmtElapsed(3_700_000)].join('|'))"
    )
    assert out == "1s|1m 5s|1h 1m"


def test_infer_phases_maps_status_to_strip():
    out = _node(
        f"const {{inferPhases}}=require({json.dumps(str(JS))});"
        f"process.stdout.write(JSON.stringify(inferPhases({{phase:'reconciling'}})))"
    )
    assert json.loads(out) == {
        "parse": "done", "plan": "done", "reconcile": "active", "sign": "pending"
    }


def test_infer_phases_handles_failed():
    out = _node(
        f"const {{inferPhases}}=require({json.dumps(str(JS))});"
        f"process.stdout.write(JSON.stringify(inferPhases({{status:'failed'}})))"
    )
    assert json.loads(out) == {
        "parse": "failed", "plan": "failed", "reconcile": "failed", "sign": "failed"
    }


def test_form_encode_roles_serialises_formdata():
    """A real FormData instance is encoded to JSON."""
    out = _node(
        f"const {{formEncodeRoles}}=require({json.dumps(str(JS))});"
        "const fd=new FormData();"
        "fd.append('role','authoritative');"
        "fd.append('n','1');"
        "process.stdout.write(formEncodeRoles(fd))"
    )
    assert json.loads(out) == {"role": "authoritative", "n": "1"}


def test_luxeron_uses_dangerous_global_names_only_at_load():
    """Sanity: the file is a single IIFE; nothing leaks past `window.Lux`."""
    out = _node(
        f"const lux=require({json.dumps(str(JS))});"
        "process.stdout.write(Object.keys(lux).sort().join(','))"
    )
    # only the pure helpers are exported to module.exports
    assert out == "esc,fmtElapsed,fmtInt,fmtMoney,formEncodeRoles,inferPhases"

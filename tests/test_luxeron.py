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


def test_infer_phases_reads_the_key_the_api_actually_sends():
    """/api/reconcile/status returns the background ticket, whose key is
    `state` — not `status` or `phase`. Reading only those two meant a running
    reconciliation mapped to all-pending, and pollReconcile called onDone on the
    first poll: the ticker never advanced and the page announced a result while
    the run was still going."""
    out = _node(
        f"const {{inferPhases}}=require({json.dumps(str(JS))});"
        f"process.stdout.write(JSON.stringify(inferPhases({{state:'running'}})))"
    )
    assert json.loads(out) == {
        "parse": "done", "plan": "done", "reconcile": "active", "sign": "pending"
    }


def test_poll_reconcile_keeps_polling_while_the_state_is_running():
    """The guard has to test the same key inferPhases does, or the two disagree
    about whether a run is finished."""
    src = JS.read_text(encoding="utf-8")
    assert '_runState(st) === "running"' in src
    assert "st.state || st.phase || st.status" in src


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
    assert out == ("esc,fmtElapsed,fmtInt,fmtMoney,formEncodeRoles,"
                   "inferPhases,navActive")


# ---- nav matching ------------------------------------------------------------
# The pages are served at real paths (/settings, /runs), not at .html
# filenames. The first version of mountShell compared the last path segment
# against a list of "settings.html" strings, so once the pages moved behind
# routes no nav item ever lit up. These pin the path-prefix behaviour.

def _nav_active(item_json, path):
    out = _node(
        f"const {{navActive}}=require({json.dumps(str(JS))});"
        f"process.stdout.write(JSON.stringify("
        f"navActive({item_json}, {json.dumps(path)})))"
    )
    return json.loads(out)


def test_nav_active_matches_the_exact_path():
    item = '{href:"/settings",match:["/settings"]}'
    assert _nav_active(item, "/settings") is True
    assert _nav_active(item, "/report") is False


def test_nav_active_matches_a_deeper_path_under_the_prefix():
    """/month/2026-06 must light up the tab whose prefix is /month. Since
    Phase 5 that tab is Home: the dashboard at "/" is the report, and the
    month/item pages are its drill-downs, so its match list mixes the exact
    "/" with the "/month" and "/item" prefixes."""
    item = '{href:"/",match:["/","/month","/item"]}'
    assert _nav_active(item, "/") is True
    assert _nav_active(item, "/month/2026-06") is True
    assert _nav_active(item, "/item/2026-06/-1234.00") is True
    # the exact "/" in the list must not turn into a match-everything prefix
    assert _nav_active(item, "/runs") is False
    assert _nav_active(item, "/settings") is False


def test_nav_active_root_matches_only_the_root():
    """A Home tab of "/" must not claim every page on the site — a naive
    prefix test would make it active everywhere."""
    item = '{href:"/",match:["/"]}'
    assert _nav_active(item, "/") is True
    assert _nav_active(item, "/settings") is False
    assert _nav_active(item, "/month/2026-06") is False


def test_nav_active_ignores_a_trailing_slash():
    item = '{href:"/settings",match:["/settings"]}'
    assert _nav_active(item, "/settings/") is True


def test_nav_active_does_not_match_a_partial_segment():
    """/settings must not light up for /settings-export: matching has to be on
    whole path segments, not raw string prefixes."""
    item = '{href:"/settings",match:["/settings"]}'
    assert _nav_active(item, "/settings-export") is False


def test_nav_active_falls_back_to_href_when_match_is_absent():
    assert _nav_active('{href:"/settings"}', "/settings") is True
    assert _nav_active('{href:"/settings"}', "/") is False


# ---- theme -------------------------------------------------------------------
# Lux.theme touches localStorage and matchMedia, so it is not a pure helper and
# is not in module.exports. These assert the contract at the source level: the
# three-state model and the CSS that backs it.

def test_theme_has_three_states_not_two():
    """"system" is a real state, distinct from light and dark: it means "no
    stored value, follow the OS". A two-state toggle cannot express it."""
    src = JS.read_text(encoding="utf-8")
    assert 'localStorage.removeItem(THEME_KEY)' in src
    assert 'next === "system"' in src


def test_theme_is_exposed_on_the_global():
    src = JS.read_text(encoding="utf-8")
    assert "theme: theme," in src


def test_luxeron_css_defines_the_dark_palette_twice():
    """Once under prefers-color-scheme for an unconfigured browser, once under
    [data-theme="dark"] so an explicit choice beats the OS. The :not() guard in
    the media query is what stops the OS overriding someone who picked light."""
    css = (JS.parent / "luxeron.css").read_text(encoding="utf-8")
    assert "@media (prefers-color-scheme:dark)" in css
    assert ':root:not([data-theme="light"])' in css
    assert ':root[data-theme="dark"]{' in css


def test_luxeron_css_forces_light_for_print():
    """An auditor printing from a dark screen must not get cream ink on white
    paper. Print overrides the palette regardless of the screen theme."""
    css = (JS.parent / "luxeron.css").read_text(encoding="utf-8")
    printblock = css[css.index("@media print"):]
    assert ':root[data-theme="dark"]' in printblock
    assert "color-scheme:light" in printblock


def test_luxeron_css_has_no_hardcoded_white_left_on_screen():
    """A literal #fff in a RULE survives a theme switch and becomes a white
    hole in the dark palette. Only the print block may use one that way.

    Token DEFINITIONS are exempt: --surface / --accent-on are #ffffff in the
    light palette (the blue theme's cards are pure white) but are redefined
    per theme (dark's --surface is #111a2e), so they never survive a switch —
    that is what a token means. Only a literal #fff written into a selector
    rule, bypassing the token, is the failure this guards against."""
    css = (JS.parent / "luxeron.css").read_text(encoding="utf-8")
    screen = css[:css.index("/* Print only")]
    exempt = ("--accent-on:#ffffff;", "--surface:#ffffff;")
    for token in exempt:
        screen = screen.replace(token, "")
    for bad in ("#fff;", "#fff}", "#ffffff;", "#ffffff}"):
        assert bad not in screen, bad

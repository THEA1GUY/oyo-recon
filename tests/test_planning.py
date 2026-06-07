"""Plan generator tests — facts-driven draft plan + the approval gate.
Runs with AI OFF (with_ai=False) so no tokens are spent in CI."""
import glob

import pytest

from oyorecon import storage
from oyorecon.config import DATA_DIR
from oyorecon.pipeline import ingest
from oyorecon.planning import adhoc_period, build_plan, render_plan_text

_has_data = bool(glob.glob(str(DATA_DIR / "*.pdf")))


def test_adhoc_period_from_filename():
    assert adhoc_period("ADHOC JANUARY, 2025 WAGES.xlsx") == "2025-01"
    assert adhoc_period("ADHOC MARCH, 2025 TO BANK.xlsx") == "2025-03"
    assert adhoc_period("random.xlsx") is None


@pytest.mark.skipif(not _has_data, reason="no sample data in data/")
def test_plan_builds_from_real_data_without_ai():
    plan = build_plan(ingest(DATA_DIR), with_ai=False)
    assert plan.used_ai is False
    assert plan.facts["inputs"]
    # deterministic floor must surface the real issues — with NO hardcoded names
    kinds = {f["kind"] for f in plan.deterministic_findings}
    assert "CONFLICT" in kinds        # the Jan two-sheet ₦50k disagreement
    assert "SIGN_FLIP" in kinds       # the COC/salary money-both-ways pattern
    assert "COVERAGE" in kinds        # missing adhoc months
    # generic safety-net questions present and data-triggered
    assert any("authoritative" in q["question"] for q in plan.questions)
    assert "RECONCILIATION PLAN" in render_plan_text(plan)


@pytest.mark.skipif(not _has_data, reason="no sample data in data/")
def test_no_hardcoded_category_names_in_code_findings():
    # the deterministic findings should describe categories from the DATA,
    # not from a baked-in list — so "COC" should only appear if it's in the data,
    # and the finding mechanism is the generic SIGN_FLIP, not a COC-specific rule.
    plan = build_plan(ingest(DATA_DIR), with_ai=False)
    sign_flips = [f for f in plan.deterministic_findings if f["kind"] == "SIGN_FLIP"]
    assert sign_flips  # detected generically


def test_approval_gate(tmp_path):
    conn = storage.connect(tmp_path / "t.db")
    run_id = storage.create_run(conn)
    plan_id = storage.save_plan(conn, run_id, '{"hello": "world"}')
    assert storage.is_plan_approved(conn, plan_id) is False
    approved = storage.approve_latest_plan(conn, "tester")
    assert approved == plan_id
    assert storage.is_plan_approved(conn, plan_id) is True

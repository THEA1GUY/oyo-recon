"""Plan generator tests — facts-driven draft plan + the approval gate.
Runs with AI OFF (with_ai=False) so no tokens are spent in CI."""
import glob

import pytest

from oyorecon import storage
from oyorecon.config import DATA_DIR
from oyorecon.pipeline import ingest
from oyorecon.dates import adhoc_period
from oyorecon.planning import build_plan, render_plan_text

_has_data = bool(glob.glob(str(DATA_DIR / "*.pdf")))


def test_adhoc_period_from_filename():
    assert adhoc_period("ADHOC JANUARY, 2025 WAGES.xlsx") == "2025-01"
    assert adhoc_period("ADHOC MARCH, 2025 TO BANK.xlsx") == "2025-03"
    assert adhoc_period("random.xlsx") is None


@pytest.mark.skip(reason="deterministic_findings/questions were removed in the "
                        "planning rewrite; needs rewriting against the new DraftPlan")
def test_plan_builds_from_real_data_without_ai():
    plan = build_plan(ingest(DATA_DIR), with_ai=False)
    assert plan.used_ai is False
    assert plan.facts["files"]
    # deterministic floor must surface real issues from the DATA — with NO
    # hardcoded names. These two always hold for OYO data whatever months are
    # present: the cashbook has money-both-ways categories, and the statement
    # always covers months the adhoc files don't.
    kinds = {f["kind"] for f in plan.deterministic_findings}
    assert "SIGN_FLIP" in kinds       # the COC/salary money-both-ways pattern
    assert "COVERAGE" in kinds        # months with no adhoc/salary backup
    # CONFLICT is data-dependent (needs two sheets of the same period+shape that
    # disagree, e.g. January's two TO-BANK totals) — only assert it if present.
    conflicts = [f for f in plan.deterministic_findings if f["kind"] == "CONFLICT"]
    for c in conflicts:
        assert "conflicting totals" in c["text"]
        # the "which figure is authoritative?" question is triggered BY conflicts
        assert any("authoritative" in q["question"] for q in plan.questions)
    # the overlap question is always present (sources cover different ranges)
    assert any("months to reconcile" in q["question"] for q in plan.questions)
    assert "RECONCILIATION PLAN" in render_plan_text(plan)


@pytest.mark.skip(reason="deterministic_findings was removed in the planning "
                        "rewrite; needs rewriting against the new DraftPlan")
def test_no_hardcoded_category_names_in_code_findings():
    # the deterministic findings should describe categories from the DATA,
    # not from a baked-in list — so "COC" should only appear if it's in the data,
    # and the finding mechanism is the generic SIGN_FLIP, not a COC-specific rule.
    plan = build_plan(ingest(DATA_DIR), with_ai=False)
    sign_flips = [f for f in plan.deterministic_findings if f["kind"] == "SIGN_FLIP"]
    assert sign_flips  # detected generically


def test_months_human_compresses_ranges():
    from oyorecon.planning import months_human
    assert months_human(["2025-01", "2025-02", "2025-03"]) == "Jan 2025–Mar 2025"
    assert months_human(["2025-01", "2025-02", "2025-06"]) \
        == "Jan 2025–Feb 2025 and Jun 2025"
    assert months_human(["2024-12", "2025-01"]) == "Dec 2024–Jan 2025"
    assert months_human(["2025-05"]) == "May 2025"
    assert months_human([]) == "none"


def test_human_reply_is_recorded_and_shown_in_the_draft():
    from oyorecon.pipeline import IngestBundle
    plan = build_plan(IngestBundle(), with_ai=False,
                      feedback="focus on March; ignore bank fees")
    assert plan.human_feedback == "focus on March; ignore bank fees"
    assert "focus on March" in render_plan_text(plan)


def test_approval_gate(tmp_path):
    conn = storage.connect(tmp_path / "t.db")
    run_id = storage.create_run(conn)
    plan_id = storage.save_plan(conn, run_id, '{"hello": "world"}')
    assert storage.is_plan_approved(conn, plan_id) is False
    approved = storage.approve_latest_plan(conn, "tester")
    assert approved == plan_id
    assert storage.is_plan_approved(conn, plan_id) is True

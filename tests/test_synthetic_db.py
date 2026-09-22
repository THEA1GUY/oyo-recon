"""Manifest-driven tests: the synthetic business database has a KNOWN answer.

The generator (oyorecon/synthetic_db.py) builds a full fictional business year
(bank PDF + cashbook + 12-mo payroll) with planted errors, and writes
manifest.json stating the exact numbers. These tests build it into a tmp dir
and assert the ENGINE reproduces those numbers — so a parser or engine change
that silently shifts a total fails here even if the real-data tests don't see it.

These tests are intentionally SLOW-ish (they build ~30 workbooks + a PDF and
parse them) but deterministic (seeded RNG) and self-contained (tmp dir, no
real data, no PII, no network).
"""
import json
import shutil
import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, ".")

from oyorecon import synthetic_db as sdb  # noqa: E402
from oyorecon.pipeline import ingest  # noqa: E402
from oyorecon.preflight import preflight_audit  # noqa: E402


@pytest.fixture(scope="module")
def synthetic(tmp_path_factory):
    """Build the clean variant once per module into a tmp folder."""
    d = tmp_path_factory.mktemp("synthetic")
    # point the generator at the tmp dir
    orig_out = sdb.OUT
    sdb.OUT = d
    try:
        ds = sdb.build(year=2025, clean=True)
        sdb.write_manifest(ds)
    finally:
        sdb.OUT = orig_out
    return d, json.loads((d / "manifest.json").read_text(encoding="utf-8")), ds


def test_manifest_is_self_consistent(synthetic):
    """The manifest's own arithmetic must hold: closing = opening + activity."""
    d, m, ds = synthetic
    bank_close = ds.bank_open + sum((a for _, _, _, a in ds.bank), Decimal("0"))
    cash_close = ds.cash_open + sum((a for _, _, _, a in ds.cash), Decimal("0"))
    assert str(bank_close) == m["bank_closing"]
    assert str(cash_close) == m["cash_closing"]
    assert str(bank_close - cash_close) == m["difference"]


def test_clean_folder_passes_preflight(synthetic):
    d, m, ds = synthetic
    pf = preflight_audit(d)
    assert pf.ok is True
    assert pf.flags == []


def test_engine_reproduces_manifest_difference(synthetic):
    """The deterministic engine's closing gap must equal the manifest to the
    kobo — this is the whole point of a known-answer dataset."""
    d, m, ds = synthetic
    b = ingest(d)
    # statement + cashbook must parse fully
    assert len(b.statement_lines) == m["bank_lines"]
    assert b.cashbook is not None
    assert len(b.cashbook.entries) == m["cash_entries"]
    # the payroll schedules must have loaded (the salary tier needs them)
    assert len(b.adhoc_tables) >= 12
    # compute the closing gap from the parsed data (the engine's arithmetic)
    bank_close = (b.statement_header.get("opening") or Decimal("0")) + \
        sum((ln.amount for ln in b.statement_lines), Decimal("0"))
    cash_close = b.cashbook.opening + \
        sum((e.amount for e in b.cashbook.entries), Decimal("0"))
    gap = bank_close - cash_close
    assert str(gap) == m["difference"]


def test_engine_reproduces_per_month_variance(synthetic):
    """The manifest's per-month variance is the known answer — the engine must
    reproduce it month by month, not just at the year close. This is what
    guards the oracle itself: a wrong expectation here fails loudly instead of
    all twelve months silently disagreeing with the manifest."""
    d, m, ds = synthetic
    b = ingest(d)
    from oyorecon.matching import cashbook_rows
    from oyorecon.dates import period_key
    from oyorecon.variance import monthly_variance

    rows = cashbook_rows(b.cashbook.entries)
    for per, exp in m["per_month"].items():
        actual = monthly_variance(b.statement_lines, rows, per)
        assert str(actual) == exp["variance"], (
            f"{per}: engine {actual} != manifest {exp['variance']}")


def test_planted_break_present_in_cashbook(synthetic):
    """The cashbook's checkpoints must carry the planted break."""
    d, m, ds = synthetic
    b = ingest(d)
    assert b.cashbook is not None
    # the stated opening is the bank opening minus the planted break
    assert b.cashbook.opening == ds.bank_open - Decimal(m["planted_break"])


def test_unclean_variant_has_expected_preflight_flags(tmp_path):
    """The DEFAULT (traps) build must produce exactly the planted flags —
    proving the pre-flight gate catches what we plant."""
    orig_out = sdb.OUT
    sdb.OUT = tmp_path
    try:
        ds = sdb.build(year=2025, clean=False)
        sdb.write_manifest(ds)
    finally:
        sdb.OUT = orig_out
    pf = preflight_audit(tmp_path)
    kinds = {(fl.kind, fl.severity) for fl in pf.flags}
    expected = {(f["kind"], f["severity"]) for f in ds.flags}
    # everything we planted shows up
    assert expected <= kinds
    # and it has errors (the run must be blocked)
    assert any(fl.severity == "error" for fl in pf.flags)
    assert pf.ok is False


def test_trap_variant_blocks_run(synthetic):
    """A folder with the planted traps must be refused by the run gate."""
    d, m, ds = synthetic
    # build the unclean variant into a fresh dir
    trap = d.parent / "traps"
    if trap.exists():
        shutil.rmtree(trap)
    trap.mkdir()
    orig_out = sdb.OUT
    sdb.OUT = trap
    try:
        ds = sdb.build(year=2025, clean=False)
        sdb.write_manifest(ds)
    finally:
        sdb.OUT = orig_out
    pf = preflight_audit(trap)
    assert pf.ok is False
    # simulate the gate: errors present -> refused
    errors = [fl for fl in pf.flags if fl.severity == "error"]
    assert errors


def test_run_reconcile_end_to_end_with_no_plan_at_all(monkeypatch, synthetic, tmp_path):
    """Real regression test for a real bug: removing the plan-approval gate
    left `run_id = row["run_id"]` referencing a `row` that no longer existed
    (it came from the deleted `storage.latest_plan` lookup) -- an
    undefined-name NameError on every real run, caught by ruff (F821) at
    push time, not by any of the 420+ unit tests, because nothing actually
    ran service.run_reconcile() against real parseable files end to end.

    This does: real synthetic bank PDF + cashbook, ingested and matched for
    real, with NO plan ever built or approved -- only the AI investigation
    step is mocked out (no network, no API key needed in tests). Must reach
    a real, saved run result without raising."""
    import dataclasses
    from oyorecon import accountant, service, storage
    d, m, ds = synthetic

    monkeypatch.setattr(service, "settings",
                        dataclasses.replace(service.settings,
                                            db_path=tmp_path / "test.db",
                                            data_dir=d, output_dir=tmp_path))
    monkeypatch.setattr(storage, "settings",
                        dataclasses.replace(storage.settings,
                                            db_path=tmp_path / "test.db"))
    monkeypatch.setattr(accountant, "run_accountant",
                        lambda **kw: accountant.AccountantReport(
                            verdict="RECONCILED", summary="ok", finished=True))

    out = service.run_reconcile()   # no plan built, none approved -- by design now
    assert out["ok"] is True, out.get("error")
    assert out["run_id"] is not None
    # actually persisted, not just returned -- the whole point of run_id
    # resolving correctly instead of raising
    conn = storage.connect(tmp_path / "test.db")
    assert storage.get_run_result(conn, out["run_id"]) is not None

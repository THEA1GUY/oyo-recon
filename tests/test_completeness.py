"""THE CORE RULE: every document provided must reach the reconciliation, or be
reported as unusable. There is no third outcome.

This suite exists because the rule was already believed to hold and did not.
The completeness audit reported "30/30 files used" while 15,627 supporting
entries worth hundreds of millions were excluded from matching — they had been
PARSED, which the audit mistook for USED. The money then reappeared as an
unexplained variance, and the client's books were reported as wrong when they
were right.

So these tests assert the distinction the audit originally missed: a file counts
as used only when something downstream can consume it.
"""
from decimal import Decimal as D

import pytest

from oyorecon import periods


class _Entry:
    def __init__(self, amount, ref=None, name="PAYEE"):
        self.amount, self.transfer_ref, self.name = D(amount), ref, name


class _Table:
    """Minimal stand-in for a parsed supporting schedule."""
    def __init__(self, file, entries, period=None, sheet="Sheet1", shape="TO_BANK"):
        self.file, self.entries, self.sheet = file, entries, sheet
        self.period, self.period_source = period, ""
        self.shape = shape
        self.total = sum((e.amount for e in entries), D(0))


# --- period resolution: the field whose absence caused the loss --------------

def test_period_is_recovered_from_the_file_name():
    """Supporting schedules have no date column — the month is stated only in
    the name. This is the difference between a schedule being used and silently
    dropped."""
    t = _Table("ADHOC SEPT 2025 TO BANK.xlsx", [_Entry("100")])

    period, source = periods.resolve_period(t)

    assert period == "2025-09"
    assert source == "filename"


def test_period_falls_back_to_the_transfer_reference():
    """When the name is uninformative, the rows often repeat the month."""
    t = _Table("book1.xlsx", [_Entry("100", ref="ADHOC NOVEMBER 2025")])

    period, source = periods.resolve_period(t)

    assert period == "2025-11"
    assert source == "reference"


def test_an_unplaceable_schedule_reports_none_rather_than_guessing():
    """A wrong month moves real money into the wrong reconciliation. Refusing to
    place it is the safe answer — provided the refusal is reported."""
    t = _Table("scan_0042.xlsx", [_Entry("100")])

    period, source = periods.resolve_period(t)

    assert period is None
    assert source == "none"


def test_assign_periods_stamps_every_schedule():
    tables = [_Table("ADHOC MARCH 2025 TO BANK.xlsx", [_Entry("1")]),
              _Table("ADHOC APRIL, 2025 WAGES.xlsx", [_Entry("2")])]

    periods.assign_periods(tables)

    assert [t.period for t in tables] == ["2025-03", "2025-04"]
    assert all(t.period_source == "filename" for t in tables)


# --- duplicates: completeness must not become double-counting ----------------

def test_identical_schedules_are_deduplicated():
    """The same schedule arrives twice under near-identical names ('FAIL' vs
    'FAILED'). Both are real files; loading both would double the money."""
    entries = [_Entry("500"), _Entry("250")]
    a = _Table("ADHOC AUGUST 2025 TO BANK FAIL TRANSACTION.xlsx", entries)
    b = _Table("ADHOC AUGUST 2025 TO BANK FAILED TRANSACTION.xlsx",
               [_Entry("500"), _Entry("250")])

    usable, dups = periods.dedupe_tables([a, b])

    assert len(usable) == 1 and len(dups) == 1


def test_schedules_with_the_same_total_but_different_counts_are_kept():
    """Deduplication must not swallow genuinely different schedules that happen
    to total the same — that would delete real money."""
    a = _Table("A.xlsx", [_Entry("750")])
    b = _Table("B.xlsx", [_Entry("500"), _Entry("250")])

    usable, dups = periods.dedupe_tables([a, b])

    assert len(usable) == 2 and dups == []


def test_wages_and_to_bank_with_identical_count_and_total_are_kept():
    """A WAGES file and a TO BANK file for the same month legitimately have the
    same count and total (everyone paid; net salary == transfer amount). They
    are the two halves of one payroll — the WAGES carries gross/PAYE for
    verification, the TO BANK carries the actual transfer. Deduplication must
    NOT collapse them, or the gross − PAYE = net check silently vanishes."""
    entries = [_Entry("500"), _Entry("250"), _Entry("300")]
    wages = _Table("ADHOC JAN 2025 WAGES.xlsx", entries, shape="WAGES")
    to_bank = _Table("ADHOC JAN 2025 TO BANK.xlsx",
                     [_Entry("500"), _Entry("250"), _Entry("300")], shape="TO_BANK")

    usable, dups = periods.dedupe_tables([wages, to_bank])

    assert len(usable) == 2 and dups == []


def test_two_to_bank_files_with_identical_count_and_total_are_deduped():
    """Same kind + same count + same total = the same schedule twice (the
    FAIL/FAILED pair), and must be collapsed."""
    entries = [_Entry("500"), _Entry("250")]
    a = _Table("ADHOC AUG 2025 TO BANK FAIL TRANSACTION.xlsx", entries,
               shape="TO_BANK")
    b = _Table("ADHOC AUG 2025 TO BANK FAILED TRANSACTION.xlsx",
               [_Entry("500"), _Entry("250")], shape="TO_BANK")

    usable, dups = periods.dedupe_tables([a, b])

    assert len(usable) == 1 and len(dups) == 1


# --- the audit: parsed is not used ------------------------------------------

def test_audit_refuses_a_schedule_that_cannot_reach_matching(tmp_path):
    """The exact failure this suite exists for: a file that parsed fine but has
    no period is invisible to the date-driven matcher. It must be REFUSED with a
    reason, never counted as used."""
    from oyorecon.pipeline import IngestBundle, audit_usage

    f = tmp_path / "mystery schedule.xlsx"
    f.write_text("x")
    bundle = IngestBundle()
    bundle.adhoc_files = [str(f)]
    bundle.adhoc_tables = [_Table(str(f), [_Entry("1000000")], period=None)]

    usage = audit_usage(tmp_path, bundle)

    assert usage["complete"] is False
    assert "UNUSABLE" in usage["refused"]["mystery schedule.xlsx"]


def test_audit_accepts_a_schedule_once_it_has_a_period(tmp_path):
    from oyorecon.pipeline import IngestBundle, audit_usage

    f = tmp_path / "ADHOC JUNE 2025 TO BANK.xlsx"
    f.write_text("x")
    bundle = IngestBundle()
    bundle.adhoc_files = [str(f)]
    bundle.adhoc_tables = [_Table(str(f), [_Entry("1000000")], period="2025-06")]

    usage = audit_usage(tmp_path, bundle)

    assert usage["complete"] is True
    assert "2025-06" in usage["used"]["ADHOC JUNE 2025 TO BANK.xlsx"]


def test_unusable_schedules_are_named_not_counted():
    """A stated gap is a finding; a silent one is a false result."""
    from oyorecon.periods import unusable_schedules

    tables = [_Table("placed.xlsx", [_Entry("5")], period="2025-01"),
              _Table("orphan.xlsx", [_Entry("9000000")], period=None)]

    out = unusable_schedules(tables)

    assert len(out) == 1
    assert out[0]["file"] == "orphan.xlsx"
    assert out[0]["total"] == D("9000000")
    assert "excluded" in out[0]["reason"]


# --- the rule must be visible to the AI, not just enforced in code ----------

@pytest.mark.parametrize("phrase", [
    "EVERY DOCUMENT MUST BE USED",
    "FILE NAMES ARE EVIDENCE",
])
def test_the_core_rule_reaches_every_ai_step(phrase):
    """Enforcement in code is not enough — the model makes judgements about
    which documents matter, so it must be told the rule too."""
    from oyorecon import policy

    assert phrase in policy.preamble(policy.CLASSIFY)
    assert phrase in policy.preamble(policy.PLAN)
    assert phrase in policy.preamble(policy.ACCOUNTANT)

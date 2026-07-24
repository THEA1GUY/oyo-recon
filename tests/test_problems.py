"""Non-fatal failures must be recorded, never swallowed.

This system has been bitten three times by the same shape of bug: something
failed, the exception was caught to keep the run alive, and the empty result it
returned was indistinguishable from a real answer. Catching was right; saying
nothing was not. These tests hold that line.
"""
import pytest

from oyorecon import problems


@pytest.fixture(autouse=True)
def _clean():
    problems.clear()
    yield
    problems.clear()


def test_a_clean_run_reports_nothing():
    """No problems must produce no banner — silence when there is nothing to say."""
    assert problems.summary() is None


def test_a_handled_failure_is_still_visible():
    problems.record("reading the November schedule", ValueError("bad zip"),
                    detail="read as empty")
    s = problems.summary()

    assert s["count"] == 1
    assert "November schedule" in s["problems"][0]["context"]
    assert "ValueError" in s["problems"][0]["error"]
    assert "read as empty" in s["problems"][0]["detail"]


def test_the_note_warns_that_empty_is_not_a_finding():
    """The whole point: a reader must know an empty result here is a failure."""
    problems.record("web search", TimeoutError("timed out"))
    assert "failure, not a finding" in problems.summary()["note"]


def test_draining_clears_so_runs_do_not_inherit_each_other():
    problems.record("step one", RuntimeError("x"))
    drained = problems.drain()

    assert len(drained) == 1
    assert problems.summary() is None       # next run starts clean


def test_a_failed_web_search_is_recorded_not_silently_empty(monkeypatch):
    """An empty search result and a failed search look the same downstream —
    that is exactly how an API error once got reported as a research finding."""
    from oyorecon import research

    monkeypatch.setenv(research.TAVILY_KEY_ENV, "test-key")

    def _boom(*a, **k):
        raise ConnectionError("network unreachable")

    import httpx
    monkeypatch.setattr(httpx, "post", _boom)

    assert research.search_web("ACME HOLDINGS") == []      # degrades
    s = problems.summary()
    assert s is not None and s["count"] == 1               # but is not silent
    assert "UNVERIFIED" in s["problems"][0]["detail"]


def test_record_accepts_a_plain_message_too():
    problems.record("something", "plain description of what went wrong")
    assert problems.summary()["problems"][0]["error"].startswith("plain")

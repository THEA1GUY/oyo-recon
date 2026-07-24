"""Non-fatal failures, recorded instead of swallowed.

WHY THIS EXISTS
    This system has been bitten three times by the same shape of bug: something
    failed, the failure was caught to keep the run alive, and the empty result
    it returned looked exactly like a legitimate answer.

      * three parsers existed but were never wired in — the files were read as
        nothing, and the run reported success against data that wasn't there;
      * an OpenAI 400 came back as "the sources did not establish it", so a
        configuration error was reported as a research finding;
      * a schedule with no period was counted as "used" while contributing
        nothing to the reconciliation.

    Catching the exception was right in every case — a reconciliation must not
    die because a network call or one workbook misbehaved. Returning `{}` and
    saying nothing was not.

THE RULE
    Degrading is allowed. Degrading QUIETLY is not. Anything caught here is
    counted and surfaced with the run, so an empty result can always be told
    apart from an answer.
"""
from __future__ import annotations

import threading

# Recorded per-thread: a web request and a background run must not read each
# other's problems, and the reconciliation is single-threaded within a request.
_local = threading.local()


def _bucket() -> list:
    if not hasattr(_local, "items"):
        _local.items = []
    return _local.items


def record(context: str, exc: BaseException | str, *, detail: str = "") -> None:
    """Note a failure that has been handled but must not go unseen.

    `context` says what was being attempted in plain words ("reading the
    November schedule"), so the note means something to a reader who has never
    seen the code.
    """
    what = (f"{type(exc).__name__}: {exc}" if isinstance(exc, BaseException)
            else str(exc))
    _bucket().append({"context": context, "error": what, "detail": detail})


def drain() -> list:
    """Take the problems recorded so far and reset, for reporting on a run."""
    items = _bucket()
    _local.items = []
    return items


def peek() -> list:
    """Look without clearing (for tests and mid-run checks)."""
    return list(_bucket())


def clear() -> None:
    _local.items = []


def summary(items: list | None = None) -> dict | None:
    """A short account of what went wrong, or None when nothing did."""
    items = _bucket() if items is None else items
    if not items:
        return None
    return {
        "count": len(items),
        "headline": (f"{len(items)} non-fatal problem"
                     f"{'' if len(items) == 1 else 's'} occurred during this run"),
        "problems": items,
        "note": "The run continued, but these steps produced nothing. An empty "
                "result here is a failure, not a finding — check these before "
                "trusting anything that depended on them.",
    }

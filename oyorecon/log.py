"""Lightweight logging for the reconciliation run.

Every phase logs to two places:
  * console (so `python -m oyorecon.web` shows it in the terminal / web.log),
  * a timestamped file in output/ (so a full run is inspectable after the fact).

Usage:
    from .log import log
    log.info("ingest", "parsed %d bank lines", n)
    log.warn("investigation", "turn %d: %s", turn, tool)

Levels: INFO for progress, WARN for anomalies, ERROR for failures.
"""
from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

from .config import OUTPUT_DIR

_LOGGER: logging.Logger | None = None
_FORMAT = "%(asctime)s %(levelname)-5s [%(name)s] %(message)s"


def _logger() -> logging.Logger:
    global _LOGGER
    if _LOGGER is not None:
        return _LOGGER
    logger = logging.getLogger("oyorecon")
    logger.setLevel(logging.INFO)
    logger.propagate = False          # don't double-log through root

    fmt = logging.Formatter(_FORMAT, datefmt="%H:%M:%S")
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    logger.addHandler(console)

    try:
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        fname = OUTPUT_DIR / ("run_%s.log" % datetime.now().strftime("%Y%m%d_%H%M%S"))
        fh = logging.FileHandler(fname, encoding="utf-8")
        fh.setFormatter(logging.Formatter(_FORMAT,
                                          datefmt="%Y-%m-%d %H:%M:%S"))
        logger.addHandler(fh)
        logger.info("writing to %s", fname)
    except Exception:  # noqa: BLE001 — logging must never break a run
        pass
    _LOGGER = logger
    return logger


def info(phase: str, msg: str, *args) -> None:
    _logger().info("[%s] %s", phase, msg % args if args else msg)


def warn(phase: str, msg: str, *args) -> None:
    _logger().warning("[%s] %s", phase, msg % args if args else msg)


def error(phase: str, msg: str, *args) -> None:
    _logger().error("[%s] %s", phase, msg % args if args else msg)

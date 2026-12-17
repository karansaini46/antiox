"""24/7 orchestrator coordinating all 5 agents for 0xFLOW Outreach OS."""

from __future__ import annotations

import logging
import signal
import time
from typing import Any

from oxflow_os.agents import (
    run_copywriter,
    run_enricher,
    run_monitor,
    run_scout,
    run_sender,
    run_strategist,
    sync_existing_gmail_suppression,
)
from oxflow_os.config import LOG_DIR, SETTINGS
from oxflow_os.db import get_conn, init_db, log_agent_run, utcnow_iso

_RUNNING = True


def _setup_logging() -> logging.Logger:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("oxflow_os")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    fh = logging.FileHandler(LOG_DIR / "daemon.log", encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    logger.addHandler(fh)
    logger.addHandler(sh)
    return logger


def _safe_run(logger: logging.Logger, name: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
    started = utcnow_iso()
    try:
        res = fn(*args, **kwargs)
        logger.info("%s -> %s", name, res)
        return res
    except Exception as exc:
        logger.exception("%s failed: %s", name, exc)
        with get_conn() as conn:
            log_agent_run(conn, name, "error", 0, f"Exception: {exc}"[:400], started)
        return {"error": str(exc)}


def run_cycle(*, do_send: bool = True, max_exa_queries: int = 3) -> dict[str, Any]:
    """Run one complete 5-agent cycle."""
    init_db()
    logger = _setup_logging()
    results: dict[str, Any] = {}
    results["monitor"] = _safe_run(logger, "Closer:Monitor", run_monitor)
    results["scout"] = _safe_run(logger, "Scout", run_scout, max_exa_queries=max_exa_queries)
    results["enrich"] = _safe_run(logger, "Enricher", run_enricher, batch_size=15)
    results["strategist"] = _safe_run(logger, "Strategist", run_strategist, batch_size=20)
    results["copywriter"] = _safe_run(logger, "Copywriter", run_copywriter, batch_size=15)
    if do_send:
        results["sender"] = _safe_run(logger, "Closer:Sender", run_sender)
    return results


def run_daemon() -> None:
    """Run the 5-agent system 24/7 with independent per-agent intervals."""
    global _RUNNING
    init_db()
    logger = _setup_logging()

    def _stop(signum: int, _frame: Any) -> None:
        global _RUNNING
        logger.info("Received signal %s; shutting down cleanly...", signum)
        _RUNNING = False

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    logger.info("Starting 0xFLOW 24/7 Outreach OS (account=%s, sender=%s)", SETTINGS.composio_account, SETTINGS.sender_email)
    _safe_run(logger, "Closer:SyncHistory", sync_existing_gmail_suppression)

    last_scout = 0.0
    last_enrich = 0.0
    last_monitor = 0.0
    last_send = 0.0

    while _RUNNING:
        now = time.monotonic()

        if now - last_monitor >= SETTINGS.monitor_interval_seconds:
            _safe_run(logger, "Closer:Monitor", run_monitor)
            last_monitor = now

        if now - last_scout >= SETTINGS.scout_interval_seconds:
            _safe_run(logger, "Scout", run_scout, max_exa_queries=2)
            last_scout = now

        if now - last_enrich >= SETTINGS.enrich_interval_seconds:
            _safe_run(logger, "Enricher", run_enricher, batch_size=12)
            _safe_run(logger, "Strategist", run_strategist, batch_size=15)
            _safe_run(logger, "Copywriter", run_copywriter, batch_size=12)
            last_enrich = now

        if now - last_send >= SETTINGS.send_interval_seconds:
            _safe_run(logger, "Closer:Sender", run_sender)
            last_send = now

        for _ in range(15):
            if not _RUNNING:
                break
            time.sleep(1)

    logger.info("0xFLOW Outreach OS stopped.")

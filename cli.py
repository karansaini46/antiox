#!/usr/bin/env python3
"""CLI entrypoint for 0xFLOW 24/7 Outreach OS."""

from __future__ import annotations

import argparse
import json
import sys

from oxflow_os import composio_gmail
from oxflow_os.agents import (
    ingest_manual_lead,
    run_copywriter,
    run_enricher,
    run_monitor,
    run_scout,
    run_sender,
    run_strategist,
    sync_existing_gmail_suppression,
)
from oxflow_os.config import SETTINGS
from oxflow_os.dashboard import serve_dashboard
from oxflow_os.db import add_suppression, get_conn, get_daily_send_count, get_effective_daily_limit, get_pipeline_summary, init_db, utcnow_iso
from oxflow_os.orchestrator import run_cycle, run_daemon
from oxflow_os.verifier import verify_email_deliverability


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="oxflow", description="0xFLOW 24/7 5-Agent Outreach OS")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="Initialize database and verify Composio Gmail profile")
    sub.add_parser("sync-sent", help="Seed suppression list from historical karan@oxflow.studio sent emails")
    sub.add_parser("status", help="Show pipeline counts, daily warmup cap, and top drafted leads")
    sub.add_parser("scout", help="Run Agent 1 (Scout)")
    sub.add_parser("enrich", help="Run Agent 2 (Enricher)")
    sub.add_parser("strategize", help="Run Agent 3 (Strategist)")
    sub.add_parser("draft", help="Run Agent 4 (Copywriter)")
    sub.add_parser("monitor", help="Run Agent 5 inbox reply/bounce monitor")
    sub.add_parser("verify-queue", help="Run free SMTP RCPT TO verification across all drafted leads")

    p_send = sub.add_parser("send", help="Run Agent 5 rate-limited sender")
    p_send.add_argument("--dry-run", action="store_true")
    p_send.add_argument("--max", type=int, default=None)

    p_cycle = sub.add_parser("run-cycle", help="Run all 5 agents once")
    p_cycle.add_argument("--no-send", action="store_true")
    p_cycle.add_argument("--exa-queries", type=int, default=3)

    p_add = sub.add_parser("add-lead", help="Add a manual target website/company")
    p_add.add_argument("--company", required=True)
    p_add.add_argument("--url", required=True)
    p_add.add_argument("--email", default=None)
    p_add.add_argument("--signal", default="Manual target")

    sub.add_parser("daemon", help="Run the 24/7 background loop")
    sub.add_parser("dashboard", help="Run the local web dashboard (127.0.0.1:8787)")

    args = parser.parse_args(argv)
    init_db()

    if args.cmd == "init":
        prof = composio_gmail.get_profile()
        _print_json({"status": "ok", "composio_account": SETTINGS.composio_account, "gmail_profile": prof})
        return 0

    if args.cmd == "sync-sent":
        _print_json(sync_existing_gmail_suppression())
        return 0

    if args.cmd == "status":
        with get_conn() as conn:
            summary = get_pipeline_summary(conn)
            cap = get_effective_daily_limit(
                conn,
                SETTINGS.daily_send_limit,
                SETTINGS.daily_warmup_start,
                SETTINGS.warmup_increment_per_day,
                SETTINGS.max_daily_send_limit,
            )
            top = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, company_name, domain, contact_email, fit_score, playbook, status FROM leads ORDER BY fit_score DESC, id DESC LIMIT 12"
                ).fetchall()
            ]
            _print_json(
                {
                    "sender": SETTINGS.sender_email,
                    "composio_account": SETTINGS.composio_account,
                    "sent_today": get_daily_send_count(conn),
                    "daily_warmup_cap": cap,
                    "summary": summary,
                    "top_leads": top,
                }
            )
        return 0

    if args.cmd == "scout":
        _print_json(run_scout())
        return 0
    if args.cmd == "enrich":
        _print_json(run_enricher())
        return 0
    if args.cmd == "strategize":
        _print_json(run_strategist())
        return 0
    if args.cmd == "draft":
        _print_json(run_copywriter())
        return 0
    if args.cmd == "monitor":
        _print_json(run_monitor())
        return 0
    if args.cmd == "verify-queue":
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT id, company_name, contact_email FROM leads WHERE status IN ('qualified', 'drafted') AND contact_email IS NOT NULL"
            ).fetchall()
        results = []
        rejected = 0
        for r in rows:
            res = verify_email_deliverability(r["contact_email"], allow_catch_all=True)
            with get_conn() as conn:
                conn.execute(
                    "UPDATE leads SET smtp_status = ?, smtp_detail = ?, smtp_checked_at = ?, updated_at = ? WHERE id = ?",
                    (res.status, res.detail[:300], utcnow_iso(), utcnow_iso(), r["id"]),
                )
                if res.status in ("undeliverable", "invalid_syntax", "no_mx"):
                    rejected += 1
                    add_suppression(conn, r["contact_email"], "email", f"smtp_rejected:{res.status}")
                    conn.execute(
                        "UPDATE outreach_emails SET status = 'cancelled', error_message = ?, updated_at = ? WHERE lead_id = ? AND status = 'pending'",
                        (res.detail[:300], utcnow_iso(), r["id"]),
                    )
                    conn.execute(
                        "UPDATE leads SET status = 'disqualified', score_rationale = ?, updated_at = ? WHERE id = ?",
                        (f"SMTP rejected ({res.status}): {res.detail}", utcnow_iso(), r["id"]),
                    )
            results.append({"company": r["company_name"], "email": r["contact_email"], "status": res.status, "code": res.smtp_code, "deliverable": res.deliverable})
        _print_json({"checked": len(results), "rejected": rejected, "results": results})
        return 0
    if args.cmd == "send":
        _print_json(run_sender(dry_run=args.dry_run, max_to_send=args.max))
        return 0
    if args.cmd == "run-cycle":
        _print_json(run_cycle(do_send=not args.no_send, max_exa_queries=args.exa_queries))
        return 0
    if args.cmd == "add-lead":
        lid = ingest_manual_lead(
            company_name=args.company,
            website_url=args.url,
            raw_signal=args.signal,
            contact_email=args.email,
        )
        _print_json({"lead_id": lid})
        return 0
    if args.cmd == "daemon":
        run_daemon()
        return 0
    if args.cmd == "dashboard":
        serve_dashboard()
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())

"""Agent 5: Closer & Postmaster - Rate-limited sending, follow-ups, reply/bounce/opt-out monitor."""

from __future__ import annotations

import html
import random
import re
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any

from oxflow_os import composio_gmail, composio_outlook
from oxflow_os.config import SENDER_ACCOUNTS, SETTINGS
from oxflow_os.db import (
    add_suppression,
    get_conn,
    get_daily_send_count,
    get_effective_daily_limit,
    get_sender_daily_send_count,
    get_sender_effective_limit,
    is_suppressed,
    log_agent_run,
    utcnow_iso,
)
from oxflow_os.verifier import verify_email_deliverability

BOUNCE_MARKERS = ("mailer-daemon", "postmaster@", "delivery status notification", "address not found", "undeliverable", "550 5.1.1")
OPTOUT_MARKERS = (
    "unsubscribe",
    "stop emailing",
    "stop messaging",
    "remove me",
    "not interested",
    "no thanks",
    "no thank you",
    "no need",
    "don't contact",
    "do not contact",
    "don't email",
    "do not email",
    "take me off",
    "opt out",
    "opt-out",
    "please stop",
    "not looking",
    "not right now",
    "not at this time",
    "not a fit",
    "all set",
    "we're good",
    "we are good",
    "we already have",
    "we don't need",
    "we do not need",
    "decline",
)
_FREE_EMAIL_DOMAINS = {"gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "icloud.com", "proton.me", "protonmail.com", "aol.com"}
_NEGATIVE_LEAD_RE = re.compile(
    r"^\s*(?:(?:hi|hey|hello)\b[^,\n]{0,30},\s*)?(?:no|nope|nah|pass)(?:[.,!?\s]|$)",
    flags=re.IGNORECASE,
)
_NEGATIVE_LINE_RE = re.compile(r"(?m)^\s*(?:no|nope|nah)\s*[.!]?\s*$", flags=re.IGNORECASE)
_BENIGN_NO_RE = re.compile(r"\b(?:no\s+problem|no\s+worries|no\s+rush|no\s+doubt|no\s+issue)\b", flags=re.IGNORECASE)
OOO_MARKERS = (
    "out of office",
    "automatic reply",
    "auto-reply",
    "automated response",
    "this automated response",
    "automatic response to let you know",
    "message received -",
    "we've received your message",
    "we have received your message",
    "will be in touch shortly",
    "received your inquiry",
    "ticket has been created",
    "office is currently closed",
    "aim to get back to you",
    "on vacation",
    "away from my email",
    "+noreply@",
    "noreply@",
)
POSITIVE_MARKERS = ("interested", "let's talk", "lets talk", "book", "calendar", "call", "schedule", "sounds good", "tell me more", "pricing", "deck", "scope")


def _strip_quoted_reply(body: str) -> str:
    """Return only the top fresh reply text, excluding quoted thread history and footer text."""
    if not body:
        return ""
    text = re.sub(r"<[^>]+>", " ", body)
    lines: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith(">"):
            continue
        if re.match(r"^On .+wrote:\s*$", line, flags=re.I):
            break
        if re.match(r"^-{2,}\s*(?:Original Message|Forwarded message)\s*-{2,}", line, flags=re.I):
            break
        if re.match(r"^(?:From|Sent|To):\s+", line) and len(lines) > 0:
            break
        if line.startswith("________________________________"):
            break
        lines.append(line)
    return "\n".join(lines).strip()


def _is_negative_or_optout(subject: str, fresh_body: str) -> bool:
    subj_low = (subject or "").lower()
    body_low = (fresh_body or "").lower()
    text = f"{subj_low}\n{body_low}"
    if any(m in text for m in OPTOUT_MARKERS):
        return True
    cleaned = _BENIGN_NO_RE.sub("", fresh_body or "").strip()
    if _NEGATIVE_LEAD_RE.search(cleaned) or _NEGATIVE_LINE_RE.search(cleaned):
        return True
    return False


def _classify_reply(sender: str, subject: str, body: str) -> str:
    s_low = sender.lower()
    fresh = _strip_quoted_reply(body)
    text_full = f"{subject}\n{body}".lower()
    text_fresh = f"{subject}\n{fresh}".lower()
    if any(m in s_low or m in text_full for m in BOUNCE_MARKERS):
        return "bounce"
    if _is_negative_or_optout(subject, fresh):
        return "negative_optout"
    if any(m in text_fresh for m in OOO_MARKERS) or any(m in s_low for m in ("+noreply@", "noreply@")):
        return "ooo"
    if any(m in text_fresh for m in POSITIVE_MARKERS):
        return "hot_positive"
    return "neutral_question"


def sync_existing_gmail_suppression(*, max_results: int = 50) -> dict[str, Any]:
    """Seed suppression list from karan@oxflow.studio's historical outbound emails not tracked in active sequences."""
    started = utcnow_iso()
    messages = composio_gmail.fetch_emails(query="in:sent", max_results=max_results, include_payload=False)
    added = 0
    with get_conn() as conn:
        for msg in messages:
            to_addr = composio_gmail.extract_email_addr(msg.get("to"))
            if to_addr and to_addr != SETTINGS.sender_email.lower():
                active_lead = conn.execute(
                    "SELECT 1 FROM leads WHERE lower(contact_email) = ? AND status IN ('active_sequence', 'drafted', 'qualified', 'replied_hot') LIMIT 1",
                    (to_addr,),
                ).fetchone()
                if active_lead:
                    continue
                if not is_suppressed(conn, email=to_addr):
                    add_suppression(conn, to_addr, "email", "historical_sent_before_oxflow_os")
                    added += 1
        log_agent_run(conn, "Closer:SyncHistory", "ok", added, f"Synced {added} historical sent addresses to suppression list.", started)
    return {"synced_addresses": added}


def _match_bounced_lead(conn: Any, body: str) -> Any:
    """Extract emailed lead address from a mailer-daemon/postmaster DSN body and match its sent lead row."""
    if not body:
        return None
    sender_low = SETTINGS.sender_email.lower()
    candidates = []
    seen = set()
    for addr in re.findall(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}", body):
        low = addr.lower()
        if low == sender_low or low in seen:
            continue
        seen.add(low)
        candidates.append(low)
    if not candidates:
        return None
    placeholders = ",".join("?" for _ in candidates)
    return conn.execute(
        f"""
        SELECT l.* FROM leads l
        WHERE lower(l.contact_email) IN ({placeholders})
          AND EXISTS (
              SELECT 1 FROM outreach_emails oe
              WHERE oe.lead_id = l.id AND oe.status = 'sent'
          )
        ORDER BY l.updated_at DESC
        LIMIT 1
        """,
        candidates,
    ).fetchone()


def _match_optout_lead(conn: Any, subject: str, body: str) -> Any:
    """Match an unsubscribe or negative email to its lead even if sent from an alternate alias."""
    fresh = _strip_quoted_reply(body)
    if not _is_negative_or_optout(subject, fresh):
        return None
    blob = f"{subject}\n{fresh}".lower()
    sender_low = SETTINGS.sender_email.lower()
    addrs = [a.lower() for a in re.findall(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}", blob) if a.lower() != sender_low]
    if addrs:
        placeholders = ",".join("?" for _ in addrs)
        row = conn.execute(
            f"SELECT * FROM leads WHERE lower(contact_email) IN ({placeholders}) ORDER BY updated_at DESC LIMIT 1",
            addrs,
        ).fetchone()
        if row:
            return row
    m = re.search(r"unsubscribe\s*\(\s*([a-z0-9.\-]+\.[a-z]{2,})\s*\)", blob)
    if m:
        return conn.execute(
            "SELECT * FROM leads WHERE lower(domain) = ? ORDER BY updated_at DESC LIMIT 1",
            (m.group(1).strip().lower(),),
        ).fetchone()
    return None


def _build_unsubscribe_href(to_email: str, domain: str) -> str:
    if SETTINGS.unsubscribe_base_url:
        sep = "&" if "?" in SETTINGS.unsubscribe_base_url else "?"
        qs = urllib.parse.urlencode({"email": to_email, "domain": domain})
        return f"{SETTINGS.unsubscribe_base_url}{sep}{qs}"
    subj = urllib.parse.quote(f"Unsubscribe ({domain})")
    body = urllib.parse.quote(f"Please unsubscribe {to_email} from 0xFLOW emails.")
    return f"mailto:{SETTINGS.sender_email}?subject={subj}&body={body}"


def _render_outreach_html(plain_body: str, *, to_email: str, domain: str) -> str:
    """Render minimal plain-style HTML email with a clean clickable Unsubscribe button."""
    url_re = re.compile(r"(https?://[^\s<>]*[^\s<>.,;:!?\)\]])")

    def _format_line(line: str) -> str:
        escaped = html.escape(line)
        return url_re.sub(lambda m: f'<a href="{m.group(1)}" style="color:#2563eb;text-decoration:underline;">{m.group(1)}</a>', escaped)

    paragraphs: list[str] = []
    for block in plain_body.strip().split("\n\n"):
        lines_html = "<br>".join(_format_line(ln) for ln in block.splitlines())
        paragraphs.append(f'<p style="margin:0 0 12px 0;">{lines_html}</p>')

    unsub_href = html.escape(_build_unsubscribe_href(to_email, domain), quote=True)
    footer = (
        '<div style="margin-top:20px;padding-top:12px;border-top:1px solid #e5e7eb;">'
        f'<a href="{unsub_href}" style="display:inline-block;padding:5px 12px;font-size:12px;line-height:1.2;'
        'color:#6b7280;background-color:#f9fafb;border:1px solid #d1d5db;border-radius:6px;text-decoration:none;">'
        "Unsubscribe</a></div>"
    )
    return (
        '<div style="font-family:-apple-system,BlinkMacSystemFont,\'Segoe UI\',Roboto,Arial,sans-serif;'
        'font-size:14px;line-height:1.55;color:#111827;">'
        f"{''.join(paragraphs)}{footer}</div>"
    )


def run_monitor(*, max_results: int = 25) -> dict[str, Any]:
    """Poll all configured sender inboxes (Gmail + Outlook) for replies, bounces, and opt-outs."""
    started = utcnow_iso()
    messages: list[dict[str, Any]] = []
    for sender in SENDER_ACCOUNTS:
        try:
            if sender.provider == "outlook":
                messages.extend(
                    composio_outlook.fetch_messages(
                        folder_id="inbox",
                        top=max_results,
                        account=sender.account,
                    )
                )
            else:
                messages.extend(
                    composio_gmail.fetch_emails(
                        query="in:inbox",
                        max_results=max_results,
                        include_payload=True,
                        account=sender.account,
                    )
                )
        except Exception:
            continue

    own_emails = {s.email.strip().lower() for s in SENDER_ACCOUNTS}
    processed = 0
    hot_count = 0
    stopped_count = 0

    with get_conn() as conn:
        for msg in messages:
            msg_id = msg.get("messageId")
            if not msg_id:
                continue
            already = conn.execute("SELECT 1 FROM replies WHERE gmail_message_id = ?", (msg_id,)).fetchone()
            if already:
                continue

            sender_raw = msg.get("sender") or ""
            from_addr = composio_gmail.extract_email_addr(sender_raw) or sender_raw.lower()
            if from_addr in own_emails:
                continue

            thread_id = msg.get("threadId")
            subject = msg.get("subject") or ""
            body = msg.get("messageText") or msg.get("preview") or ""
            received_at = msg.get("messageTimestamp") or utcnow_iso()

            # Match against outreach_emails by threadId or leads by email/domain
            lead_row = None
            if thread_id:
                lead_row = conn.execute(
                    """
                    SELECT l.* FROM leads l
                    JOIN outreach_emails oe ON oe.lead_id = l.id
                    WHERE oe.gmail_thread_id = ?
                    LIMIT 1
                    """,
                    (thread_id,),
                ).fetchone()
            if not lead_row and "@" in from_addr:
                local_part, dom = from_addr.split("@", 1)
                is_automated_sender = any(
                    tok in local_part for tok in ("noreply", "no-reply", "donotreply", "do-not-reply", "notifications", "notify")
                )
                if not is_automated_sender:
                    lead_row = conn.execute(
                        """
                        SELECT l.* FROM leads l
                        WHERE (lower(l.contact_email) = ? OR lower(l.domain) = ?)
                          AND l.status IN ('active_sequence', 'completed', 'replied_hot', 'drafted')
                          AND EXISTS (
                              SELECT 1 FROM outreach_emails oe
                              WHERE oe.lead_id = l.id AND oe.status = 'sent'
                          )
                        LIMIT 1
                        """,
                        (from_addr, dom),
                    ).fetchone()

            is_dsn_sender = any(m in from_addr for m in ("mailer-daemon", "postmaster"))
            if not lead_row and is_dsn_sender:
                lead_row = _match_bounced_lead(conn, body)
            if not lead_row and not is_dsn_sender:
                lead_row = _match_optout_lead(conn, subject, body)
            if not lead_row and not is_dsn_sender:
                # Unrelated inbox mail (newsletters, notifications, etc.) -> record as unrelated so we don't re-scan
                conn.execute(
                    """
                    INSERT OR IGNORE INTO replies(
                        lead_id, gmail_message_id, gmail_thread_id, from_email, subject,
                        snippet, body_text, classification, received_at, created_at
                    ) VALUES (NULL, ?, ?, ?, ?, ?, ?, 'unrelated', ?, ?)
                    """,
                    (msg_id, thread_id, from_addr, subject, body[:240], body[:2000], received_at, utcnow_iso()),
                )
                continue

            processed += 1
            classification = _classify_reply(from_addr, subject, body)
            suggested = None
            if classification in ("hot_positive", "neutral_question"):
                hot_count += 1
                suggested = (
                    f"Thanks for getting back! Happy to walk through scope, timeline, and similar builds like Creator OS. "
                    f"You can pick a 20-min slot here: {SETTINGS.booking_url} — or share a few bullet points on what you're aiming to ship."
                )

            lead_id = int(lead_row["id"]) if lead_row else None
            conn.execute(
                """
                INSERT OR IGNORE INTO replies(
                    lead_id, gmail_message_id, gmail_thread_id, from_email, subject,
                    snippet, body_text, classification, suggested_reply, received_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lead_id,
                    msg_id,
                    thread_id,
                    from_addr,
                    subject,
                    body[:240],
                    body[:4000],
                    classification,
                    suggested,
                    received_at,
                    utcnow_iso(),
                ),
            )

            if lead_id is not None:
                now = utcnow_iso()
                lead_email = (lead_row["contact_email"] or "").strip().lower()
                lead_domain = (lead_row["domain"] or "").strip().lower()
                # Stop remaining followups across this lead and matching email/domain unless OOO
                if classification != "ooo":
                    conn.execute(
                        """
                        UPDATE outreach_emails SET status = 'cancelled', updated_at = ?
                        WHERE status = 'pending'
                          AND (
                              lead_id = ?
                              OR (? != '' AND lead_id IN (SELECT id FROM leads WHERE lower(contact_email) = ? OR lower(domain) = ?))
                          )
                        """,
                        (now, lead_id, lead_domain, lead_email, lead_domain),
                    )
                    stopped_count += 1

                if classification == "bounce":
                    conn.execute("UPDATE leads SET status = 'bounced', updated_at = ? WHERE id = ?", (now, lead_id))
                    if lead_email:
                        add_suppression(conn, lead_email, "email", "bounced")
                elif classification == "negative_optout":
                    conn.execute(
                        "UPDATE leads SET status = 'replied_negative', updated_at = ? WHERE id = ? OR (lower(domain) = ? AND status IN ('drafted','active_sequence','qualified'))",
                        (now, lead_id, lead_domain),
                    )
                    if lead_email:
                        add_suppression(conn, lead_email, "email", "opt_out")
                    if lead_domain:
                        add_suppression(conn, lead_domain, "domain", "opt_out")
                    if from_addr and from_addr != lead_email:
                        add_suppression(conn, from_addr, "email", "opt_out_sender")
                        if "@" in from_addr:
                            from_dom = from_addr.split("@", 1)[1].lower()
                            if from_dom not in _FREE_EMAIL_DOMAINS:
                                add_suppression(conn, from_dom, "domain", "opt_out_sender")
                elif classification in ("hot_positive", "neutral_question"):
                    conn.execute("UPDATE leads SET status = 'replied_hot', updated_at = ? WHERE id = ?", (now, lead_id))

        log_agent_run(
            conn,
            "Closer:Monitor",
            "ok",
            processed,
            f"Processed {processed} matched replies ({hot_count} hot/questions, {stopped_count} sequences stopped).",
            started,
        )

    return {"matched_replies": processed, "hot_or_question": hot_count}


def run_sender(*, dry_run: bool = False, max_to_send: int | None = None) -> dict[str, Any]:
    """Send due initial emails & thread follow-ups respecting daily warmup caps & spacing."""
    started = utcnow_iso()
    if not SETTINGS.auto_send and not dry_run:
        with get_conn() as conn:
            log_agent_run(conn, "Closer:Sender", "ok", 0, "AUTO_SEND is false; skipped sending.", started)
        return {"sent": 0, "reason": "auto_send_disabled"}

    total_sent = 0
    total_errors = 0
    total_sent_today = 0
    total_cap = 0
    per_sender: list[dict[str, Any]] = []
    for sender in SENDER_ACCOUNTS:
        res = _run_sender_for_account(
            sender=sender,
            max_to_send=max_to_send,
            dry_run=dry_run,
            started=started,
        )
        total_sent += res.get("sent", 0)
        total_errors += res.get("errors", 0)
        total_sent_today += res.get("sent_today", 0)
        total_cap += res.get("daily_cap", 0)
        per_sender.append({"email": sender.email, **res})

    with get_conn() as conn:
        summary = f"Sent {total_sent} emails ({total_errors} errors). Today's total: {total_sent_today}/{total_cap}."
        log_agent_run(conn, "Closer:Sender", "ok" if total_errors == 0 else "error", total_sent, summary, started)

    return {
        "sent": total_sent,
        "errors": total_errors,
        "sent_today": total_sent_today,
        "daily_cap": total_cap,
        "senders": per_sender,
    }


def _run_sender_for_account(
    *,
    sender: Any,
    max_to_send: int | None,
    dry_run: bool,
    started: str,
) -> dict[str, Any]:
    sender_email_low = sender.email.strip().lower()
    next_key = f"next_send_after_{sender_email_low}"

    with get_conn() as conn:
        sent_today = get_sender_daily_send_count(conn, sender.email)
        daily_cap = get_sender_effective_limit(
            conn,
            sender.email,
            sender.warmup_start,
            sender.warmup_increment,
            sender.max_daily_limit,
        )
        remaining_today = max(0, daily_cap - sent_today)
        if remaining_today == 0:
            return {"sent": 0, "errors": 0, "sent_today": sent_today, "daily_cap": daily_cap, "reason": "daily_cap_reached"}

        # Check spacing + randomized human jitter since last sent email for this sender
        next_allowed_row = conn.execute("SELECT value FROM kv_state WHERE key = ?", (next_key,)).fetchone()
        if not next_allowed_row and sender_email_low == SETTINGS.sender_email.strip().lower():
            next_allowed_row = conn.execute("SELECT value FROM kv_state WHERE key = 'next_send_after'").fetchone()
        if next_allowed_row and not dry_run:
            try:
                next_dt = datetime.fromisoformat(next_allowed_row["value"])
                now_dt = datetime.now(timezone.utc)
                if now_dt < next_dt:
                    wait_left = int((next_dt - now_dt).total_seconds())
                    return {"sent": 0, "errors": 0, "sent_today": sent_today, "daily_cap": daily_cap, "reason": f"warmup_gap_{wait_left}s"}
            except ValueError:
                pass

        last_sent = conn.execute(
            """
            SELECT sent_at FROM outreach_emails
            WHERE status = 'sent'
              AND COALESCE(lower(sender_email), ?) = ?
            ORDER BY sent_at DESC LIMIT 1
            """,
            (SETTINGS.sender_email.strip().lower(), sender_email_low),
        ).fetchone()
        if last_sent and last_sent["sent_at"] and not dry_run:
            try:
                last_dt = datetime.fromisoformat(last_sent["sent_at"])
                elapsed = (datetime.now(timezone.utc) - last_dt).total_seconds()
                if elapsed < sender.min_seconds_between_sends:
                    wait_left = int(sender.min_seconds_between_sends - elapsed)
                    return {"sent": 0, "errors": 0, "sent_today": sent_today, "daily_cap": daily_cap, "reason": f"cooldown_{wait_left}s"}
            except ValueError:
                pass

        limit = min(remaining_today, max_to_send or SETTINGS.max_sends_per_tick)
        candidate_limit = max(limit * 12, 20)
        now = utcnow_iso()
        due_rows = conn.execute(
            """
            SELECT oe.*, l.contact_email, l.domain, l.company_name, l.fit_score,
                   l.status AS lead_status, l.smtp_status
            FROM outreach_emails oe
            JOIN leads l ON l.id = oe.lead_id
            WHERE oe.status = 'pending'
              AND oe.scheduled_for IS NOT NULL
              AND oe.scheduled_for <= ?
              AND l.status IN ('drafted', 'active_sequence')
              AND l.contact_email IS NOT NULL
              AND l.mx_valid = 1
              AND (oe.step_number = 1 OR COALESCE(oe.sender_account, ?) = ?)
            ORDER BY
              oe.step_number DESC,
              CASE l.source
                WHEN 'treg_search' THEN 1
                WHEN 'csv_import' THEN 2
                ELSE 3
              END ASC,
              CASE l.smtp_status
                WHEN 'deliverable' THEN 1
                WHEN 'catch_all' THEN 2
                WHEN 'mx_ip_policy' THEN 3
                ELSE 4
              END ASC,
              l.fit_score DESC,
              oe.id ASC
            LIMIT ?
            """,
            (now, SETTINGS.composio_account, sender.account, candidate_limit),
        ).fetchall()

    sent_count = 0
    errors = 0

    for row in due_rows:
        if sent_count >= limit:
            break
        to_email = row["contact_email"].strip().lower()
        domain = row["domain"].strip().lower()
        step = int(row["step_number"])

        with get_conn() as conn:
            # Guardrail 1: Suppression list (email or domain)
            if is_suppressed(conn, email=to_email, domain=domain):
                conn.execute(
                    "UPDATE outreach_emails SET status = 'cancelled', updated_at = ? WHERE lead_id = ? AND status = 'pending'",
                    (utcnow_iso(), row["lead_id"]),
                )
                conn.execute("UPDATE leads SET status = 'suppressed', updated_at = ? WHERE id = ?", (utcnow_iso(), row["lead_id"]))
                continue

            # Guardrail 2: Zero-repeat check across entire local send history (by email or domain) for Step 1
            if step == 1:
                dup = conn.execute(
                    """
                    SELECT 1 FROM outreach_emails oe
                    JOIN leads l ON l.id = oe.lead_id
                    WHERE oe.status = 'sent'
                      AND (lower(l.contact_email) = ? OR lower(l.domain) = ?)
                    LIMIT 1
                    """,
                    (to_email, domain),
                ).fetchone()
                if dup:
                    add_suppression(conn, to_email, "email", "zero_repeat_local_history")
                    conn.execute(
                        "UPDATE outreach_emails SET status = 'cancelled', updated_at = ? WHERE lead_id = ? AND status = 'pending'",
                        (utcnow_iso(), row["lead_id"]),
                    )
                    conn.execute("UPDATE leads SET status = 'suppressed', updated_at = ? WHERE id = ?", (utcnow_iso(), row["lead_id"]))
                    continue

        if dry_run:
            sent_count += 1
            continue

        # Guardrail 2b: Before sending ANY follow-up (Step 2/3), poll live inbox so recent unsubscribes/no replies never get followed up
        if step > 1:
            try:
                run_monitor(max_results=15)
            except Exception:
                pass
            with get_conn() as conn:
                fresh_state = conn.execute(
                    "SELECT l.status AS lead_status, oe.status AS email_status FROM outreach_emails oe JOIN leads l ON l.id = oe.lead_id WHERE oe.id = ?",
                    (row["id"],),
                ).fetchone()
                has_non_ooo_reply = conn.execute(
                    "SELECT 1 FROM replies WHERE lead_id = ? AND classification != 'ooo' LIMIT 1",
                    (row["lead_id"],),
                ).fetchone()
                if (
                    not fresh_state
                    or fresh_state["email_status"] != "pending"
                    or fresh_state["lead_status"] not in ("drafted", "active_sequence")
                    or has_non_ooo_reply
                    or is_suppressed(conn, email=to_email, domain=domain)
                ):
                    conn.execute(
                        "UPDATE outreach_emails SET status = 'cancelled', updated_at = ? WHERE lead_id = ? AND status = 'pending'",
                        (utcnow_iso(), row["lead_id"]),
                    )
                    continue

        # Guardrail 3: Live Gmail Sent check before Step 1 so we never repeat an email sent manually or earlier
        if step == 1 and sender.provider == "gmail":
            try:
                prior_sent = composio_gmail.fetch_emails(
                    query=f"in:sent to:{to_email}",
                    max_results=1,
                    include_payload=False,
                    account=sender.account,
                )
                if prior_sent:
                    with get_conn() as conn:
                        add_suppression(conn, to_email, "email", "zero_repeat_live_gmail_sent")
                        conn.execute(
                            "UPDATE outreach_emails SET status = 'cancelled', updated_at = ? WHERE lead_id = ? AND status = 'pending'",
                            (utcnow_iso(), row["lead_id"]),
                        )
                        conn.execute("UPDATE leads SET status = 'suppressed', updated_at = ? WHERE id = ?", (utcnow_iso(), row["lead_id"]))
                    continue
            except Exception:
                pass

            # Guardrail 4: Free live SMTP RCPT TO verification right before sending!
            v_res = verify_email_deliverability(to_email, allow_catch_all=True)
            with get_conn() as conn:
                conn.execute(
                    "UPDATE leads SET smtp_status = ?, smtp_detail = ?, smtp_checked_at = ?, updated_at = ? WHERE id = ?",
                    (v_res.status, v_res.detail[:300], utcnow_iso(), utcnow_iso(), row["lead_id"]),
                )
                if v_res.status in ("undeliverable", "invalid_syntax", "no_mx"):
                    add_suppression(conn, to_email, "email", f"smtp_rejected:{v_res.status}")
                    conn.execute(
                        "UPDATE outreach_emails SET status = 'cancelled', error_message = ?, updated_at = ? WHERE lead_id = ? AND status = 'pending'",
                        (v_res.detail[:300], utcnow_iso(), row["lead_id"]),
                    )
                    conn.execute(
                        "UPDATE leads SET status = 'disqualified', score_rationale = ?, updated_at = ? WHERE id = ?",
                        (f"Rejected pre-send ({v_res.status}): {v_res.detail}", utcnow_iso(), row["lead_id"]),
                    )
                    continue
                if not v_res.deliverable:
                    # temp_unavailable (greylisting/timeout): defer 2 hours and move to next verified candidate
                    defer_iso = (datetime.now(timezone.utc) + timedelta(hours=2)).replace(microsecond=0).isoformat()
                    conn.execute(
                        "UPDATE outreach_emails SET scheduled_for = ?, updated_at = ? WHERE id = ?",
                        (defer_iso, utcnow_iso(), row["id"]),
                    )
                    continue

        if sent_count > 0:
            time.sleep(min(30, SETTINGS.min_seconds_between_sends))

        use_html = SETTINGS.include_unsubscribe_button
        outgoing_body = (
            _render_outreach_html(row["body"], to_email=to_email, domain=domain)
            if use_html
            else row["body"]
        )

        try:
            if sender.provider == "outlook":
                if step == 1:
                    resp = composio_outlook.send_email(
                        to=to_email,
                        subject=row["subject"],
                        body=outgoing_body,
                        is_html=use_html,
                        account=sender.account,
                    )
                else:
                    with get_conn() as conn:
                        step1 = conn.execute(
                            "SELECT gmail_message_id FROM outreach_emails WHERE lead_id = ? AND step_number = 1",
                            (row["lead_id"],),
                        ).fetchone()
                        step1_msg_id = step1["gmail_message_id"] if step1 else None

                    if step1_msg_id and not str(step1_msg_id).startswith("outlook-"):
                        resp = composio_outlook.reply_to_email(
                            message_id=str(step1_msg_id),
                            comment=outgoing_body,
                            is_html=use_html,
                            account=sender.account,
                        )
                    else:
                        resp = composio_outlook.send_email(
                            to=to_email,
                            subject=row["subject"],
                            body=outgoing_body,
                            is_html=use_html,
                            account=sender.account,
                        )
                thread_id = resp.get("conversationId") or resp.get("threadId")
                msg_id = resp.get("id") or "outlook-202"
            else:
                if step == 1:
                    resp = composio_gmail.send_email(
                        to=to_email,
                        subject=row["subject"],
                        body=outgoing_body,
                        from_email=sender.email,
                        is_html=use_html,
                        account=sender.account,
                    )
                else:
                    with get_conn() as conn:
                        step1 = conn.execute(
                            "SELECT gmail_thread_id FROM outreach_emails WHERE lead_id = ? AND step_number = 1",
                            (row["lead_id"],),
                        ).fetchone()
                        thread_id = step1["gmail_thread_id"] if step1 else None

                    if thread_id:
                        resp = composio_gmail.reply_to_thread(
                            thread_id=thread_id,
                            to=to_email,
                            body=outgoing_body,
                            is_html=use_html,
                            account=sender.account,
                        )
                    else:
                        resp = composio_gmail.send_email(
                            to=to_email,
                            subject=row["subject"],
                            body=outgoing_body,
                            from_email=sender.email,
                            is_html=use_html,
                            account=sender.account,
                        )
                thread_id = resp.get("threadId") or resp.get("thread_id")
                msg_id = resp.get("id") or resp.get("messageId") or resp.get("message_id")

            sent_ts = datetime.now(timezone.utc).replace(microsecond=0)
            sent_iso = sent_ts.isoformat()

            with get_conn() as conn:
                conn.execute(
                    """
                    UPDATE outreach_emails
                    SET status = 'sent', sent_at = ?, gmail_thread_id = COALESCE(?, gmail_thread_id),
                        gmail_message_id = ?, sender_account = ?, sender_email = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (sent_iso, thread_id, msg_id, sender.account, sender.email, sent_iso, row["id"]),
                )
                if step == 1:
                    f1 = (sent_ts + timedelta(days=SETTINGS.followup_1_days)).isoformat()
                    f2 = (sent_ts + timedelta(days=SETTINGS.followup_2_days)).isoformat()
                    conn.execute(
                        "UPDATE outreach_emails SET scheduled_for = ?, sender_account = ?, sender_email = ?, updated_at = ? WHERE lead_id = ? AND step_number = 2 AND status = 'pending'",
                        (f1, sender.account, sender.email, sent_iso, row["lead_id"]),
                    )
                    conn.execute(
                        "UPDATE outreach_emails SET scheduled_for = ?, sender_account = ?, sender_email = ?, updated_at = ? WHERE lead_id = ? AND step_number = 3 AND status = 'pending'",
                        (f2, sender.account, sender.email, sent_iso, row["lead_id"]),
                    )
                    conn.execute(
                        "UPDATE leads SET status = 'active_sequence', updated_at = ? WHERE id = ?",
                        (sent_iso, row["lead_id"]),
                    )
                elif step >= 3:
                    conn.execute(
                        "UPDATE leads SET status = 'completed', updated_at = ? WHERE id = ?",
                        (sent_iso, row["lead_id"]),
                    )
                    add_suppression(conn, to_email, "email", "sequence_completed")
                # Schedule next human-like jittered send window: min_seconds_between_sends + 1..15 min random gap
                jitter_sec = sender.min_seconds_between_sends + random.randint(60, 900)
                next_after = (sent_ts + timedelta(seconds=jitter_sec)).isoformat()
                conn.execute(
                    "INSERT OR REPLACE INTO kv_state(key, value, updated_at) VALUES (?, ?, ?)",
                    (next_key, next_after, sent_iso),
                )
            if sender.provider == "gmail" and msg_id and SETTINGS.gmail_outreach_label:
                try:
                    lbl_id = composio_gmail.ensure_label(SETTINGS.gmail_outreach_label, account=sender.account)
                    composio_gmail.add_label_to_message(str(msg_id), lbl_id, account=sender.account)
                except Exception:
                    pass
            sent_count += 1
        except Exception as exc:
            err_str = str(exc)
            errors += 1
            err_low = err_str.lower()
            is_transient = any(
                marker in err_low
                for marker in (
                    "etimeout",
                    "etimedout",
                    "econnreset",
                    "eai_again",
                    "enotfound",
                    "socket hang up",
                    "httpservererror",
                    "service unavailable",
                    "timed out",
                    "timeout",
                    "429",
                    "502",
                    "503",
                    "504",
                )
            )
            with get_conn() as conn:
                if "401 Unauthorized" in err_str or "Unauthorized" in err_str:
                    # Keep email pending when auth expires instead of marking failed permanently
                    conn.execute(
                        "UPDATE outreach_emails SET error_message = ?, updated_at = ? WHERE id = ?",
                        (err_str[:400], utcnow_iso(), row["id"]),
                    )
                    log_agent_run(conn, "Closer:Sender", "error", sent_count, "Composio auth expired (401 Unauthorized) — run `composio login`.", started)
                    return {"sent": sent_count, "errors": errors, "reason": "composio_auth_expired_401"}
                if is_transient:
                    # Keep email pending on transient network/Composio hiccups and defer 20 minutes
                    defer_iso = (datetime.now(timezone.utc) + timedelta(minutes=20)).replace(microsecond=0).isoformat()
                    conn.execute(
                        "UPDATE outreach_emails SET scheduled_for = ?, error_message = ?, updated_at = ? WHERE id = ?",
                        (defer_iso, err_str[:400], utcnow_iso(), row["id"]),
                    )
                    log_agent_run(conn, "Closer:Sender", "error", sent_count, f"Transient send error (deferred 20m): {err_str[:180]}", started)
                    return {"sent": sent_count, "errors": errors, "reason": "transient_network_error"}
                conn.execute(
                    "UPDATE outreach_emails SET status = 'failed', error_message = ?, updated_at = ? WHERE id = ?",
                    (err_str[:400], utcnow_iso(), row["id"]),
                )

    with get_conn() as conn:
        summary = f"Sent {sent_count} emails ({errors} errors). Today's total: {sent_today + sent_count}/{daily_cap}."
        log_agent_run(conn, "Closer:Sender", "ok" if errors == 0 else "error", sent_count, summary, started)

    return {"sent": sent_count, "errors": errors, "sent_today": sent_today + sent_count, "daily_cap": daily_cap}

"""Persistence layer for 0xFLOW Outreach OS (SQLite or Postgres via DATABASE_URL)."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from oxflow_os.config import DATA_DIR, DB_PATH

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def today_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    source_url TEXT,
    company_name TEXT NOT NULL,
    domain TEXT NOT NULL UNIQUE,
    website_url TEXT,
    contact_name TEXT,
    contact_role TEXT,
    contact_email TEXT,
    email_confidence TEXT DEFAULT 'unknown',
    mx_valid INTEGER DEFAULT 0,
    mx_records TEXT,
    smtp_status TEXT DEFAULT 'unchecked',
    smtp_detail TEXT,
    smtp_checked_at TEXT,
    location TEXT,
    raw_signal TEXT,
    enrichment_json TEXT,
    pain_summary TEXT,
    playbook TEXT,
    case_study TEXT,
    fit_score INTEGER DEFAULT 0,
    score_rationale TEXT,
    status TEXT NOT NULL DEFAULT 'discovered',
    -- statuses: discovered -> enriched -> qualified -> drafted -> active_sequence -> completed -> replied_hot -> replied_negative -> bounced -> disqualified -> suppressed
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_leads_status ON leads(status);
CREATE INDEX IF NOT EXISTS idx_leads_score ON leads(fit_score DESC);
CREATE INDEX IF NOT EXISTS idx_leads_email ON leads(contact_email);

CREATE TABLE IF NOT EXISTS outreach_emails (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    step_number INTEGER NOT NULL, -- 1 = initial, 2 = followup 1, 3 = followup 2
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', -- pending -> approved -> sent -> cancelled -> failed
    scheduled_for TEXT,
    sent_at TEXT,
    gmail_thread_id TEXT,
    gmail_message_id TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(lead_id, step_number)
);

CREATE INDEX IF NOT EXISTS idx_outreach_status_sched ON outreach_emails(status, scheduled_for);

CREATE TABLE IF NOT EXISTS replies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id INTEGER REFERENCES leads(id) ON DELETE SET NULL,
    gmail_message_id TEXT NOT NULL UNIQUE,
    gmail_thread_id TEXT,
    from_email TEXT NOT NULL,
    subject TEXT,
    snippet TEXT,
    body_text TEXT,
    classification TEXT NOT NULL, -- hot_positive, neutral_question, ooo, negative_optout, bounce, unrelated
    suggested_reply TEXT,
    handled INTEGER DEFAULT 0,
    received_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS suppression_list (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    value TEXT NOT NULL UNIQUE, -- email or domain
    kind TEXT NOT NULL,         -- email | domain
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_name TEXT NOT NULL,
    status TEXT NOT NULL, -- ok | error
    items_processed INTEGER DEFAULT 0,
    summary TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kv_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


PG_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS leads (
    id SERIAL PRIMARY KEY,
    source TEXT NOT NULL,
    source_url TEXT,
    company_name TEXT NOT NULL,
    domain TEXT NOT NULL UNIQUE,
    website_url TEXT,
    contact_name TEXT,
    contact_role TEXT,
    contact_email TEXT,
    email_confidence TEXT DEFAULT 'unknown',
    mx_valid INTEGER DEFAULT 0,
    mx_records TEXT,
    smtp_status TEXT DEFAULT 'unchecked',
    smtp_detail TEXT,
    smtp_checked_at TEXT,
    location TEXT,
    raw_signal TEXT,
    enrichment_json TEXT,
    pain_summary TEXT,
    playbook TEXT,
    case_study TEXT,
    fit_score INTEGER DEFAULT 0,
    score_rationale TEXT,
    status TEXT NOT NULL DEFAULT 'discovered',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_leads_status ON leads(status);
CREATE INDEX IF NOT EXISTS idx_leads_score ON leads(fit_score DESC);
CREATE INDEX IF NOT EXISTS idx_leads_email ON leads(contact_email);

CREATE TABLE IF NOT EXISTS outreach_emails (
    id SERIAL PRIMARY KEY,
    lead_id INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    step_number INTEGER NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    scheduled_for TEXT,
    sent_at TEXT,
    gmail_thread_id TEXT,
    gmail_message_id TEXT,
    error_message TEXT,
    sender_account TEXT,
    sender_email TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(lead_id, step_number)
);

CREATE INDEX IF NOT EXISTS idx_outreach_status_sched ON outreach_emails(status, scheduled_for);

CREATE TABLE IF NOT EXISTS replies (
    id SERIAL PRIMARY KEY,
    lead_id INTEGER REFERENCES leads(id) ON DELETE SET NULL,
    gmail_message_id TEXT NOT NULL UNIQUE,
    gmail_thread_id TEXT,
    from_email TEXT NOT NULL,
    subject TEXT,
    snippet TEXT,
    body_text TEXT,
    classification TEXT NOT NULL,
    suggested_reply TEXT,
    handled INTEGER DEFAULT 0,
    received_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS suppression_list (
    id SERIAL PRIMARY KEY,
    value TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_runs (
    id SERIAL PRIMARY KEY,
    agent_name TEXT NOT NULL,
    status TEXT NOT NULL,
    items_processed INTEGER DEFAULT 0,
    summary TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kv_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

_PG_INITIALIZED = False


def _translate_sql(sql: str) -> tuple[str, bool]:
    """Translate SQLite-style SQL to Postgres-compatible SQL."""
    s = sql.strip()
    is_insert = bool(re.match(r"^INSERT\b", s, re.IGNORECASE))
    has_or_ignore = bool(re.match(r"^INSERT\s+OR\s+IGNORE\b", s, re.IGNORECASE))
    if has_or_ignore:
        s = re.sub(r"^INSERT\s+OR\s+IGNORE\b", "INSERT", s, count=1, flags=re.IGNORECASE)
        if "ON CONFLICT" not in s.upper():
            s = s.rstrip(";") + " ON CONFLICT DO NOTHING"
    s = s.replace("?", "%s")
    s = re.sub(r"\bsubstr\(\s*(sent_at|created_at|updated_at)\s*,", r"substr(\1::text,", s, flags=re.IGNORECASE)
    wants_returning = is_insert and not has_or_ignore and "RETURNING" not in s.upper()
    if wants_returning and not re.search(r"INTO\s+kv_state\b", s, re.IGNORECASE):
        s = s.rstrip(";") + " RETURNING id"
    else:
        wants_returning = False
    return s, wants_returning


class _PgCursorWrapper:
    def __init__(self, cur: Any, lastrowid: int | None = None) -> None:
        self._cur = cur
        self.lastrowid = lastrowid

    def fetchone(self) -> Any:
        return self._cur.fetchone()

    def fetchall(self) -> list[Any]:
        return self._cur.fetchall()

    def __iter__(self) -> Iterator[Any]:
        return iter(self._cur)


class _PgConnWrapper:
    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def execute(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> _PgCursorWrapper:
        pg_sql, wants_returning = _translate_sql(sql)
        cur = self._conn.execute(pg_sql, params)
        lastrowid = None
        if wants_returning:
            row = cur.fetchone()
            if row is not None:
                lastrowid = row["id"]
        return _PgCursorWrapper(cur, lastrowid=lastrowid)

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()


def init_db() -> None:
    global _PG_INITIALIZED
    db_url = os.getenv("DATABASE_URL", "").strip()
    if db_url:
        if _PG_INITIALIZED:
            return
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(db_url, row_factory=dict_row) as conn:
            for stmt in [s.strip() for s in PG_SCHEMA_SQL.split(";") if s.strip()]:
                conn.execute(stmt)
            now = utcnow_iso()
            conn.execute(
                "INSERT INTO kv_state(key, value, updated_at) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                ("warmup_start_date", today_utc(), now),
            )
            conn.commit()
        _PG_INITIALIZED = True
        return

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH, timeout=30.0) as conn:
        conn.executescript(SCHEMA_SQL)
        existing_cols = {r[1] for r in conn.execute("PRAGMA table_info(leads)").fetchall()}
        for col, col_def in (
            ("smtp_status", "TEXT DEFAULT 'unchecked'"),
            ("smtp_detail", "TEXT"),
            ("smtp_checked_at", "TEXT"),
        ):
            if col not in existing_cols:
                conn.execute(f"ALTER TABLE leads ADD COLUMN {col} {col_def}")
        outreach_cols = {r[1] for r in conn.execute("PRAGMA table_info(outreach_emails)").fetchall()}
        for col, col_def in (
            ("sender_account", "TEXT"),
            ("sender_email", "TEXT"),
        ):
            if col not in outreach_cols:
                conn.execute(f"ALTER TABLE outreach_emails ADD COLUMN {col} {col_def}")
        now = utcnow_iso()
        conn.execute(
            "INSERT OR IGNORE INTO kv_state(key, value, updated_at) VALUES (?, ?, ?)",
            ("warmup_start_date", today_utc(), now),
        )
        conn.commit()


@contextmanager
def get_conn() -> Iterator[Any]:
    init_db()
    db_url = os.getenv("DATABASE_URL", "").strip()
    if db_url:
        import psycopg
        from psycopg.rows import dict_row

        conn = psycopg.connect(db_url, row_factory=dict_row)
        try:
            yield _PgConnWrapper(conn)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return

    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def is_suppressed(conn: sqlite3.Connection, email: str | None = None, domain: str | None = None) -> bool:
    checks: list[str] = []
    if email:
        checks.append(email.strip().lower())
        if "@" in email:
            checks.append(email.strip().lower().split("@", 1)[1])
    if domain:
        checks.append(domain.strip().lower())
    if not checks:
        return False
    placeholders = ",".join("?" for _ in checks)
    row = conn.execute(
        f"SELECT 1 FROM suppression_list WHERE lower(value) IN ({placeholders}) LIMIT 1",
        checks,
    ).fetchone()
    return row is not None


def add_suppression(conn: sqlite3.Connection, value: str, kind: str, reason: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO suppression_list(value, kind, reason, created_at) VALUES (?, ?, ?, ?)",
        (value.strip().lower(), kind, reason, utcnow_iso()),
    )


def log_agent_run(
    conn: sqlite3.Connection,
    agent_name: str,
    status: str,
    items_processed: int,
    summary: str,
    started_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO agent_runs(agent_name, status, items_processed, summary, started_at, finished_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (agent_name, status, items_processed, summary, started_at, utcnow_iso()),
    )


def upsert_lead(
    conn: sqlite3.Connection,
    *,
    source: str,
    source_url: str | None,
    company_name: str,
    domain: str,
    website_url: str | None,
    raw_signal: str,
    contact_name: str | None = None,
    contact_role: str | None = None,
    contact_email: str | None = None,
    location: str | None = None,
) -> tuple[int | None, bool]:
    domain_clean = domain.strip().lower().removeprefix("www.")
    if not domain_clean or is_suppressed(conn, email=contact_email, domain=domain_clean):
        return None, False

    existing = conn.execute("SELECT id, raw_signal FROM leads WHERE domain = ?", (domain_clean,)).fetchone()
    now = utcnow_iso()
    if existing:
        # Append new signal if unique
        old_sig = existing["raw_signal"] or ""
        if raw_signal and raw_signal[:80] not in old_sig:
            merged = (old_sig + "\n---\n" + raw_signal).strip()
            conn.execute(
                "UPDATE leads SET raw_signal = ?, updated_at = ? WHERE id = ?",
                (merged[:4000], now, existing["id"]),
            )
        return int(existing["id"]), False

    cur = conn.execute(
        """
        INSERT INTO leads(
            source, source_url, company_name, domain, website_url,
            contact_name, contact_role, contact_email, location,
            raw_signal, status, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'discovered', ?, ?)
        """,
        (
            source,
            source_url,
            company_name.strip()[:160],
            domain_clean,
            website_url,
            contact_name,
            contact_role,
            contact_email.lower() if contact_email else None,
            location,
            raw_signal[:4000],
            now,
            now,
        ),
    )
    return int(cur.lastrowid), True


def get_daily_send_count(conn: sqlite3.Connection, day: str | None = None) -> int:
    target_day = day or today_utc()
    row = conn.execute(
        "SELECT COUNT(*) AS c FROM outreach_emails WHERE status = 'sent' AND substr(sent_at, 1, 10) = ?",
        (target_day,),
    ).fetchone()
    return int(row["c"]) if row else 0


def get_sender_daily_send_count(conn: sqlite3.Connection, sender_email: str, day: str | None = None) -> int:
    target_day = day or today_utc()
    row = conn.execute(
        """
        SELECT COUNT(*) AS c FROM outreach_emails
        WHERE status = 'sent'
          AND substr(sent_at, 1, 10) = ?
          AND COALESCE(lower(sender_email), 'karan@oxflow.studio') = ?
        """,
        (target_day, sender_email.strip().lower()),
    ).fetchone()
    return int(row["c"]) if row else 0


def get_sender_effective_limit(
    conn: sqlite3.Connection,
    sender_email: str,
    warmup_start: int,
    increment: int,
    max_limit: int,
) -> int:
    if sender_email.strip().lower() == "karan@oxflow.studio":
        return get_effective_daily_limit(conn, max_limit, warmup_start, increment, max_limit)
    key = f"warmup_start_{sender_email.strip().lower()}"
    row = conn.execute("SELECT value FROM kv_state WHERE key = ?", (key,)).fetchone()
    if not row:
        conn.execute(
            "INSERT OR IGNORE INTO kv_state(key, value, updated_at) VALUES (?, ?, ?)",
            (key, today_utc(), utcnow_iso()),
        )
        return min(warmup_start, max_limit)
    try:
        start = datetime.strptime(row["value"], "%Y-%m-%d").date()
        days = max(0, (datetime.now(timezone.utc).date() - start).days)
        return min(max_limit, warmup_start + days * increment)
    except ValueError:
        return min(warmup_start, max_limit)


def get_effective_daily_limit(conn: sqlite3.Connection, configured_limit: int, warmup_start: int, increment: int, max_limit: int) -> int:
    row = conn.execute("SELECT value FROM kv_state WHERE key = 'warmup_start_date'").fetchone()
    if not row:
        return min(configured_limit, max_limit)
    try:
        start_dt = datetime.strptime(row["value"], "%Y-%m-%d").date()
        days_active = max(0, (datetime.now(timezone.utc).date() - start_dt).days)
    except ValueError:
        days_active = 0
    warmed = warmup_start + days_active * increment
    return min(configured_limit, warmed, max_limit)


def get_pipeline_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for row in conn.execute("SELECT status, COUNT(*) AS c FROM leads GROUP BY status"):
        counts[row["status"]] = int(row["c"])
    emails_sent_today = get_daily_send_count(conn)
    total_sent = conn.execute("SELECT COUNT(*) AS c FROM outreach_emails WHERE status = 'sent'").fetchone()["c"]
    pending_sends = conn.execute("SELECT COUNT(*) AS c FROM outreach_emails WHERE status = 'pending'").fetchone()["c"]
    hot_replies = conn.execute("SELECT COUNT(*) AS c FROM replies WHERE classification = 'hot_positive'").fetchone()["c"]
    suppressed = conn.execute("SELECT COUNT(*) AS c FROM suppression_list").fetchone()["c"]
    return {
        "lead_counts": counts,
        "total_leads": sum(counts.values()),
        "emails_sent_today": int(emails_sent_today),
        "total_emails_sent": int(total_sent),
        "pending_emails": int(pending_sends),
        "hot_replies": int(hot_replies),
        "suppressed_count": int(suppressed),
    }


def json_dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)

"""Built-in web dashboard (127.0.0.1:8787) for 0xFLOW Outreach OS."""

from __future__ import annotations

import html
import json
import threading
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from oxflow_os.agents import (
    ingest_manual_lead,
    run_copywriter,
    run_enricher,
    run_monitor,
    run_scout,
    run_sender,
    run_strategist,
)
from oxflow_os.config import SETTINGS
from oxflow_os.db import (
    add_suppression,
    get_conn,
    get_daily_send_count,
    get_effective_daily_limit,
    get_pipeline_summary,
    init_db,
    utcnow_iso,
)


def _render_dashboard_html() -> str:
    with get_conn() as conn:
        summary = get_pipeline_summary(conn)
        sent_today = get_daily_send_count(conn)
        daily_cap = get_effective_daily_limit(
            conn,
            SETTINGS.daily_send_limit,
            SETTINGS.daily_warmup_start,
            SETTINGS.warmup_increment_per_day,
            SETTINGS.max_daily_send_limit,
        )
        replies = conn.execute(
            """
            SELECT r.*, l.company_name, l.domain
            FROM replies r
            LEFT JOIN leads l ON l.id = r.lead_id
            WHERE r.classification != 'unrelated'
            ORDER BY r.received_at DESC
            LIMIT 25
            """
        ).fetchall()
        leads = conn.execute(
            """
            SELECT l.*,
                   (SELECT subject FROM outreach_emails oe WHERE oe.lead_id = l.id AND oe.step_number = 1) AS subj1,
                   (SELECT body FROM outreach_emails oe WHERE oe.lead_id = l.id AND oe.step_number = 1) AS body1,
                   (SELECT status FROM outreach_emails oe WHERE oe.lead_id = l.id AND oe.step_number = 1) AS status1
            FROM leads l
            WHERE l.status NOT IN ('disqualified')
            ORDER BY
              CASE l.status
                WHEN 'replied_hot' THEN 1
                WHEN 'active_sequence' THEN 2
                WHEN 'drafted' THEN 3
                WHEN 'qualified' THEN 4
                ELSE 5
              END,
              l.fit_score DESC,
              l.id DESC
            LIMIT 60
            """
        ).fetchall()
        runs = conn.execute(
            "SELECT * FROM agent_runs ORDER BY id DESC LIMIT 20"
        ).fetchall()

    counts = summary["lead_counts"]

    def esc(val: Any) -> str:
        return html.escape("" if val is None else str(val))

    replies_rows = "".join(
        f"""
        <tr>
          <td><span class="badge badge-{esc(r['classification'])}">{esc(r['classification'])}</span></td>
          <td><strong>{esc(r['company_name'] or r['from_email'])}</strong><br><small>{esc(r['from_email'])}</small></td>
          <td><strong>{esc(r['subject'])}</strong><br><small>{esc((r['snippet'] or '')[:160])}</small></td>
          <td><small>{esc(r['suggested_reply'] or '-')}</small></td>
          <td><small>{esc(r['received_at'][:19])}</small></td>
        </tr>
        """
        for r in replies
    ) or "<tr><td colspan='5' class='muted'>No matched prospect replies yet. Closer:Monitor polls karan@oxflow.studio continuously.</td></tr>"

    lead_rows = "".join(
        f"""
        <tr>
          <td><strong>{esc(l['fit_score'])}</strong></td>
          <td>
            <strong>{esc(l['company_name'])}</strong><br>
            <a href="https://{esc(l['domain'])}" target="_blank">{esc(l['domain'])}</a><br>
            <small class="muted">{esc(l['source'])}</small>
          </td>
          <td>{esc(l['contact_email'] or '-')}<br><small class="muted">MX:{'OK' if l['mx_valid'] else 'NO'} · SMTP:{esc(l['smtp_status'] or 'unchecked')}</small></td>
          <td><span class="badge badge-{esc(l['status'])}">{esc(l['status'])}</span><br><small>{esc(l['playbook'] or '-')}</small></td>
          <td><small>{esc((l['pain_summary'] or l['score_rationale'] or '')[:180])}</small></td>
          <td>
            <details>
              <summary>{esc(l['subj1'] or 'No draft yet')} ({esc(l['status1'] or '-')})</summary>
              <pre>{esc(l['body1'] or '')}</pre>
            </details>
          </td>
          <td>
            <form method="post" action="/action/suppress" style="display:inline">
              <input type="hidden" name="lead_id" value="{l['id']}">
              <button class="btn-sm btn-danger" type="submit">Suppress</button>
            </form>
          </td>
        </tr>
        """
        for l in leads
    ) or "<tr><td colspan='7' class='muted'>No active leads yet. Click 'Run Full Cycle' above to discover leads.</td></tr>"

    run_rows = "".join(
        f"""
        <tr>
          <td><strong>{esc(r['agent_name'])}</strong></td>
          <td><span class="badge badge-{esc(r['status'])}">{esc(r['status'])}</span></td>
          <td>{esc(r['items_processed'])}</td>
          <td>{esc(r['summary'])}</td>
          <td><small>{esc((r['finished_at'] or '')[:19])}</small></td>
        </tr>
        """
        for r in runs
    )

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>0xFLOW 24/7 Outreach OS</title>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <style>
    :root {{ --bg:#09090b; --card:#18181b; --border:#27272a; --text:#f4f4f5; --muted:#a1a1aa; --accent:#22c55e; --warn:#f59e0b; --danger:#ef4444; --blue:#3b82f6; }}
    * {{ box-sizing: border-box; }}
    body {{ margin:0; font-family: Inter, ui-sans-serif, system-ui, sans-serif; background:var(--bg); color:var(--text); padding:24px; }}
    a {{ color:#93c5fd; text-decoration:none; }}
    a:hover {{ text-decoration:underline; }}
    .wrap {{ max-width: 1380px; margin: 0 auto; }}
    .top {{ display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:16px; margin-bottom:24px; }}
    h1 {{ margin:0; font-size:24px; letter-spacing:-0.02em; }}
    .sub {{ color:var(--muted); font-size:13px; margin-top:4px; }}
    .actions {{ display:flex; flex-wrap:wrap; gap:8px; }}
    button {{ cursor:pointer; border:1px solid var(--border); background:#27272a; color:var(--text); padding:8px 14px; border-radius:8px; font-weight:600; font-size:13px; }}
    button:hover {{ background:#3f3f46; }}
    .btn-primary {{ background:#fafafa; color:#09090b; border-color:#fafafa; }}
    .btn-primary:hover {{ background:#e4e4e7; }}
    .btn-sm {{ padding:4px 8px; font-size:11px; }}
    .btn-danger {{ background:#450a0a; border-color:#7f1d1d; color:#fecaca; }}
    .grid {{ display:grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap:12px; margin-bottom:24px; }}
    .card {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px; margin-bottom:20px; }}
    .metric-label {{ font-size:12px; color:var(--muted); }}
    .metric-val {{ font-size:26px; font-weight:800; margin-top:6px; }}
    table {{ width:100%; border-collapse:collapse; font-size:13px; }}
    th, td {{ text-align:left; padding:10px 8px; border-bottom:1px solid var(--border); vertical-align:top; }}
    th {{ color:var(--muted); font-size:11px; text-transform:uppercase; letter-spacing:0.05em; }}
    .badge {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:11px; font-weight:600; background:#27272a; }}
    .badge-replied_hot, .badge-hot_positive, .badge-ok {{ background:#14532d; color:#86efac; }}
    .badge-active_sequence, .badge-drafted {{ background:#1e3a8a; color:#bfdbfe; }}
    .badge-qualified {{ background:#422006; color:#fde68a; }}
    .badge-bounced, .badge-replied_negative, .badge-negative_optout, .badge-error {{ background:#450a0a; color:#fca5a5; }}
    .muted {{ color:var(--muted); }}
    pre {{ white-space:pre-wrap; background:#09090b; border:1px solid var(--border); padding:10px; border-radius:8px; font-size:12px; max-width:440px; }}
    input {{ background:#09090b; border:1px solid var(--border); color:var(--text); padding:8px 10px; border-radius:8px; font-size:13px; }}
    .inline-form {{ display:flex; flex-wrap:wrap; gap:8px; align-items:center; }}
  </style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <div>
      <h1>0xFLOW 24/7 Outreach OS</h1>
      <div class="sub">Sender: <strong>{esc(SETTINGS.sender_email)}</strong> via Composio (<code>{esc(SETTINGS.composio_account)}</code>) · Auto-Send: <strong>{'ON' if SETTINGS.auto_send else 'OFF'}</strong> · Min Score: {SETTINGS.min_lead_score}</div>
    </div>
    <div class="actions">
      <form method="post" action="/action/cycle_nosend"><button type="submit">Run Agents 1-4 + Monitor</button></form>
      <form method="post" action="/action/send_one"><button class="btn-primary" type="submit">Send Due Batch Now</button></form>
      <form method="post" action="/action/monitor"><button type="submit">Check Inbox</button></form>
    </div>
  </div>

  <div class="grid">
    <div class="card"><div class="metric-label">Sent Today / Warmup Cap</div><div class="metric-val">{sent_today} / {daily_cap}</div></div>
    <div class="card"><div class="metric-label">Total Leads</div><div class="metric-val">{summary['total_leads']}</div></div>
    <div class="card"><div class="metric-label">Drafted / Ready</div><div class="metric-val">{counts.get('drafted', 0)}</div></div>
    <div class="card"><div class="metric-label">Active Sequences</div><div class="metric-val">{counts.get('active_sequence', 0)}</div></div>
    <div class="card"><div class="metric-label">Hot Replies</div><div class="metric-val" style="color:var(--accent)">{summary['hot_replies']}</div></div>
    <div class="card"><div class="metric-label">Total Emails Sent</div><div class="metric-val">{summary['total_emails_sent']}</div></div>
  </div>

  <div class="card">
    <h3 style="margin-top:0">Add Target Lead Manually</h3>
    <form class="inline-form" method="post" action="/action/add_lead">
      <input name="company_name" placeholder="Company / Studio name" required>
      <input name="website_url" placeholder="https://example.com" required>
      <input name="contact_email" placeholder="Optional direct email">
      <input name="raw_signal" placeholder="Why target them? (optional)" style="min-width:260px">
      <button type="submit">Add &amp; Enrich</button>
    </form>
  </div>

  <div class="card">
    <h3 style="margin-top:0">Inbox Replies &amp; Signals</h3>
    <table>
      <thead><tr><th>Class</th><th>From</th><th>Subject / Snippet</th><th>Suggested Reply</th><th>Time</th></tr></thead>
      <tbody>{replies_rows}</tbody>
    </table>
  </div>

  <div class="card">
    <h3 style="margin-top:0">Active &amp; Qualified Pipeline (Top 60)</h3>
    <table>
      <thead><tr><th>Score</th><th>Company</th><th>Email / MX</th><th>Status / Playbook</th><th>Angle</th><th>Email 1 Draft</th><th>Action</th></tr></thead>
      <tbody>{lead_rows}</tbody>
    </table>
  </div>

  <div class="card">
    <h3 style="margin-top:0">5-Agent Activity Log</h3>
    <table>
      <thead><tr><th>Agent</th><th>Status</th><th>Items</th><th>Summary</th><th>Finished</th></tr></thead>
      <tbody>{run_rows}</tbody>
    </table>
  </div>
</div>
</body>
</html>"""


class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_html(self, body: str, status: int = HTTPStatus.OK) -> None:
        raw = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _send_json(self, data: Any, status: int = HTTPStatus.OK) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _redirect(self, location: str = "/") -> None:
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", location)
        self.end_headers()

    def do_GET(self) -> None:
        if self.path == "/api/summary":
            with get_conn() as conn:
                self._send_json(get_pipeline_summary(conn))
            return
        self._send_html(_render_dashboard_html())

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8", errors="ignore")
        form = urllib.parse.parse_qs(raw)

        if self.path == "/action/cycle_nosend":
            threading.Thread(
                target=lambda: (
                    run_monitor(),
                    run_scout(max_exa_queries=2),
                    run_enricher(batch_size=12),
                    run_strategist(batch_size=15),
                    run_copywriter(batch_size=12),
                ),
                daemon=True,
            ).start()
            self._redirect("/")
            return

        if self.path == "/action/send_one":
            threading.Thread(target=run_sender, daemon=True).start()
            self._redirect("/")
            return

        if self.path == "/action/monitor":
            threading.Thread(target=run_monitor, daemon=True).start()
            self._redirect("/")
            return

        if self.path == "/action/add_lead":
            company = (form.get("company_name") or [""])[0].strip()
            url = (form.get("website_url") or [""])[0].strip()
            email = (form.get("contact_email") or [""])[0].strip() or None
            sig = (form.get("raw_signal") or ["Manual lead"])[0].strip()
            if company and url:
                ingest_manual_lead(company_name=company, website_url=url, raw_signal=sig, contact_email=email)
                threading.Thread(
                    target=lambda: (run_enricher(batch_size=5), run_strategist(batch_size=5), run_copywriter(batch_size=5)),
                    daemon=True,
                ).start()
            self._redirect("/")
            return

        if self.path == "/action/suppress":
            lid = (form.get("lead_id") or [""])[0].strip()
            if lid.isdigit():
                with get_conn() as conn:
                    row = conn.execute("SELECT * FROM leads WHERE id = ?", (int(lid),)).fetchone()
                    if row:
                        add_suppression(conn, row["domain"], "domain", "manual_dashboard_suppress")
                        if row["contact_email"]:
                            add_suppression(conn, row["contact_email"], "email", "manual_dashboard_suppress")
                        conn.execute(
                            "UPDATE outreach_emails SET status = 'cancelled', updated_at = ? WHERE lead_id = ? AND status = 'pending'",
                            (utcnow_iso(), int(lid)),
                        )
                        conn.execute("UPDATE leads SET status = 'suppressed', updated_at = ? WHERE id = ?", (utcnow_iso(), int(lid)))
            self._redirect("/")
            return

        self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)


def serve_dashboard() -> None:
    init_db()
    server = ThreadingHTTPServer((SETTINGS.dashboard_host, SETTINGS.dashboard_port), DashboardHandler)
    print(f"0xFLOW Dashboard running at http://{SETTINGS.dashboard_host}:{SETTINGS.dashboard_port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()

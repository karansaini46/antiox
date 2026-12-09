# 0xFLOW 24/7 Client Outreach OS

Autonomous 5-agent client acquisition system built for **0xFLOW Studio** (`https://www.oxflow.studio/`) sending from `karan@oxflow.studio` via Composio (`gmail_ges-unfine`).

## The 5 Agents
1. **Scout** (`oxflow_os/agents/scout.py`) — Discovers prospects across Exa semantic search, Hacker News Algolia, GitHub orgs, RemoteOK, and WeWorkRemotely RSS.
2. **Enricher** (`oxflow_os/agents/enricher.py`) — Scrapes prospect websites, extracts founder/studio emails, detects tech & workflow signals, and verifies DNS MX records.
3. **Strategist** (`oxflow_os/agents/strategist.py`) — Scores ICP fit (0–100) and routes leads to the right 0xFLOW playbook (`product_build_v1`, `internal_ops_ai`, `workflow_automation`, or `agency_overflow_partner`) paired with `Creator OS` or `Astro Dadi`.
4. **Copywriter** (`oxflow_os/agents/copywriter.py`) — Writes crisp, zero-fluff 3-touch plain-text email sequences (no emojis, no banned AI clichés, soft opt-out).
5. **Closer & Postmaster** (`oxflow_os/agents/closer.py`) — Polls `karan@oxflow.studio` for replies, bounces, and opt-outs; sends initial emails (`GMAIL_SEND_EMAIL`) and thread follow-ups (`GMAIL_REPLY_TO_THREAD`) inside strict warmup & daily rate limits.

## Commands
```bash
python3 cli.py init
python3 cli.py sync-sent
python3 cli.py run-cycle --no-send
python3 cli.py send --dry-run
python3 cli.py status
python3 cli.py dashboard   # http://127.0.0.1:8787
```

## 24/7 Background Service
```bash
bash scripts/install_systemd.sh
```

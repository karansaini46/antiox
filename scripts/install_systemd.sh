#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="/home/karan/Desktop/antiox"
UNIT_DIR="$HOME/.config/systemd/user"
mkdir -p "$UNIT_DIR" "$PROJECT_DIR/logs" "$PROJECT_DIR/data"

cat > "$UNIT_DIR/oxflow-outreach.service" <<EOF
[Unit]
Description=0xFLOW 24/7 5-Agent Client Outreach Daemon
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$PROJECT_DIR
Environment="PATH=$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
ExecStart=/usr/bin/python3 $PROJECT_DIR/cli.py daemon
Restart=always
RestartSec=15
StandardOutput=append:$PROJECT_DIR/logs/systemd-outreach.log
StandardError=append:$PROJECT_DIR/logs/systemd-outreach.log

[Install]
WantedBy=default.target
EOF

cat > "$UNIT_DIR/oxflow-dashboard.service" <<EOF
[Unit]
Description=0xFLOW Outreach OS Local Web Dashboard
After=network.target

[Service]
Type=simple
WorkingDirectory=$PROJECT_DIR
Environment="PATH=$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
ExecStart=/usr/bin/python3 $PROJECT_DIR/cli.py dashboard
Restart=always
RestartSec=5
StandardOutput=append:$PROJECT_DIR/logs/systemd-dashboard.log
StandardError=append:$PROJECT_DIR/logs/systemd-dashboard.log

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now oxflow-outreach.service
systemctl --user enable --now oxflow-dashboard.service

echo "Installed and started systemd user services:"
systemctl --user --no-pager status oxflow-outreach.service oxflow-dashboard.service || true

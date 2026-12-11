#!/usr/bin/env bash
# À lancer en root sur Serveur-Linux depuis ce dossier.
set -euo pipefail
cd "$(dirname "$0")"
install -m 755 homelab-dashboard-status.sh homelab-dashboard-request.sh homelab-dashboard-summary.sh /usr/local/sbin/
install -m 644 homelab-dashboard-status.service homelab-dashboard-status.timer homelab-dashboard-request.path homelab-dashboard-request.service homelab-dashboard-summary.service homelab-dashboard-summary.timer /etc/systemd/system/
install -d -m 755 /var/lib/homelab-dashboard /var/lib/homelab-dashboard/status
install -d -m 700 -o 1000 -g 1000 /var/lib/homelab-dashboard/requests
systemctl daemon-reload
systemctl enable --now homelab-dashboard-status.timer homelab-dashboard-request.path homelab-dashboard-summary.timer
systemctl start homelab-dashboard-status.service

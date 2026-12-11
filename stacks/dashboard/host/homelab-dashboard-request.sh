#!/usr/bin/env bash
# Traite les demandes déposées par le tableau de bord. Liste blanche stricte : rien d'autre n'est exécuté.
set -euo pipefail
REQ_DIR=/var/lib/homelab-dashboard/requests
LOG=/var/lib/homelab-dashboard/status/requests.log
shopt -s nullglob
for f in "$REQ_DIR"/*; do
  name="$(basename "$f")"
  rm -f -- "$f"
  case "$name" in
    backup-now)
      if systemctl is-active --quiet homelab-backup.service; then
        msg="ignorée : sauvegarde déjà en cours"
      else
        systemctl start --no-block homelab-backup.service
        msg="sauvegarde lancée"
      fi ;;
    *) msg="refusée : demande inconnue" ;;
  esac
  printf '%s\t%s\t%s\n' "$(date +%s)" "$name" "$msg" >> "$LOG"
  chmod 644 "$LOG"
done
/usr/local/sbin/homelab-dashboard-status.sh

#!/usr/bin/env bash
# Envoie chaque matin le « résumé de la nuit » calculé par le tableau de bord sur Discord (via le webhook n8n des alertes).
set -euo pipefail
SUMMARY=/home/ethan/dashboard-docker/data/summary.json
ENV_FILE=/root/.homelab-alert.env
[ -f "$ENV_FILE" ] || { echo "Missing $ENV_FILE" >&2; exit 1; }
# shellcheck source=/dev/null
. "$ENV_FILE"
python3 - "$SUMMARY" <<'PY' | curl -fsS -m 15 \
    --cacert /home/ethan/homelab-ca/homelab-root-ca.crt \
    --resolve n8n.homelab:443:127.0.0.1 \
    -H "Content-Type: application/json" \
    -H "X-API-Key: ${ALERT_API_KEY}" \
    --data-binary @- \
    "${ALERT_WEBHOOK_URL}" > /dev/null
import json, sys, time
try:
    d = json.load(open(sys.argv[1]))
    stale = time.time() - d["generated"] > 3600
except Exception:
    d, stale = {"lines": [], "severity": "warning"}, True
lines = d.get("lines") or ["Rien à signaler."]
if stale:
    lines = ["⚠️ Le tableau de bord n'a pas produit de résumé récent."] + lines
print(json.dumps({
    "severity": "warning" if stale else d.get("severity", "ok"),
    "category": "infra",
    "title": "Résumé de la nuit",
    "details": "\n".join(lines) + "\nhttps://home.homelab.lan",
}))
PY

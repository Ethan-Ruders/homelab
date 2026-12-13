#!/usr/bin/env bash
# Traite les demandes déposées par le tableau de bord. Liste blanche stricte : rien d'autre n'est exécuté.
# Le nom du fichier est la demande ; son contenu est ignoré (jamais exécuté ni interprété).
set -euo pipefail
REQ_DIR=/var/lib/homelab-dashboard/requests
STATUS=/var/lib/homelab-dashboard/status
LOG=$STATUS/requests.log
PROTECTED=" authelia nginx-proxy-manager adguard-home homelab-dashboard arcane docker-socket-proxy "
shopt -s nullglob

rollback() {
    local name="$1"
    [[ "$name" =~ ^[a-z0-9][a-z0-9_.-]{0,62}$ ]] || { echo "refusée : nom invalide"; return; }
    [[ "$PROTECTED" == *" $name "* ]] && { echo "refusée : service protégé"; return; }
    local prev ref dir svc
    prev="$(python3 -c 'import json,sys; h=json.load(open(sys.argv[1])).get(sys.argv[2],[]); print(h[-2]["id"] if len(h)>=2 else "")' "$STATUS/images.json" "$name")"
    [ -n "$prev" ] || { echo "refusée : aucune version précédente connue"; return; }
    docker image inspect "$prev" >/dev/null 2>&1 || { echo "refusée : l'ancienne image n'existe plus"; return; }
    ref="$(docker inspect "$name" --format '{{.Config.Image}}')"
    dir="$(docker inspect "$name" --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}')"
    svc="$(docker inspect "$name" --format '{{index .Config.Labels "com.docker.compose.service"}}')"
    [ -n "$dir" ] && [ -n "$svc" ] && [ -d "$dir" ] || { echo "refusée : conteneur hors compose"; return; }
    docker tag "$prev" "$ref"
    if (cd "$dir" && docker compose up -d --no-deps --pull never "$svc" >/dev/null 2>&1); then
        echo "version précédente remise (${prev:7:12})"
    else
        echo "échec du redémarrage avec l'ancienne image"
    fi
}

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
    maintenance-1h|maintenance-3h)
      h="${name#maintenance-}"; h="${h%h}"
      printf '{"until": %s, "hours": %s}\n' "$(( $(date +%s) + h * 3600 ))" "$h" > "$STATUS/maintenance.json"
      chmod 644 "$STATUS/maintenance.json"
      msg="maintenance activée pour ${h} h" ;;
    maintenance-off)
      rm -f "$STATUS/maintenance.json"; msg="maintenance terminée" ;;
    carriere-scan)
      if systemctl is-active --quiet homelab-dashboard-carriere-scan.service; then
        msg="ignorée : scan déjà en cours"
      else
        # n8n tourne déjà dans le conteneur : `n8n execute` doit prendre d'autres ports
        # internes, sinon il échoue (« Task Broker's port 5679 is already in use »).
        systemd-run --unit=homelab-dashboard-carriere-scan --quiet --collect \
          docker exec -u node -e N8N_RUNNERS_BROKER_PORT=5699 -e N8N_PORT=5698 n8n n8n execute --id hlCarriereRadar1
        msg="scan Career Radar lancé (résultats sur Discord)"
      fi ;;
    rollback--*)
      msg="$(rollback "${name#rollback--}")" ;;
    *) msg="refusée : demande inconnue" ;;
  esac
  printf '%s\t%s\t%s\n' "$(date +%s)" "$name" "$msg" >> "$LOG"
  chmod 644 "$LOG"
done
/usr/local/sbin/homelab-dashboard-status.sh

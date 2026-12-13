#!/usr/bin/env bash
# Déploie Career Radar ou le Radar Stages GPSE depuis le dépôt vers Serveur-Linux, en une commande :
#   1. vérification locale (compilation Python)
#   2. envoi du code dans un dossier temporaire du serveur
#   3. construction d'une image candidate + tests unitaires dans cette image
#   4. sauvegarde : dump de la base, image actuelle (tag rollback-<date>), dossier de la stack
#   5. migrations SQL pas encore appliquées (table schema_migrations), en une transaction chacune
#   6. mise en ligne, attente du healthcheck Docker puis contrôle de /health
#   7. en cas d'échec à l'étape 6 : retour automatique à l'image et au code précédents
#
# Usage : stacks/radar-common/deploy.sh carriere|carriere-gpse [--skip-tests]
# Sauvegardes : ~/backups/deploy/<stack>-<date>/ sur le serveur (les 5 dernières sont gardées).
set -euo pipefail

STACK="${1:-}"; SKIP_TESTS="${2:-}"
HOST="${DEPLOY_HOST:-serveur-linux}"
case "$STACK" in
  carriere)      CONTAINER=homelab-carriere;      IMAGE=homelab-carriere;      DB=carriere;      REMOTE_DIR=carriere-docker ;;
  carriere-gpse) CONTAINER=homelab-carriere-gpse; IMAGE=homelab-carriere-gpse; DB=carriere_gpse; REMOTE_DIR=carriere-gpse-docker ;;
  *) echo "usage: $0 carriere|carriere-gpse [--skip-tests]" >&2; exit 2 ;;
esac

ROOT="$(cd "$(dirname "$0")/.." && pwd)"   # …/stacks
TS="$(date +%Y%m%d-%H%M%S)"
say() { printf '\n\033[1m▶ %s\033[0m\n' "$*"; }

say "Vérification locale ($STACK)"
python3 -m py_compile "$ROOT/$STACK"/app/*.py "$ROOT"/radar-common/radar_common/*.py "$ROOT"/radar-common/radar_common/sources/*.py
find "$ROOT/$STACK" "$ROOT/radar-common" -name __pycache__ -type d -prune -exec rm -rf {} +
echo "OK"

say "Envoi vers $HOST"
STAGING=".deploy-staging/$STACK-$TS"
ssh -q -o BatchMode=yes "$HOST" "mkdir -p ~/$STAGING"
( cd "$ROOT" && COPYFILE_DISABLE=1 tar --no-xattrs --exclude __pycache__ --exclude .DS_Store --exclude .env \
    -cf - "$STACK/Dockerfile" "$STACK/docker-compose.yml" "$STACK/app" radar-common \
    $( [ -d "$STACK/tests" ] && echo "$STACK/tests" ) $( [ -d "$STACK/migrations" ] && echo "$STACK/migrations" ) ) \
  | ssh -q -o BatchMode=yes "$HOST" "cd ~/$STAGING && tar -xf - 2>/dev/null && chmod -R a+rX ."

# Tout le reste s'exécute sur le serveur, dans un seul script.
ssh -q -o BatchMode=yes "$HOST" bash -s -- "$STACK" "$CONTAINER" "$IMAGE" "$DB" "$REMOTE_DIR" "$STAGING" "$TS" "${SKIP_TESTS:-none}" <<'REMOTE'
set -euo pipefail
STACK=$1 CONTAINER=$2 IMAGE=$3 DB=$4 REMOTE_DIR=$5 STAGING=$HOME/$6 TS=$7 SKIP_TESTS=${8:-}
BACKUP=$HOME/backups/deploy/$STACK-$TS
say() { printf '\n\033[1m▶ %s\033[0m\n' "$*"; }
cleanup() { rm -rf "$STAGING"; }
trap cleanup EXIT

say "Construction de l'image candidate"
docker build -q --build-context common="$STAGING/radar-common" -t "$IMAGE:candidate" "$STAGING/$STACK" >/dev/null
echo "OK"

if [ "$SKIP_TESTS" != "--skip-tests" ]; then
  say "Tests unitaires dans l'image candidate"
  mounts=(-v "$STAGING/radar-common/tests:/app/tests/common:ro")
  [ -d "$STAGING/$STACK/tests" ] && mounts+=(-v "$STAGING/$STACK/tests:/app/tests/app:ro")
  docker run --rm "${mounts[@]}" -e CARRIERE_DB_PASSWORD=x -e HOME=/tmp --tmpfs /tmp \
    --entrypoint sh "$IMAGE:candidate" -c \
    "pip install -q --user pytest==8.3.4 2>/dev/null; python -m pytest -q -p no:cacheprovider tests >/tmp/t.log 2>&1; rc=\$?; tail -15 /tmp/t.log; exit \$rc" \
    || { echo "✗ Tests en échec : rien n'a été modifié en production."; docker image rm "$IMAGE:candidate" >/dev/null; exit 1; }
fi

say "Sauvegarde dans $BACKUP"
mkdir -p "$BACKUP"; chmod 700 "$BACKUP"
docker exec postgres-force pg_dump -U ethan -Fc "$DB" > "$BACKUP/$DB.dump"
cp -a "$HOME/$REMOTE_DIR/app" "$BACKUP/app"
cp -a "$HOME/$REMOTE_DIR/Dockerfile" "$HOME/$REMOTE_DIR/docker-compose.yml" "$BACKUP/"
[ -d "$HOME/radar-common" ] && cp -a "$HOME/radar-common" "$BACKUP/radar-common"
PREV_IMAGE_ID=$(docker image inspect "$IMAGE:local" --format '{{.Id}}')
docker tag "$IMAGE:local" "$IMAGE:rollback-$TS"
echo "dump $(du -h "$BACKUP/$DB.dump" | cut -f1), image $IMAGE:rollback-$TS"
ls -1dt "$HOME"/backups/deploy/"$STACK"-* | tail -n +6 | xargs -r rm -rf
docker images --format '{{.Repository}}:{{.Tag}}' "$IMAGE" | grep ':rollback-' | sort -r | tail -n +6 | xargs -r docker image rm >/dev/null 2>&1 || true

if [ -d "$STAGING/$STACK/migrations" ]; then
  say "Migrations SQL"
  docker exec postgres-force psql -U ethan -d "$DB" -qc \
    "CREATE TABLE IF NOT EXISTS schema_migrations (version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
  for f in "$STAGING/$STACK"/migrations/[0-9]*.sql; do
    v=$(basename "$f" .sql)
    done_=$(docker exec postgres-force psql -U ethan -d "$DB" -Atc "SELECT 1 FROM schema_migrations WHERE version = '$v'")
    [ "$done_" = 1 ] && { echo "  = $v (déjà appliquée)"; continue; }
    { cat "$f"; echo; echo "INSERT INTO schema_migrations (version) VALUES ('$v');"; } \
      | docker exec -i postgres-force psql -U ethan -d "$DB" -1 -q -v ON_ERROR_STOP=1 >/dev/null
    echo "  + $v"
  done
fi

say "Mise en ligne"
mkdir -p "$HOME/radar-common"
rsync -a --delete "$STAGING/radar-common/" "$HOME/radar-common/"
rsync -a --delete "$STAGING/$STACK/app/" "$HOME/$REMOTE_DIR/app/"
cp "$STAGING/$STACK/Dockerfile" "$STAGING/$STACK/docker-compose.yml" "$HOME/$REMOTE_DIR/"
for d in tests migrations; do [ -d "$STAGING/$STACK/$d" ] && rsync -a --delete "$STAGING/$STACK/$d/" "$HOME/$REMOTE_DIR/$d/"; done
docker tag "$IMAGE:candidate" "$IMAGE:local" && docker image rm "$IMAGE:candidate" >/dev/null
( cd "$HOME/$REMOTE_DIR" && docker compose up -d --no-build --force-recreate 2>&1 | tail -1 )

check() {
  for _ in $(seq 1 40); do
    s=$(docker inspect "$CONTAINER" --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' 2>/dev/null || echo absent)
    [ "$s" = healthy ] && break; [ "$s" = unhealthy ] && return 1; sleep 3
  done
  [ "$s" = healthy ] || return 1
  docker exec "$CONTAINER" python -c "import json,urllib.request,sys; d=json.load(urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=8)); print(d); sys.exit(0 if d.get('status')=='ok' else 1)"
}

say "Vérification"
if check; then
  echo "✓ $STACK déployé ($TS). Retour arrière manuel possible : image $IMAGE:rollback-$TS, sauvegarde $BACKUP"
  exit 0
fi

say "✗ Échec de la vérification : retour arrière automatique"
docker logs --tail 25 "$CONTAINER" 2>&1 || true
rsync -a --delete "$BACKUP/app/" "$HOME/$REMOTE_DIR/app/"
cp "$BACKUP/Dockerfile" "$BACKUP/docker-compose.yml" "$HOME/$REMOTE_DIR/"
[ -d "$BACKUP/radar-common" ] && rsync -a --delete "$BACKUP/radar-common/" "$HOME/radar-common/"
docker tag "$PREV_IMAGE_ID" "$IMAGE:local"
( cd "$HOME/$REMOTE_DIR" && docker compose up -d --no-build --force-recreate 2>&1 | tail -1 )
check && echo "↩ Version précédente rétablie." || echo "‼ La version précédente ne répond pas non plus : intervention manuelle."
echo "La base n'est pas restaurée automatiquement ; si une migration est en cause : pg_restore depuis $BACKUP/$DB.dump"
exit 1
REMOTE

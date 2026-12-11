#!/usr/bin/env bash
# Copie nocturne de Nextcloud : HDD 4 To (/srv/nextcloud) -> disque 1 To (/srv/nextcloud-copy).
# Instantanés quotidiens en liens durs (rsync --link-dest) : seuls les fichiers modifiés prennent de la place.
set -euo pipefail
umask 077

SRC="/srv/nextcloud/data"
DEST_ROOT="/srv/nextcloud-copy/snapshots"
KEEP=7
STAMP="$(date +%Y-%m-%d_%H%M)"
SNAP="$DEST_ROOT/$STAMP"
PARTIAL="$DEST_ROOT/.partial-$STAMP"

mountpoint -q /srv/nextcloud || { echo "ERROR: /srv/nextcloud non monté" >&2; exit 1; }
mountpoint -q /srv/nextcloud-copy || { echo "ERROR: /srv/nextcloud-copy non monté" >&2; exit 1; }
mkdir -p "$DEST_ROOT"
chmod 700 /srv/nextcloud-copy "$DEST_ROOT"

occ() { docker exec -u www-data nextcloud php occ "$@"; }
occ maintenance:mode --on
trap 'occ maintenance:mode --off || true' EXIT

mkdir -p "$PARTIAL"
docker exec nextcloud-db pg_dump -U nextcloud -Fc nextcloud > "$PARTIAL/nextcloud-db.dump"
docker cp nextcloud:/var/www/html/config "$PARTIAL/config"

LINK_DEST=()
if [ -d "$DEST_ROOT/latest/data" ]; then
    LINK_DEST=(--link-dest="$DEST_ROOT/latest/data")
fi
rsync -aHAX --delete --numeric-ids "${LINK_DEST[@]}" "$SRC/" "$PARTIAL/data/"

occ maintenance:mode --off
trap - EXIT

mv "$PARTIAL" "$SNAP"
ln -sfn "$SNAP" "$DEST_ROOT/latest"

# Rotation : garder les $KEEP derniers instantanés
mapfile -t snaps < <(find "$DEST_ROOT" -mindepth 1 -maxdepth 1 -type d -name '20*' | sort)
if [ "${#snaps[@]}" -gt "$KEEP" ]; then
    for old in "${snaps[@]:0:${#snaps[@]}-KEEP}"; do rm -rf -- "$old"; done
fi
find "$DEST_ROOT" -mindepth 1 -maxdepth 1 -type d -name '.partial-*' -mtime +1 -exec rm -rf -- {} +

du -sh "$SNAP" 2>/dev/null || true
df -h /srv/nextcloud-copy | tail -1

#!/usr/bin/env bash
set -euo pipefail

umask 077

BACKUP_DIR="/home/ethan/backups/homelab"
WORK_DIR="$(mktemp -d /tmp/homelab-backup.XXXXXX)"
STAGE="$WORK_DIR/stage"
trap 'rm -rf "$WORK_DIR"' EXIT

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
chown ethan:ethan "$BACKUP_DIR"

mkdir -p \
    "$STAGE/postgres" \
    "$STAGE/n8n" \
    "$STAGE/grafana" \
    "$STAGE/npm" \
    "$STAGE/npm/custom" \
    "$STAGE/configs" \
    "$STAGE/configs/systemd" \
    "$STAGE/configs/fail2ban" \
    "$STAGE/configs/hardening" \
    "$STAGE/carnet-force" \
    "$STAGE/monitoring" \
    "$STAGE/authelia" \
    "$STAGE/gitea" \
    "$STAGE/homepage" \
    "$STAGE/adguard" \
    "$STAGE/tts" \
    "$STAGE/carriere" \
    "$STAGE/carriere-gpse"

backup_sqlite() {
    local src_path="$1"
    local dst_path="$2"
    python3 - "$src_path" "$dst_path" <<'PY'
import sqlite3
import sys

src = sqlite3.connect(sys.argv[1])
dst = sqlite3.connect(sys.argv[2])
try:
    with dst:
        src.backup(dst)
finally:
    dst.close()
    src.close()
PY
}

# 1. PostgreSQL dumps (postgres-force)
docker exec postgres-force pg_dump -U ethan -Fc powertrack > "$STAGE/postgres/powertrack.dump"
docker exec postgres-force pg_dump -U ethan --no-owner powertrack > "$STAGE/postgres/powertrack.sql"
docker exec postgres-force pg_dump -U ethan -Fc db_entrainement > "$STAGE/postgres/db_entrainement.dump"
docker exec postgres-force pg_dump -U ethan -Fc carriere > "$STAGE/postgres/carriere.dump"
docker exec postgres-force pg_dump -U ethan --no-owner carriere > "$STAGE/postgres/carriere.sql"
docker exec postgres-force pg_dump -U ethan -Fc carriere_gpse > "$STAGE/postgres/carriere_gpse.dump"
docker exec postgres-force pg_dump -U ethan --no-owner carriere_gpse > "$STAGE/postgres/carriere_gpse.sql"

# 2. n8n SQLite DB, encryption config, and workflow JSON export
N8N_DATA="/var/lib/docker/volumes/n8n-docker_n8n_data/_data"
backup_sqlite "$N8N_DATA/database.sqlite" "$STAGE/n8n/database.sqlite"
if [ -f "$N8N_DATA/config" ]; then
    cp -a "$N8N_DATA/config" "$STAGE/n8n/config"
fi

if docker exec -u node n8n n8n export:workflow --all --output=/tmp/n8n-workflows-backup.json >/dev/null 2>&1; then
    docker cp n8n:/tmp/n8n-workflows-backup.json "$STAGE/n8n/workflows.json" || echo "WARN: failed to copy n8n workflows.json" >&2
    docker exec -u node n8n rm -f /tmp/n8n-workflows-backup.json || true
else
    echo "WARN: n8n export:workflow failed" >&2
fi

# 3. Grafana & Nginx Proxy Manager SQLite DBs
backup_sqlite "/var/lib/docker/volumes/monitoring_grafana_data/_data/grafana.db" "$STAGE/grafana/grafana.db"
if [ -f "/home/ethan/npm/data/database.sqlite" ]; then
    backup_sqlite "/home/ethan/npm/data/database.sqlite" "$STAGE/npm/database.sqlite"
fi

# 3b. Vaultwarden (coffre chiffré côté client, mais clés RSA et pièces jointes à garder) et Uptime Kuma
VW_DATA="/var/lib/docker/volumes/vaultwarden_vaultwarden_data/_data"
if [ -f "$VW_DATA/db.sqlite3" ]; then
    mkdir -p "$STAGE/vaultwarden"
    backup_sqlite "$VW_DATA/db.sqlite3" "$STAGE/vaultwarden/db.sqlite3"
    for item in rsa_key.pem rsa_key.pub.pem config.json attachments sends; do
        if [ -e "$VW_DATA/$item" ]; then cp -a "$VW_DATA/$item" "$STAGE/vaultwarden/"; fi
    done
fi
KUMA_DB="/var/lib/docker/volumes/uptime-kuma_uptime_kuma_data/_data/kuma.db"
if [ -f "$KUMA_DB" ]; then
    mkdir -p "$STAGE/uptime-kuma"
    backup_sqlite "$KUMA_DB" "$STAGE/uptime-kuma/kuma.db"
fi

# 3c. Immich : base PostgreSQL seulement (les photos restent sur /srv/immich, sans copie pour l'instant)
if docker ps --format '{{.Names}}' | grep -qx immich-db; then
    mkdir -p "$STAGE/immich"
    docker exec immich-db pg_dump -U immich -Fc immich > "$STAGE/immich/immich.dump"
fi

# 3d. Jellyfin : configuration et bases seulement (ni médias, ni metadata, ni cache, ni logs)
JF_DIR="/home/ethan/jellyfin-docker"
if [ -d "$JF_DIR/config" ]; then
    mkdir -p "$STAGE/jellyfin"
    [ -f "$JF_DIR/docker-compose.yml" ] && cp -a "$JF_DIR/docker-compose.yml" "$STAGE/jellyfin/docker-compose.yml"
    tar -C "$JF_DIR" -cf - \
        --exclude='config/metadata' --exclude='config/log' --exclude='config/data/transcodes' \
        --exclude='config/data/*.db' --exclude='config/data/*.db-*' --exclude='config/data/SQLiteBackups' \
        config | tar -C "$STAGE/jellyfin" -xf -
    for jf_db in "$JF_DIR"/config/data/*.db; do
        [ -f "$jf_db" ] && backup_sqlite "$jf_db" "$STAGE/jellyfin/config/data/$(basename "$jf_db")"
    done
fi

# 3e. Stack musique (Lidarr, MusicSeerr, Beets, Maloja : config et bases seulement, ni médias, ni logs, ni caches)
if [ -d "/home/ethan/lidarr-docker" ]; then
    mkdir -p "$STAGE/lidarr/config"
    [ -f "/home/ethan/lidarr-docker/docker-compose.yml" ] && cp -a "/home/ethan/lidarr-docker/docker-compose.yml" "$STAGE/lidarr/docker-compose.yml"
    [ -f "/home/ethan/lidarr-docker/config/config.xml" ] && cp -a "/home/ethan/lidarr-docker/config/config.xml" "$STAGE/lidarr/config/config.xml"
    [ -d "/home/ethan/lidarr-docker/config/asp" ] && cp -a "/home/ethan/lidarr-docker/config/asp" "$STAGE/lidarr/config/asp"
    [ -f "/home/ethan/lidarr-docker/config/lidarr.db" ] && backup_sqlite "/home/ethan/lidarr-docker/config/lidarr.db" "$STAGE/lidarr/config/lidarr.db"
fi

if [ -d "/home/ethan/musicseerr-docker" ]; then
    mkdir -p "$STAGE/musicseerr/cache"
    [ -f "/home/ethan/musicseerr-docker/docker-compose.yml" ] && cp -a "/home/ethan/musicseerr-docker/docker-compose.yml" "$STAGE/musicseerr/docker-compose.yml"
    [ -d "/home/ethan/musicseerr-docker/config" ] && cp -a "/home/ethan/musicseerr-docker/config" "$STAGE/musicseerr/config"
    [ -f "/home/ethan/musicseerr-docker/cache/library.db" ] && backup_sqlite "/home/ethan/musicseerr-docker/cache/library.db" "$STAGE/musicseerr/cache/library.db"
fi

if [ -d "/home/ethan/beets-docker" ]; then
    mkdir -p "$STAGE/beets/config"
    [ -f "/home/ethan/beets-docker/docker-compose.yml" ] && cp -a "/home/ethan/beets-docker/docker-compose.yml" "$STAGE/beets/docker-compose.yml"
    [ -f "/home/ethan/beets-docker/config/config.yaml" ] && cp -a "/home/ethan/beets-docker/config/config.yaml" "$STAGE/beets/config/config.yaml"
    [ -f "/home/ethan/beets-docker/config/musiclibrary.db" ] && backup_sqlite "/home/ethan/beets-docker/config/musiclibrary.db" "$STAGE/beets/config/musiclibrary.db"
fi

if [ -d "/home/ethan/maloja-docker" ]; then
    mkdir -p "$STAGE/maloja/config/state"
    [ -f "/home/ethan/maloja-docker/docker-compose.yml" ] && cp -a "/home/ethan/maloja-docker/docker-compose.yml" "$STAGE/maloja/docker-compose.yml"
    [ -d "/home/ethan/maloja-docker/config/config" ] && cp -a "/home/ethan/maloja-docker/config/config" "$STAGE/maloja/config/config"
    [ -d "/home/ethan/maloja-docker/config/state/auth" ] && cp -a "/home/ethan/maloja-docker/config/state/auth" "$STAGE/maloja/config/state/auth"
    [ -d "/home/ethan/maloja-docker/config/state/import" ] && cp -a "/home/ethan/maloja-docker/config/state/import" "$STAGE/maloja/config/state/import"
    [ -f "/home/ethan/maloja-docker/config/state/malojadb.sqlite" ] && backup_sqlite "/home/ethan/maloja-docker/config/state/malojadb.sqlite" "$STAGE/maloja/config/state/malojadb.sqlite"
fi

# 4. PKI & service configs
if [ -d "/home/ethan/homelab-ca" ]; then
    cp -a "/home/ethan/homelab-ca" "$STAGE/homelab-ca"
fi
if [ -d "/home/ethan/npm/data/custom_ssl" ]; then
    cp -a "/home/ethan/npm/data/custom_ssl" "$STAGE/npm/custom_ssl"
fi
if [ -d "/home/ethan/npm/data/nginx/custom" ]; then
    cp -a "/home/ethan/npm/data/nginx/custom" "$STAGE/npm/custom"
fi
if [ -f "/home/ethan/docker-compose.yml" ]; then
    cp -a "/home/ethan/docker-compose.yml" "$STAGE/configs/root-docker-compose.yml"
fi

for f in docker-compose.yml .env init-powertrack.sql; do
    if [ -f "/home/ethan/carnet-force/$f" ]; then
        cp -a "/home/ethan/carnet-force/$f" "$STAGE/carnet-force/$f"
    fi
done

if [ -f "/home/ethan/n8n-docker/docker-compose.yml" ]; then
    cp -a "/home/ethan/n8n-docker/docker-compose.yml" "$STAGE/n8n/docker-compose.yml"
fi

for f in docker-compose.yml .env prometheus.yml loki-config.yml config.alloy grafana; do
    if [ -e "/home/ethan/monitoring/$f" ]; then
        cp -a "/home/ethan/monitoring/$f" "$STAGE/monitoring/$f"
    fi
done

for f in docker-compose.yml configuration.yml users_database.yml secrets; do
    if [ -e "/home/ethan/authelia-docker/$f" ]; then
        cp -a "/home/ethan/authelia-docker/$f" "$STAGE/authelia/$f"
    fi
done
if [ -f "/home/ethan/authelia-docker/data/db.sqlite3" ]; then
    mkdir -p "$STAGE/authelia/data"
    backup_sqlite "/home/ethan/authelia-docker/data/db.sqlite3" "$STAGE/authelia/data/db.sqlite3"
fi

if [ -f "/home/ethan/gitea-docker/docker-compose.yml" ]; then
    cp -a "/home/ethan/gitea-docker/docker-compose.yml" "$STAGE/gitea/docker-compose.yml"
fi

if [ -f "/home/ethan/homepage-docker/docker-compose.yml" ]; then
    cp -a "/home/ethan/homepage-docker/docker-compose.yml" "$STAGE/homepage/docker-compose.yml"
fi
if [ -f "/home/ethan/homepage-docker/.env" ]; then
    cp -a "/home/ethan/homepage-docker/.env" "$STAGE/homepage/.env"
fi
if [ -d "/home/ethan/homepage-docker/config" ]; then
    cp -a "/home/ethan/homepage-docker/config" "$STAGE/homepage/config"
fi

# Tableau de bord maison et Arcane (remplacent Homepage et Dockge depuis le 12/12/2026)
for app_dir in dashboard-docker arcane-docker; do
    if [ -d "/home/ethan/$app_dir" ]; then
        mkdir -p "$STAGE/$app_dir"
        for f in docker-compose.yml .env; do
            [ -f "/home/ethan/$app_dir/$f" ] && cp -a "/home/ethan/$app_dir/$f" "$STAGE/$app_dir/$f"
        done
    fi
done
[ -d /home/ethan/dashboard-docker/config ] && cp -a /home/ethan/dashboard-docker/config "$STAGE/dashboard-docker/config"
if [ -f /home/ethan/dashboard-docker/data/dashboard.db ]; then
    backup_sqlite /home/ethan/dashboard-docker/data/dashboard.db "$STAGE/dashboard-docker/dashboard.db"
fi
if [ -f /home/ethan/arcane-docker/data/arcane.db ]; then
    backup_sqlite /home/ethan/arcane-docker/data/arcane.db "$STAGE/arcane-docker/arcane.db"
fi

for tts_file in Dockerfile docker-compose.yml server.py; do
    if [ -f "/home/ethan/tts-docker/$tts_file" ]; then
        cp -a "/home/ethan/tts-docker/$tts_file" "$STAGE/tts/$tts_file"
    fi
done

for car_item in Dockerfile docker-compose.yml .env init-carriere.sql app; do
    if [ -e "/home/ethan/carriere-docker/$car_item" ]; then
        cp -a "/home/ethan/carriere-docker/$car_item" "$STAGE/carriere/$car_item"
    fi
done

for gpse_item in Dockerfile docker-compose.yml .env init-carriere-gpse.sql app; do
    if [ -e "/home/ethan/carriere-gpse-docker/$gpse_item" ]; then
        cp -a "/home/ethan/carriere-gpse-docker/$gpse_item" "$STAGE/carriere-gpse/$gpse_item"
    fi
done

if [ -f "/usr/local/sbin/homelab-health-alert.sh" ]; then
    cp -a "/usr/local/sbin/homelab-health-alert.sh" "$STAGE/configs/homelab-health-alert.sh"
fi
if [ -f "/etc/apt/apt.conf.d/51homelab-unattended" ]; then
    cp -a "/etc/apt/apt.conf.d/51homelab-unattended" "$STAGE/configs/51homelab-unattended"
fi
for unit in homelab-backup.service homelab-backup.timer homelab-backup-alert.service homelab-cert-check.service homelab-cert-check.timer homelab-security-watch.service homelab-security-watch.timer; do
    if [ -f "/etc/systemd/system/$unit" ]; then
        cp -a "/etc/systemd/system/$unit" "$STAGE/configs/systemd/$unit"
    fi
done

for f2b_file in /etc/fail2ban/jail.d/homelab-ssh.local /etc/fail2ban/action.d/homelab-discord.conf; do
    if [ -f "$f2b_file" ]; then
        cp -a "$f2b_file" "$STAGE/configs/fail2ban/$(basename "$f2b_file")"
    fi
done

for harden_file in \
    /etc/ssh/sshd_config.d/10-homelab-hardening.conf \
    /etc/sysctl.d/98-homelab-hardening.conf \
    /etc/modprobe.d/99-homelab-blacklist.conf \
    /etc/security/limits.d/99-homelab-nocoredump.conf; do
    if [ -f "$harden_file" ]; then
        cp -a "$harden_file" "$STAGE/configs/hardening/$(basename "$harden_file")"
    fi
done

if [ -f "/home/ethan/adguard/confdir/AdGuardHome.yaml" ]; then
    cp -a "/home/ethan/adguard/confdir/AdGuardHome.yaml" "$STAGE/adguard/AdGuardHome.yaml"
fi

# 5. Package, validate, encrypt with age, install atomically, and prune backups older than 14 days
AGE_PUB_FILE="/etc/homelab-backup/backup-age.pub"
if [ ! -s "$AGE_PUB_FILE" ]; then
    echo "ERROR: missing age public key at $AGE_PUB_FILE" >&2
    exit 1
fi

TS="$(date +%Y%m%d_%H%M%S)"
ARCHIVE_TMP="$WORK_DIR/homelab_backup_${TS}.tar.gz"
ARCHIVE_AGE_TMP="$BACKUP_DIR/.homelab_backup_${TS}.tar.gz.age.tmp"
ARCHIVE_FINAL="$BACKUP_DIR/homelab_backup_${TS}.tar.gz.age"

tar -czf "$ARCHIVE_TMP" -C "$STAGE" .
tar -tzf "$ARCHIVE_TMP" > /dev/null
age -R "$AGE_PUB_FILE" -o "$ARCHIVE_AGE_TMP" "$ARCHIVE_TMP"
rm -f "$ARCHIVE_TMP"
mv "$ARCHIVE_AGE_TMP" "$ARCHIVE_FINAL"
chown ethan:ethan "$ARCHIVE_FINAL"
chmod 600 "$ARCHIVE_FINAL"

ln -sfn "$ARCHIVE_FINAL" "$BACKUP_DIR/latest.tar.gz.age"
chown -h ethan:ethan "$BACKUP_DIR/latest.tar.gz.age"

find "$BACKUP_DIR" -maxdepth 1 -type f \( -name 'homelab_backup_*.tar.gz' -o -name 'homelab_backup_*.tar.gz.age' \) -mtime +14 -delete

ls -lh "$ARCHIVE_FINAL"

# Sauvegardes et Restauration

La résilience du homelab repose sur deux niveaux complémentaires :
1. **Niveau hyperviseur (hebdomadaire)** : snapshots complets des machines virtuelles sous Proxmox VE.
2. **Niveau applicatif sur `Serveur-Linux` (quotidien)** : export logique cohérent des bases de données, configurations et PKI.

---

## 1. Sauvegarde hebdomadaire Proxmox (`vzdump`)

Définie dans `/etc/pve/jobs.cfg` (miroir dans [`backups/proxmox/jobs.cfg`](../backups/proxmox/jobs.cfg)) :
- **Fréquence :** tous les dimanches à `04:00`
- **Cibles :** VM `100` (`OPNsense-FW`), VM `101` (`Serveur-Linux`) et CT `102` (`devbox`)
- **Mode & compression :** `snapshot`, compression `zstd`
- **Destination & rétention :** stockage Proxmox `hdd-4to` (HDD 4 To dédié, `/mnt/hdd-4to`), conservation des `4` derniers snapshots (`keep-last=4`)
- Le disque système de l'hôte ne porte plus les sauvegardes : une panne de `sda` laisse les `vzdump` intacts sur `sdb`, et inversement.

### Restaurer une VM depuis `hdd-4to`
```bash
ls /mnt/hdd-4to/dump/
qmrestore /mnt/hdd-4to/dump/vzdump-qemu-101-<date>.vma.zst 101 --storage local-lvm --force
pct restore 102 /mnt/hdd-4to/dump/vzdump-lxc-102-<date>.tar.zst --storage local-lvm --force
```

---

## 2. Sauvegarde logique quotidienne (VM 101)

Orchestrée par `systemd` ([`homelab-backup.timer`](../backups/systemd/homelab-backup.timer) et [`homelab-backup.service`](../backups/systemd/homelab-backup.service)) exécutant [`homelab-backup.sh`](../backups/homelab-backup.sh) :

- **Planification :** tous les jours à **`03:30:00` UTC** (`RandomizedDelaySec=5m`, `Persistent=true` pour rattraper un éventuel arrêt).
- **Destination :** `/home/ethan/backups/homelab/homelab_backup_<YYYYMMDD_HHMMSS>.tar.gz.age` avec lien symbolique `latest.tar.gz.age`.
- **Chiffrement `age` (depuis le 01/12/2026) :** l'archive est chiffrée avec la clé **publique** `/etc/homelab-backup/backup-age.pub`. La clé privée n'existe que sur le poste d'administration (hors serveur, hors Git) : une archive volée sur le serveur est illisible.
- **Sécurité des permissions :** `umask 077`, dossiers en `0700` et archives en `0600` (propriétaire `ethan:ethan`).
- **Validation & rétention :** l'archive est construite dans un dossier temporaire privé (`mktemp -d`), vérifiée (`tar -tzf`), chiffrée puis installée atomiquement avant mise à jour de `latest.tar.gz.age`. Purge automatique au-delà de **14 jours** (`-mtime +14 -delete`).

### Contenu de chaque archive quotidienne

| Dossier dans l'archive | Données sauvegardées | Méthode |
| :--- | :--- | :--- |
| `postgres/` | `powertrack.dump`, `powertrack.sql`, `carriere.dump`, `carriere.sql`, `carriere_gpse.dump`, `carriere_gpse.sql`, `db_entrainement.dump` | `pg_dump -Fc` et SQL clair (`--no-owner`) via `postgres-force` |
| `n8n/` | `database.sqlite`, `config`, `docker-compose.yml`, `workflows.json` | Copie SQLite cohérente (`sqlite3.Connection.backup()`) + `n8n export:workflow --all` |
| `grafana/` | `grafana.db` | Copie SQLite cohérente via API Python `sqlite3` |
| `npm/` | `database.sqlite`, `custom_ssl/` | Copie SQLite cohérente + certificats personnalisés NPM |
| `homelab-ca/` | PKI restante sur le serveur (`homelab-root-ca.crt`, `wildcard.homelab.*`, `.cnf`) ; la clé privée de la Root CA est hors ligne | Copie directe préservant les permissions (`cp -a`) |
| `homepage/` | `docker-compose.yml`, `.env`, `config/` (YAML Homepage) | Copie directe préservant les permissions (`cp -a`) |
| `carriere/` | `Dockerfile`, `docker-compose.yml`, `.env`, `init-carriere.sql`, `app/` | Copie directe préservant les permissions (`cp -a`) |
| `carnet-force/`, `monitoring/`, `gitea/`, `adguard/`, `tts/`, `configs/` | `docker-compose.yml`, `.env`, `init-powertrack.sql`, `prometheus.yml`, `AdGuardHome.yaml`, `tts-docker/{Dockerfile,docker-compose.yml,server.py}`, scripts `/usr/local/sbin/homelab-*`, unités `systemd/homelab-*`, `51homelab-unattended` | Copie directe |

---

## 2 bis. Alertes automatiques (échec backup, TLS & disque)

- En cas d'échec de `homelab-backup.service`, `OnFailure=homelab-backup-alert.service` déclenche [`homelab-health-alert.sh`](../backups/homelab-health-alert.sh) (`--backup-failed`) pour envoyer les 10 dernières lignes `journalctl` vers Discord via `n8n`.
- Chaque matin à `08:00` (`homelab-cert-check.timer`), `--daily-check` vérifie que `latest.tar.gz.age` a moins de 26 h, que `wildcard.homelab.crt` expire dans plus de 30 jours et que `/` est sous 85 % d'occupation.

---

## 2 ter. Copie nocturne Nextcloud (HDD 4 To → HDD 1 To)

- **Planification :** [`nextcloud-copy.timer`](../backups/systemd/nextcloud-copy.timer) tous les jours à `02:30` UTC (`03:30` à Paris).
- **Fonctionnement :** [`nextcloud-copy.sh`](../backups/nextcloud-copy.sh) passe Nextcloud en mode maintenance, exporte la base (`pg_dump -Fc`), copie `config/`, puis synchronise `/srv/nextcloud/data` vers `/srv/nextcloud-copy/snapshots/<date>/` avec `rsync --link-dest` : chaque instantané est complet, mais les fichiers inchangés ne prennent pas de place en plus.
- **Rétention :** 7 instantanés ; `latest` pointe sur le plus récent.
- **Alerte :** en cas d'échec, `nextcloud-copy-alert.service` envoie les 10 dernières lignes du journal sur Discord (`--nextcloud-copy-failed`).

### Restaurer depuis la copie
```bash
# Un fichier : il suffit de le recopier, l'arborescence est lisible telle quelle
sudo ls /srv/nextcloud-copy/snapshots/latest/data/ethan/files/
# Tout Nextcloud :
cd ~/nextcloud-docker && docker compose stop nextcloud nextcloud-cron
sudo rsync -aHAX --delete /srv/nextcloud-copy/snapshots/latest/data/ /srv/nextcloud/data/
sudo cat /srv/nextcloud-copy/snapshots/latest/nextcloud-db.dump \
  | docker exec -i nextcloud-db pg_restore -U nextcloud -d nextcloud --clean --if-exists
docker compose start nextcloud nextcloud-cron
docker exec -u www-data nextcloud php occ files:scan --all
```

---

## 3. Vérification et procédures de restauration

Le déchiffrement se fait **sur le poste d'administration**, seul détenteur de la clé privée `age`. On rapatrie l'archive, on la déchiffre localement, puis on renvoie uniquement ce qui doit être restauré.

### Contrôler le dernier backup et sa table des matières (depuis le poste d'administration)
```bash
ssh serveur-linux 'systemctl status homelab-backup.timer --no-pager'
scp serveur-linux:/home/ethan/backups/homelab/latest.tar.gz.age .
age -d -i ~/.config/homelab-backup/age-key.txt latest.tar.gz.age | tar -tzf - | sort
```

### Restaurer la base PostgreSQL `powertrack`
```bash
age -d -i ~/.config/homelab-backup/age-key.txt latest.tar.gz.age \
  | tar -xOzf - ./postgres/powertrack.dump \
  | ssh serveur-linux 'docker exec -i postgres-force pg_restore -U ethan -d powertrack --clean --if-exists --no-owner'
```

### Restaurer `n8n` ou `Grafana`
1. Stopper le conteneur concerné (`docker stop n8n` ou `docker stop grafana`).
2. Extraire le fichier SQLite (et `./n8n/config` pour `n8n`, indispensable au déchiffrement des credentials enregistrés) vers le répertoire du volume Docker correspondant.
3. Redémarrer le conteneur (`docker start n8n` ou `docker start grafana`).

### Lancer une sauvegarde manuelle immédiate
```bash
sudo systemctl start homelab-backup.service
sudo journalctl -u homelab-backup.service -n 50 --no-pager
```

# Homelab Infrastructure & PowerTrack Pipeline

[![DevSecOps CI](https://github.com/Ethan-Ruders/homelab/actions/workflows/devsecops.yml/badge.svg)](https://github.com/Ethan-Ruders/homelab/actions/workflows/devsecops.yml)

Dépôt Infrastructure-as-Code et documentation du homelab personnel hébergé sous **Proxmox VE**, combinant pare-feu/VPN (**OPNsense + WireGuard**), services Docker auto-hébergés sur **`Serveur-Linux` (VM 101)**, un conteneur de développement isolé (**`devbox`, CT 102**) et le pipeline d'analyse d'entraînement de l'application iOS **PowerTrack** (`n8n` → `PostgreSQL 15` → `Grafana` / `MCP`).

> **Note de sécurité :** Ce dépôt ne contient aucun secret, mot de passe, clé API, certificat privé, ni export de base de données. Les fichiers sensibles (`.env`, `*.key`, `*.crt`, `*.sqlite`, `*.dump`, `*.tar.gz`) sont bloqués par `.gitignore`.

## Matériel en bref

| Élément | Valeur |
| :--- | :--- |
| Hôte | Dell Precision T1700, Xeon E3-1241 v3 (4c/8t), **32 Go** DDR3 |
| Stockage | HDD système 1 To (VMs) + **HDD 4 To** `hdd-4to` (sauvegardes `vzdump`, ISO, futurs volumes de données) |
| VMs | `100 OPNsense-FW` 4 Go · `101 Serveur-Linux` 12 Go / 100 Go (+ 500 Go Nextcloud sur le 4 To, + 500 Go de copie sur le 1 To) · `102 devbox` 4 Go / 60 Go |

Détails dans [docs/architecture.md](docs/architecture.md).

---

## Architecture globale

```mermaid
flowchart LR
    Client["App PowerTrack (iOS) / Poste Mac"] -->|"HTTPS *.homelab / *.homelab.lan (LAN ou WireGuard)"| OPN["VM 100 : OPNsense-FW"]
    OPN --> AdGuard["AdGuard Home (DNS :53)"]
    OPN --> NPM["Nginx Proxy Manager (:80 / :443, TLS interne)"]
    NPM -->|"ForwardAuth (:9091)"| Authelia["Authelia SSO (:9091)"]
    NPM -->|"homelab-net"| Homepage["Homepage (:3000)"]
    NPM -->|"homelab-net"| N8N["n8n (:5678)"]
    NPM -->|"homelab-net + OIDC"| Grafana["Grafana (:3000)"]
    NPM -->|"homelab-net"| Gitea["Gitea (:3000, SSH :222)"]
    N8N -->|"SQL + Upsert seance_id"| PG["postgres-force (PostgreSQL 15)"]
    N8N -->|"Alertes & Veille"| Discord["Discord (#securite, #infra-backups, #veille-tech, #stages-alternance)"]
    Prom["Prometheus (:9090 localhost)"] --> NodeExp["node-exporter (:9100)"]
    Prom --> cAdvisor["cAdvisor (:8080)"]
    Alloy["Grafana Alloy (Docker, auth/syslog, NPM, OPNsense :1514)"] --> Loki["Loki (:3100 localhost)"]
    Grafana --> Prom
    Grafana --> Loki
```

---

## Services et domaines internes (`*.homelab` & `*.homelab.lan`)

| Service | Conteneur / Hôte | Domaine SAN | Rôle | Statut |
| :--- | :--- | :--- | :--- | :--- |
| Portail SSO / OIDC | `authelia` | `auth.homelab.lan` | Authentification centralisée (`ForwardAuth` NPM + fournisseur OIDC PKCE) | Actif |
| Portail d'accueil | `homepage` | `home.homelab.lan` *(redirection depuis `homelab`)* | Page d'accueil centralisée & widgets en direct (protégé par Authelia) | Actif |
| Reverse Proxy | `nginx-proxy-manager` | `npm.homelab` | Terminaison TLS, `auth_request` Authelia & routage HTTPS (`127.0.0.1:81`) | Actif |
| DNS local | `adguard-home` | `adguard.homelab` | Résolution `*.homelab` / `*.homelab.lan` et filtrage DNS (`:53`) | Actif |
| Automatisation | `n8n` | `n8n.homelab` | Webhooks PowerTrack (`POST`/`GET`), surveillance services, alertes backup, veille vocale & radar stages/alternance | Actif |
| Cloud personnel | `nextcloud` (+ `nextcloud-db`, `nextcloud-redis`, `nextcloud-cron`) | `cloud.homelab.lan` | Fichiers Mac / iPhone / PC (données sur le HDD 4 To, copie nocturne sur le disque 1 To), accès LAN et WireGuard uniquement | Actif |
| Gestionnaire de mots de passe | `vaultwarden` | `vault.homelab.lan` | Coffre compatible Bitwarden, inscriptions fermées, 2FA TOTP, accès LAN et WireGuard uniquement | Actif |
| Photos | `immich-server` (+ `immich-machine-learning`, `immich-db`, `immich-redis`) | `photos.homelab.lan` | Photos sur disque dédié 1 To (HDD 4 To, `/srv/immich`), IA sur CPU limitée à 1,5 Go, base sauvegardée chaque nuit | Actif |
| Disponibilité | `uptime-kuma` | `status.homelab.lan` | Sondes HTTP/TLS des services, alertes Discord (complète Prometheus/Grafana) | Actif |
| Radar Carrière | `homelab-carriere` | `carriere.homelab.lan` *(redirection depuis `carriere.homelab`)* | Suivi candidatures (offres, entreprises ≤ 30 min IGN) & export Excel (`.xlsx`, protégé par Authelia) | Actif |
| Radar Stages GPSE | `homelab-carriere-gpse` | `stages-gpse.homelab.lan` | Stages & spontanées Génie Physique & Systèmes Embarqués (≤ 45 min Plouédern, accès Authelia `gpse` / `admins`) | Actif |
| Synthèse vocale | `homelab-tts` | *(réseau interne `homelab-net`)* | Sidecar Python/FFmpeg de conversion PCM → OGG Opus & upload vocal Discord pour `n8n` (contient aussi Piper local optionnel) | Actif |
| Base de données | `postgres-force` | *(réseau interne `db-net`)* | PostgreSQL 15 (`powertrack`, `carriere`, `carriere_gpse`, `db_entrainement`), joignable uniquement par `n8n` et les deux radars | Actif |
| Visualisation | `grafana` | `grafana.homelab.lan` *(redirection depuis `grafana.homelab`)* | Dashboards système (`Node Exporter`), conteneurs (`cAdvisor`), logs/sécurité (`Loki`) + SSO OIDC Authelia | Actif |
| Centralisation logs | `loki` / `alloy` | *(réseau interne `homelab-net`)* | Collecte et indexation des logs (Docker, SSH/auth, Fail2ban, NPM, Syslog OPNsense `:1514`), rétention 14 j | Actif |
| Métriques | `prometheus` / `node-exporter` / `cadvisor` | `prometheus.homelab.lan` *(redirection depuis `prometheus.homelab`)* | Collecte métriques hôte et conteneurs Docker (protégé par Authelia) | Actif |
| Forge Git | `gitea` | `gitea.homelab` | Dépôts Git locaux (SSH sur port `222`) | Actif |
| BI / Exploration | `metabase` | `metabase.homelab` | Exploration SQL (`restart: "no"`, démarré à la demande) | À la demande |
| Pare-feu / VPN | VM 100 (`OPNsense-FW`) | `opnsense.homelab` | Routage, pare-feu et tunnel WireGuard | Actif |
| Hyperviseur | Hôte Proxmox VE | `proxmox.homelab` | Virtualisation KVM et snapshots `vzdump` | Actif |
| SideStore helper | `anisette` | `anisette.homelab` | Serveur Anisette v3 (`:6969`, arrêté pour usage distant) | Optionnel (arrêté) |

---

## Structure du dépôt et correspondance serveur

| Chemin dans ce dépôt | Emplacement réel sur l'infrastructure | Description |
| :--- | :--- | :--- |
| [`stacks/core/docker-compose.yml`](stacks/core/docker-compose.yml) | `/home/ethan/docker-compose.yml` | Réseau `homelab-net`, Nginx Proxy Manager et AdGuard Home |
| [`stacks/core/npm-custom/`](stacks/core/npm-custom/authelia-location.conf) | `/home/ethan/npm/data/nginx/custom/` | Snippets Nginx `auth_request` partagés (`authelia-location.conf`, `authelia-authrequest.conf`) |
| [`stacks/authelia/`](stacks/authelia/docker-compose.yml) | `/home/ethan/authelia-docker/` | Portail SSO **Authelia** (`auth.homelab.lan`), fournisseur OIDC PKCE (secrets/users hors Git) |
| [`stacks/carnet-force/docker-compose.yml`](stacks/carnet-force/docker-compose.yml) | `/home/ethan/carnet-force/docker-compose.yml` | Stack PostgreSQL 15 (`postgres-force`) et Metabase |
| [`stacks/carnet-force/.env.example`](stacks/carnet-force/.env.example) | `/home/ethan/carnet-force/.env` *(non suivi)* | Modèle de variables d'environnement PostgreSQL |
| [`stacks/carnet-force/init-powertrack.sql`](stacks/carnet-force/init-powertrack.sql) | `/home/ethan/carnet-force/init-powertrack.sql` | Schéma SQL, fonctions d'upsert, alertes et vues PowerTrack |
| [`stacks/monitoring/`](stacks/monitoring/docker-compose.yml) | `/home/ethan/monitoring/` | Prometheus, Grafana (avec provisioning Loki), Loki, Grafana Alloy (`config.alloy`), Node Exporter et cAdvisor |
| [`stacks/n8n/docker-compose.yml`](stacks/n8n/docker-compose.yml) | `/home/ethan/n8n-docker/docker-compose.yml` | Service `n8n` derrière `https://n8n.homelab/` |
| [`stacks/n8n/workflows/`](stacks/n8n/workflows/powertrack-post.json) | Base `n8n` (exports nettoyés) | Workflows PowerTrack, alertes Discord, veille vocale & radar stages/alternance |
| [`stacks/carriere/`](stacks/carriere/docker-compose.yml) | `/home/ethan/carriere-docker/` | App web FastAPI `homelab-carriere` (`carriere.homelab`), collecteurs d'offres/entreprises & export Excel |
| [`stacks/carriere-gpse/`](stacks/carriere-gpse/docker-compose.yml) | `/home/ethan/carriere-gpse-docker/` | App web FastAPI `homelab-carriere-gpse` (`stages-gpse.homelab.lan`), stages GPSE ≤ 45 min Plouédern & export Excel |
| [`stacks/nextcloud/`](stacks/nextcloud/docker-compose.yml) | `/home/ethan/nextcloud-docker/` | Nextcloud 35 (Apache), PostgreSQL 17 et Redis dédiés sur le réseau interne `nc-net`, données dans `/srv/nextcloud` |
| [`stacks/tts/`](stacks/tts/docker-compose.yml) | `/home/ethan/tts-docker/` | Sidecar `homelab-tts` (conversion PCM → OGG Opus, waveform & upload Discord) |
| [`stacks/gitea/docker-compose.yml`](stacks/gitea/docker-compose.yml) | `/home/ethan/gitea-docker/docker-compose.yml` | Forge Gitea interne |
| [`stacks/homepage/`](stacks/homepage/docker-compose.yml) | `/home/ethan/homepage-docker/` | Page d'accueil Homepage, `.env.example` et fichiers YAML |
| [`stacks/anisette/docker-compose.yml`](stacks/anisette/docker-compose.yml) | `/home/ethan/anisette-docker/docker-compose.yml` | Conteneur `anisette-v3-server` (optionnel) |
| [`pki/`](pki/ca.cnf) | `/home/ethan/homelab-ca/` | Modèles OpenSSL Root CA (`ca.cnf`) et certificat SAN (`leaf.cnf`) |
| [`backups/homelab-backup.sh`](backups/homelab-backup.sh) | `/usr/local/sbin/homelab-backup.sh` | Script de sauvegarde logique quotidienne (VM 101), archive chiffrée `age` |
| [`backups/homelab-health-alert.sh`](backups/homelab-health-alert.sh) | `/usr/local/sbin/homelab-health-alert.sh` | Contrôle quotidien (backup, TLS, disque), alertes `OnFailure`, bannissements Fail2ban & scan LogQL Loki |
| [`backups/nextcloud-copy.sh`](backups/nextcloud-copy.sh) | `/usr/local/sbin/nextcloud-copy.sh` | Copie nocturne Nextcloud 4 To → 1 To (instantanés `rsync --link-dest`, 7 conservés) |
| [`backups/systemd/`](backups/systemd/homelab-backup.timer) | `/etc/systemd/system/` | Services & timers (`03:30` backup, `08:00` santé, toutes les `5 min` veille sécurité Loki) |
| [`backups/proxmox/jobs.cfg`](backups/proxmox/jobs.cfg) | `/etc/pve/jobs.cfg` *(hôte Proxmox)* | Tâche hebdomadaire `vzdump` de 100, 101 et 102 vers le HDD 4 To `hdd-4to` (4 dernières conservées) |
| [`system/51homelab-unattended`](system/51homelab-unattended) | `/etc/apt/apt.conf.d/51homelab-unattended` | Mises à jour de sécurité APT automatiques (sans reboot auto) |
| [`system/docker-daemon.json`](system/docker-daemon.json) | `/etc/docker/daemon.json` | Rotation automatique des logs Docker (`json-file`, `10m` × `3`) |
| [`system/fail2ban/`](system/fail2ban/homelab-ssh.local) | `/etc/fail2ban/` | Protection SSH `sshd` (`nftables`, ban 1 h après 5 échecs) & action alerte Discord |
| [`system/hardening/`](system/hardening/10-homelab-hardening.conf) | `/etc/ssh/sshd_config.d/`, `/etc/sysctl.d/`, `/etc/modprobe.d/` | Durcissement système aligné Lynis (SSH par clé, sysctl noyau/réseau, modprobe, core dumps) |
| [`ansible/`](ansible/playbooks/site.yml) | *(Exécuté depuis Mac via SSH)* | Playbook & rôles IaC (`base`, `docker`, `hardening`, `operations`, `stacks`) idempotents |
| [`.github/workflows/devsecops.yml`](.github/workflows/devsecops.yml) | *(GitHub Actions CI)* | Pipeline DevSecOps : Gitleaks, ShellCheck, validation JSON/YAML/Compose, Trivy et `ansible-lint` |

---

## Documentation détaillée

- [Architecture réseau, PKI et pipeline PowerTrack](docs/architecture.md)
- [Stratégie de sauvegarde et procédures de restauration](docs/backup-restore.md)
- [Audit sécurité Lynis & pipeline DevSecOps CI](docs/security-hardening.md)
- [Infrastructure as Code (Ansible)](docs/ansible-iac.md)

---

## Déploiement / Recréation de l'environnement

1. Provisionner automatiquement `Serveur-Linux` (paquets, Docker, durcissement SSH/UFW/Fail2ban, scripts/timers systemd et arborescence des stacks) via Ansible depuis le poste local : `cd ansible && ansible-playbook playbooks/site.yml --diff`.
2. Restaurer ou recréer les fichiers hors Git (`.env`, `secrets/`, `users_database.yml`, PKI [`pki/`](pki/ca.cnf)) depuis le dernier backup ou les modèles `.env.example`.
3. Démarrer toutes les stacks actives dans l'ordre via `cd ansible && ansible-playbook playbooks/site.yml -e homelab_apply_stacks=true` (ou manuellement en commençant par `stacks/core/docker-compose.yml`).
4. En cas de reconstruction à neuf sans backup, initialiser la base `powertrack` avec [`init-powertrack.sql`](stacks/carnet-force/init-powertrack.sql), créer `powertrack_ro`, importer les workflows `n8n` et configurer Nginx Proxy Manager / la PKI ([`pki/ca.cnf`](pki/ca.cnf), [`pki/leaf.cnf`](pki/leaf.cnf)).

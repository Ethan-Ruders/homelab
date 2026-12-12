# Architecture du Homelab

## 1. Hôte physique et machines virtuelles Proxmox VE

### Hôte `homelab` (`192.168.1.200`, Proxmox VE 9.3)

| Composant | Détail |
| :--- | :--- |
| Machine | Dell Precision T1700 (carte mère `048DY8`, socket LGA 1150) |
| CPU | Intel Xeon E3-1241 v3 (4 cœurs / 8 threads, 3,5 → 3,9 GHz, VT-d actif, pas d'iGPU) |
| RAM | **32 Go** DDR3-1600 non-ECC (4 × 8 Go, maximum de la carte mère), validée `memtester` le 07/12/2026 (0 erreur) |
| Disque système (`sda`) | HDD Seagate 1 To (`ST1000DM003`) : stockages Proxmox `local` (ISO, templates) et `local-lvm` (disques des VMs) |
| Disque données (`sdb`) | **HDD HGST Ultrastar 7K4000 4 To** (`ext4`, label `hdd-4to`, monté par UUID sur `/mnt/hdd-4to` avec `nofail`), stockage Proxmox `hdd-4to` (`backup`, `iso`, `vztmpl`, `images`, `rootdir`). SMART long OK le 08/12/2026 |
| GPU | AMD FirePro W2100 (2 Go) : sert uniquement à la console locale, isolée dans son propre groupe IOMMU |

### Machines virtuelles et conteneurs (répartition du 07/12/2026)

| VMID | Nom | Rôle | RAM allouée | Disque système | Démarrage auto |
| :---: | :--- | :--- | :---: | :---: | :---: |
| `100` | `OPNsense-FW` | Pare-feu, routage inter-réseaux, relais DNS (`192.168.1.22`) et serveur VPN WireGuard | 4 Go | 32 Go | ordre `1` |
| `101` | `Serveur-Linux` | Hôte Ubuntu 26.04 / Docker (`10.0.0.74`) hébergeant l'ensemble des stacks applicatives | 12 Go | 100 Go + 2 disques Nextcloud (voir §7) | ordre `2` |
| `102` | `devbox` (CT LXC non privilégié) | Environnement de développement (`10.0.0.80`), isolé du LAN par `nftables` (sortie Internet uniquement) | 4 Go | 60 Go | ordre `3` |

Environ **12 Go de RAM** restent libres pour l'hôte Proxmox et de futurs services.

### Réseaux
- **`192.168.1.0/24`** : réseau de la box FAI (hôte Proxmox, WAN d'OPNsense `192.168.1.22`, postes de la maison).
- **`10.0.0.0/24`** : LAN interne derrière OPNsense (`vmbr1`, passerelle `10.0.0.1`).
- **`10.10.10.0/24`** : clients du VPN WireGuard.
- Les postes de la maison utilisent **`192.168.1.22`** comme unique serveur DNS (OPNsense relaie vers AdGuard Home sur `Serveur-Linux`).

---

## 2. Réseau, DNS et chiffrement TLS interne

### Réseau Docker partagé (`homelab-net`)
- Le réseau bridge `homelab-net` est déclaré par [`stacks/core/docker-compose.yml`](../stacks/core/docker-compose.yml) et consommé en tant que `external: true` par les autres stacks.
- **Isolation PostgreSQL (`db-net`) :** Le conteneur `postgres-force` n'expose pas le port `5432` sur l'hôte et n'est attaché qu'au réseau Docker interne `db-net` (`--internal`). Seuls `n8n`, `homelab-carriere` et `homelab-carriere-gpse` (membres de `db-net` + `homelab-net`) peuvent l'atteindre.
- **Accès au socket Docker (`socket-proxy-net`) :** Aucun conteneur applicatif ne monte `/var/run/docker.sock`. `alloy` et `homepage` passent par `docker-socket-proxy` (lecture seule : `CONTAINERS`, `INFO`, `EVENTS`, `NETWORKS`, `POST=0`) sur le réseau interne `socket-proxy-net`.
- **Durcissement des conteneurs :** toutes les stacks ont `no-new-privileges`, `mem_limit`, `pids_limit` et `cap_drop: [ALL]` (avec des `cap_add` minimaux pour `authelia` et `cadvisor`, qui n'est plus `privileged`).
- **Pare-feu `Serveur-Linux` :** UFW n'accepte que `10.0.0.0/24` et `10.10.10.0/24`, plus `53`, `80`, `443` et `222` depuis `192.168.1.0/24`. La chaîne `DOCKER-USER` (persistée dans `/etc/ufw/after.rules`) applique le même filtrage aux ports publiés par Docker.
- **Interfaces d'administration restreintes :** L'interface Web de Nginx Proxy Manager (`:81`) et celle de Prometheus (`:9090`) ne sont bindées que sur `127.0.0.1` côté hôte et sont accessibles via reverse proxy HTTPS ou tunnel SSH.

### Résolution DNS, SSO et PKI privée (`*.homelab` & `*.homelab.lan`)
1. **DNS (`adguard-home`) :** Résout les zones internes `*.homelab` et `*.homelab.lan` sur le réseau local et à travers le tunnel WireGuard.
2. **Autorité de certification interne (`pki/ca.cnf`) :** Définit l'autorité racine `Ethan Homelab Root CA` (`C = FR`, `O = Homelab`). Depuis le 01/12/2026, la clé privée de la CA n'est plus sur le serveur : elle est conservée hors ligne (et chiffrée `age`) sur le poste d'administration, jamais dans Git. Pour émettre un nouveau certificat, il faut la ramener temporairement.
3. **Certificat serveur multi-domaines (`pki/leaf.cnf`) :** Couvre les SAN suivants :
   `n8n.homelab`, `gitea.homelab`, `grafana.homelab`, `npm.homelab`, `adguard.homelab`, `metabase.homelab`, `prometheus.homelab`, `opnsense.homelab`, `proxmox.homelab`, `homelab`, `anisette.homelab`, `carriere.homelab`, `*.homelab.lan`, `homelab.lan`.
4. **Terminaison TLS (`nginx-proxy-manager`) :** Présente le certificat wildcard/SAN signé par la Root CA et transfère les requêtes en HTTP interne sur `homelab-net`. Les postes et l'iPhone ne doivent faire confiance qu'au certificat public racine (`homelab-root-ca.crt`).
5. **Portail SSO & OIDC (`authelia` sur `*.homelab.lan`) :**
   - Hébergé par [`stacks/authelia/`](../stacks/authelia/docker-compose.yml) derrière `https://auth.homelab.lan` (cookie de session scopé sur `homelab.lan` pour respecter la *Public Suffix List*, politique `one_factor` activable en `two_factor` TOTP/WebAuthn).
   - **ForwardAuth (`auth_request`)** via [`authelia-location.conf`](../stacks/core/npm-custom/authelia-location.conf) et [`authelia-authrequest.conf`](../stacks/core/npm-custom/authelia-authrequest.conf) devant `home.homelab.lan`, `carriere.homelab.lan` et `prometheus.homelab.lan`. Les anciens hôtes (`homelab`, `carriere.homelab`, `prometheus.homelab`, `grafana.homelab`) redirigent en HTTP `302` vers `*.homelab.lan`.
   - **OIDC natif (PKCE S256)** entre `grafana` (`https://grafana.homelab.lan`) et Authelia, avec validation TLS de la Root CA interne (`/etc/grafana/certs/homelab-root-ca.crt`).
   - Les webhooks `n8n.homelab` restent inchangés et protégés par `X-API-Key` pour l'application iOS **PowerTrack** et les alertes Discord.

---

## 3. Pipeline de post-traitement PowerTrack

L'application iOS **PowerTrack** fonctionne hors-ligne en salle et synchronise les séances validées vers le serveur homelab :

```mermaid
sequenceDiagram
    participant App as App iOS PowerTrack
    participant NPM as Nginx Proxy Manager (TLS)
    participant N8N as n8n (/webhook/powertrack)
    participant PG as postgres-force (DB powertrack)
    participant MCP as Client Coach / Grafana

    App->>NPM: POST https://n8n.homelab/webhook/powertrack (Header X-API-Key)
    NPM->>N8N: Proxy interne HTTP :5678
    alt Ping de test (type = "powertrack_ping")
        N8N-->>App: 200 OK (Respond Pong, aucune écriture SQL)
    else Export séance v2
        N8N->>PG: Upsert idempotent sur seance_id
        PG-->>N8N: Résumé séance + alertes calculées
        N8N-->>App: 200 OK (Respond Saved)
    end
    MCP->>N8N: GET /webhook/powertrack/coach-summary (Header X-API-Key)
    N8N->>PG: Requête lecture seule
    PG-->>N8N: seancesRaw + syntheseServeur + alertesActives
    N8N-->>MCP: 200 OK JSON
```

### Composants SQL ([`init-powertrack.sql`](../stacks/carnet-force/init-powertrack.sql))
- Tables principales : `seances` (clé primaire `seance_id`), `ressentis_seances`, `series_effectuees`.
- Calculs côté base : e1RM, tonnages, synthèses hebdomadaires (`v_seances_synthese`, `v_synthese_hebdo`), fenêtres de progression SBD, récupération glissante, suivi des douleurs sur 30 jours et alertes actives.
- **Accès lecture seule :** Les endpoints d'analyse et tableaux de bord s'appuient sur le rôle PostgreSQL restreint `powertrack_ro`.

---

## 4. Superviseur système, métriques et centralisation des logs

La stack [`stacks/monitoring/docker-compose.yml`](../stacks/monitoring/docker-compose.yml) regroupe :
- **`node-exporter`** : collecte les métriques système de `Serveur-Linux` (`/proc`, `/sys`, `/` en lecture seule).
- **`cadvisor`** : collecte l'utilisation CPU, RAM et réseau par conteneur Docker (`--docker_only=true`, connecté à `default` et `homelab-net`).
- **`prometheus`** : interroge `localhost:9090`, `node-exporter:9100` et `cadvisor:8080` toutes les `15s` ([`prometheus.yml`](../stacks/monitoring/prometheus.yml)).
- **`loki`** : moteur de logs TSDB v13 (`384 Mo` max, `GOMEMLIMIT=256MiB`, [`loki-config.yml`](../stacks/monitoring/loki-config.yml)), rétention locale 14 jours (`336h`), exposé uniquement en interne (`homelab-net` + `127.0.0.1:3100`).
- **`alloy`** : collecteur **Grafana Alloy** (`384 Mo` max, `GOMEMLIMIT=256MiB`, [`config.alloy`](../stacks/monitoring/config.alloy)) ingérant vers Loki :
  - les journaux des conteneurs Docker (via `docker-socket-proxy` sur `tcp://docker-socket-proxy:2375`, labels `container`, `compose_project`) ;
  - les journaux hôtes (`/var/log/auth.log`, `/var/log/syslog`, `/var/log/fail2ban.log`) ;
  - les logs Nginx Proxy Manager (`/home/ethan/npm/data/logs/*_{access,error}.log`, extraction des labels `status`, `method`, `vhost`) ;
  - un récepteur Syslog OPNsense sur `10.0.0.74:1514` (UDP/TCP, limité dans UFW à la passerelle `10.0.0.1`).
- **`grafana`** : exposé derrière `https://grafana.homelab.lan` (redirection `302` depuis `grafana.homelab`) avec persistance dans `grafana_data`, authentification OIDC PKCE via **Authelia**, datasource `Loki` provisionnée automatiquement ([`loki.yml`](../stacks/monitoring/grafana/provisioning/datasources/loki.yml)), deux dashboards métriques ([Système Node Exporter](../stacks/monitoring/dashboards/node-exporter.json) et [Conteneurs cAdvisor](../stacks/monitoring/dashboards/docker-cadvisor.json)) et le dashboard sécurité provisionné [`Homelab — Logs & Sécurité (Loki)`](../stacks/monitoring/grafana/dashboards/logs-security.json) (`uid: homelab-logs-security`).

---

## 5. Tableau de bord (`https://home.homelab.lan`)

Depuis le 12/12/2026, la stack [`stacks/dashboard`](../stacks/dashboard/) remplace Homepage (retirée, dossier serveur `~/homepage-docker.retired-20261212`) et [`stacks/arcane`](../stacks/arcane/) remplace Dockge.
- **Accès :** `home.homelab.lan` (proxy host NPM 14 → `homelab-dashboard:8080`) et l'alias `dash.homelab.lan`, derrière Authelia en **deux facteurs** (groupe `admins`), comme `arcane.homelab.lan`.
- **Lecture (FastAPI, cache rafraîchi toutes les 20 s) :** Docker via `docker-socket-proxy` (lecture seule), Prometheus, Loki (SSH, Fail2ban, Authelia), API Proxmox (utilisateur `dashboard@pve` : `PVEAuditor` sur `/` + rôle `HomelabSnapshot` = `VM.Audit, VM.Snapshot` sur `/vms`), API Arcane (clé statique), Career Radar, et l'état des tâches système écrit toutes les 2 min par [`homelab-dashboard-status.timer`](../stacks/dashboard/host/) dans `/var/lib/homelab-dashboard/status`.
- **Actions (toujours confirmées, journalisées dans SQLite `data/dashboard.db`) :** démarrer / redémarrer / arrêter / mettre à jour un conteneur via Arcane, snapshot Proxmox, sauvegarde chiffrée immédiate (fichier déposé dans `/var/lib/homelab-dashboard/requests`, traité par une liste blanche côté root). Jamais d'action sur Authelia, NPM, AdGuard, Arcane, docker-socket-proxy ni le tableau de bord ; aucune suppression, aucun arrêt de VM.
- **Résumé de la nuit :** calculé par le tableau de bord, envoyé sur Discord à 07:45 (heure de Paris) par `homelab-dashboard-summary.timer` via le webhook n8n des alertes.
- **Ajouts du 12/12/2026 :** favoris, courbes 24 h, thème clair, raccourcis clavier, flux temps réel (`/api/stream`, SSE), logs en direct filtrables, notes de version (Arcane), mises à jour groupées (une par une, arrêt au premier échec), retour à l'image précédente (historique des images tenu par `homelab-dashboard-status.sh`, demande `rollback--<conteneur>` traitée en liste blanche côté root), mode maintenance (fichier `maintenance.json` lu par `homelab-health-alert.sh`, qui tait alors les alertes de pannes mais garde celles de sécurité), relance du scan Career Radar (`n8n execute --id hlCarriereRadar1`), disponibilité 7 j lue en lecture seule dans la base d'Uptime Kuma, compteurs AdGuard lus de façon incrémentale dans `querylog.json`, santé SMART via l'API Proxmox, agenda Nextcloud (jeton d'application `homelab-dashboard`), pays des IP bannies via la base hors ligne DB-IP Lite, réseau OPNsense (clé d'API à fournir), en-têtes de sécurité (CSP, anti-iframe) et limite de 10 actions par minute. Mises à jour automatiques des services chaque nuit à 05 h 30 (réglable par `AUTO_UPDATE_AT` dans le `.env`, vide = désactivées), après la sauvegarde, hors maintenance, une par une, services protégés exclus ; en cas d'échec, arrêt et retour automatique à l'image précédente, et ligne dans le résumé Discord de 07 h 45. Les paquets Ubuntu de sécurité sont déjà mis à jour par unattended-upgrades. Tests des règles : `stacks/dashboard/tests`.
- **Secrets :** `.env` du serveur uniquement (`PROXMOX_TOKEN_*`, `ARCANE_API_KEY`, `NEXTCLOUD_APP_PASSWORD`, `OPNSENSE_KEY/SECRET`), jamais commités.

---

## 6. Durcissement, automatisation Discord (`n8n`) et mises à jour de sécurité

- **Mises à jour de sécurité APT :** `unattended-upgrades` complété par [`system/51homelab-unattended`](../system/51homelab-unattended) (nettoyage automatique des paquets inutilisés, sans redémarrage automatique).
- **Protection intrusion (`Fail2ban` + `UFW`) :**
  - `sshd` protégé par [`system/fail2ban/homelab-ssh.local`](../system/fail2ban/homelab-ssh.local) (backend `systemd` / `nftables`, 5 échecs / 10 min → ban 1 h).
  - Notification Discord immédiate à chaque ban via [`system/fail2ban/homelab-discord.conf`](../system/fail2ban/homelab-discord.conf) et `--fail2ban-ban`.
  - Ports Syslog `1514` UDP/TCP ouverts uniquement depuis OPNsense (`10.0.0.1`).
- **Surveillance & veille automatisées :**
  - [`homelab-alerts.json`](../stacks/n8n/workflows/homelab-alerts.json) : contrôle toutes les 10 minutes les services sur `homelab-net` + PostgreSQL, et n'alerte Discord qu'en cas de changement d'état (anti-spam).
  - [`homelab-backup-alert.json`](../stacks/n8n/workflows/homelab-backup-alert.json) : webhook sécurisé (`X-API-Key`) utilisé par [`homelab-health-alert.sh`](../backups/homelab-health-alert.sh) lors des alertes `OnFailure` de backup, du contrôle quotidien `08:00` (fraîcheur backup < 26 h, certificat `wildcard.homelab.crt` > 30 j, disque < 85 %), des bans Fail2ban (`--fail2ban-ban`) et du scan de logs sécurité Loki toutes les 5 minutes via [`homelab-security-watch.timer`](../backups/systemd/homelab-security-watch.timer) (`ssh_auth_failures`, `npm_5xx`, `npm_4xx_burst`, `docker_fatal`, cooldown 30 min).
  - [`homelab-veille-ia-cyber.json`](../stacks/n8n/workflows/homelab-veille-ia-cyber.json) : veille hebdomadaire publiée chaque dimanche à `10:00` (`Europe/Paris`) sur Discord sous la forme d'un **unique message vocal natif (`flags: 8192`) de 2 à 3 minutes** (sans texte ni URL en dessous), couvrant **IA**, **Cybersécurité (CERT-FR / Krebs / etc.)** et **Ingénierie informatique / Tech (InfoQ, Ars Technica, etc.)**. Le script podcast est rédigé en français par `gemini-3.5-flash`, synthétisé en audio par `gemini-2.5-flash-preview-tts` (voix `Aoede`), puis converti en `OGG Opus` (`48 kHz` mono + forme d'onde) et téléversé vers Discord par le sidecar interne [`stacks/tts/`](../stacks/tts/docker-compose.yml) (`homelab-tts` sur `homelab-net`).
  - [`homelab-carriere-radar.json`](../stacks/n8n/workflows/homelab-carriere-radar.json) & [`stacks/carriere/`](../stacks/carriere/docker-compose.yml) : à `09:00` et `18:00` (`Europe/Paris`), collecte les offres de stages et d'alternances (La Bonne Alternance, portails Thales/Sopra Steria/Nokia/Arkéa, Adzuna optionnel) sur les isochrones voiture IGN `≤ 20–30 min` de Loperhet/Brest, Lannion, Rennes et Caen, score la pertinence par **Google Gemini**, notifie `#stages-alternance` avec liens directs, et expose le suivi + export `.xlsx` sur `https://carriere.homelab.lan` (base PostgreSQL `carriere`). Chaque offre affiche un badge d'ancienneté (vert / orange / rouge) et passe automatiquement en `Expirée` après **40 jours** (stage) ou **60 jours** (alternance), sauf si elle est étoilée ou déjà suivie. **Radar Stages GPSE** (`stages-gpse.homelab.lan`, base `carriere_gpse`) applique la même règle.
- **Routage Discord (4 salons) :**

  | Salon | Contenu |
  | :--- | :--- |
  | `#securite` | Fail2ban, échecs SSH/sudo, rafales ou scans HTTP 4xx NPM |
  | `#infra-backups` | Uptime des services, backups, contrôle quotidien (disque, TLS), OOM Docker, pics 5xx NPM, santé des APIs Carrière |
  | `#veille-tech` | Briefing vocal hebdomadaire IA, Cyber et Tech |
  | `#stages-alternance` | Nouvelles offres uniquement (radar + mail IMAP) |

---

## 7. Cloud personnel Nextcloud (`https://cloud.homelab.lan`)

Déployé le 10/12/2026 pour libérer de la place sur le Mac, l'iPhone et le PC fixe.

| Élément | Détail |
| :--- | :--- |
| Stack | [`stacks/nextcloud/`](../stacks/nextcloud/docker-compose.yml) : `nextcloud:35-apache`, `nextcloud-cron` (tâches de fond toutes les 5 min), `postgres:17-alpine` et `redis:7-alpine` dédiés sur le réseau interne `nc-net`. Seul `nextcloud` est aussi sur `homelab-net` |
| Données | Disque virtuel `scsi1` de 500 Go sur le stockage `hdd-4to` (HDD 4 To), monté sur `/srv/nextcloud` (`/srv/nextcloud/data` → `/var/www/html/data`) |
| Copie | Disque virtuel `scsi2` de 500 Go sur `local-lvm` (HDD 1 To), monté sur `/srv/nextcloud-copy`, alimenté chaque nuit par [`nextcloud-copy.sh`](../backups/nextcloud-copy.sh) |
| Sauvegardes Proxmox | Les deux disques sont marqués `backup=0` : `vzdump` ne recopie pas 500 Go chaque semaine |
| Reverse proxy | Vhost manuel [`http.conf`](../stacks/core/npm-custom/http.conf) dans NPM (certificat `*.homelab.lan`, pas de limite de taille d'upload, pas de mise en tampon). Volontairement sans ForwardAuth Authelia, qui casse les clients WebDAV |
| Exposition | LAN et WireGuard uniquement, aucune redirection de port publique |
| Durcissement | `no-new-privileges`, `cap_drop: [ALL]` avec `cap_add` minimaux, limites mémoire/PIDs, protection anti-bruteforce native de Nextcloud |

Les deux disques étant sur deux HDD physiques différents, la panne de l'un n'emporte pas les fichiers. Il n'y a en revanche **aucune copie hors du serveur** (incendie, vol, surtension) : un stockage distant chiffré reste l'amélioration à prévoir.

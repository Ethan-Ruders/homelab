# Audit Lynis & Pipeline DevSecOps CI

Ce document résume le durcissement système mesuré sur **`Serveur-Linux` (VM 101, Ubuntu 26.04.1 LTS)** via **Lynis `3.1.6`**, ainsi que la chaîne **DevSecOps CI** exécutée sur GitHub Actions.

---

## 1. Résultats d'audit Lynis (avant → après durcissement)

| Métrique | Avant durcissement | Après durcissement | Évolution |
| :--- | :---: | :---: | :---: |
| **Hardening Index (`lynis`)** | `64` | **`74`** | **`+10` points** |
| **Tests exécutés** | `265` | `265` | — |
| **Suggestions Lynis** | `49` | **`36`** | **`-13` suggestions** |
| **Surcoût RAM** | — | **`0 Mo`** | Aucun daemon ajouté |

*Avertissements résiduels connus (`2`) : `KRNL-5830` (redémarrage noyau ultérieur possible hors fenêtre) et `NETW-2705` (1 résolveur DNS configuré côté Netplan).*

### Suivi du score

| Date | Hardening Index | Warnings | Suggestions | Commentaire |
| :--- | :---: | :---: | :---: | :--- |
| Baseline | `64` | — | `49` | Avant tout durcissement |
| 24/11/2026 | `74` | `2` | `36` | Durcissement OS / SSH / sysctl |
| 01/12/2026 | `70` | `2` | `36` | Après l'audit complet et le reboot. Les 4 points perdus viennent de `PKGS-7392` (mises à jour de sécurité `git`/`jq` sorties le jour même), pas d'une régression |

Lynis n'audite que l'OS de la VM : il ne voit pas les mesures Docker, Proxmox et sauvegardes décrites ci-dessous.

---

## 1 bis. Audit complet du 01/12/2026 (hors 2FA)

| Périmètre | Mesures appliquées |
| :--- | :--- |
| **Proxmox (`192.168.1.200`)** | SSH par clé uniquement (`PasswordAuthentication no`, `MaxAuthTries 3`), `fail2ban` (`sshd`), `pve-firewall` activé (`policy_in: DROP`, `22`/`8006`/ICMP depuis `192.168.1.0/24`), `rpcbind` et `spiceproxy` désactivés, paquets à jour |
| **Sauvegardes & PKI** | Archives quotidiennes chiffrées `age` (clé publique seule sur le serveur), clé privée de la Root CA retirée du serveur et conservée hors ligne |
| **Reverse proxy NPM** | En-têtes globaux `Strict-Transport-Security`, `X-Content-Type-Options`, `Referrer-Policy` ([`http_top.conf`](../stacks/core/npm-custom/http_top.conf), [`server_proxy.conf`](../stacks/core/npm-custom/server_proxy.conf)) |
| **Gitea** | `DISABLE_REGISTRATION = true`, `REQUIRE_SIGNIN_VIEW = true` |
| **Docker** | `docker-socket-proxy` en lecture seule, réseaux internes `db-net` et `socket-proxy-net`, `cadvisor` non privilégié, `cap_drop: [ALL]`, `no-new-privileges`, limites mémoire et PIDs sur toutes les stacks |
| **Applications Carrière** | Validation des URL (`http`/`https` uniquement) côté API et `safeUrl()` côté front contre les XSS `javascript:` |
| **Pare-feu `Serveur-Linux`** | UFW limité à `10.0.0.0/24` et `10.10.10.0/24`, plus `53`/`80`/`443`/`222` depuis `192.168.1.0/24` (SSH non exposé à la box). Chaîne `DOCKER-USER` persistante |
| **`devbox` (CT 102)** | `nftables` bloque toute nouvelle connexion vers `10.0.0.0/24` et `192.168.1.0/24` (Internet uniquement), SSH `MaxAuthTries 3`, `AllowTcpForwarding no` |
| **Comptes** | `ethan` retiré du groupe `lxd`, suppression du `sudo` sans mot de passe |

**Reste à faire :** 2FA (Authelia `two_factor`, Proxmox TOTP), volontairement reportée.

---

## 2. Contrôles de durcissement appliqués (`system/hardening/`)

1. **Durcissement SSH (`10-homelab-hardening.conf` → `/etc/ssh/sshd_config.d/`)**
   - Préfixé `10-` pour primer sur `/etc/ssh/sshd_config.d/50-cloud-init.conf` (`PasswordAuthentication yes`).
   - Authentification par clé uniquement (`PasswordAuthentication no`, `KbdInteractiveAuthentication no`, `AuthenticationMethods publickey`, `PermitRootLogin no`).
   - Surface réduite : `MaxAuthTries 3`, `MaxSessions 4`, `LoginGraceTime 30`, `X11Forwarding no`, `AllowAgentForwarding no`, `AllowTcpForwarding local`, `LogLevel VERBOSE`, bannière légale `/etc/issue.net`.
2. **Noyau & pile réseau (`98-homelab-hardening.conf` → `/etc/sysctl.d/`)**
   - `kernel.kptr_restrict = 2`, `kernel.dmesg_restrict = 1`, `kernel.yama.ptrace_scope = 1`, `kernel.sysrq = 0`, `kernel.unprivileged_bpf_disabled = 1`, `net.core.bpf_jit_harden = 2`.
   - Protections FS : `fs.suid_dumpable = 0`, `fs.protected_hardlinks = 1`, `fs.protected_symlinks = 1`, `fs.protected_fifos = 2`, `fs.protected_regular = 2`.
   - Réseau IPv4/IPv6 : `rp_filter = 1`, `tcp_syncookies = 1`, `tcp_rfc1337 = 1`, `log_martians = 1`, désactivation des redirections ICMP et du source routing (tout en préservant `net.ipv4.ip_forward = 1` indispensable au réseau Docker).
3. **Surface noyau & core dumps**
   - [`99-homelab-blacklist.conf`](../system/hardening/99-homelab-blacklist.conf) : désactivation des protocoles inutilisés (`dccp`, `sctp`, `rds`, `tipc`) et systèmes de fichiers exotiques (`cramfs`, `freevxfs`, `hfs`, `hfsplus`, `udf`).
   - [`99-homelab-nocoredump.conf`](../system/hardening/99-homelab-nocoredump.conf) : `* hard core 0`.
4. **Permissions & umask système**
   - Permissions restreintes sur `/etc/crontab`, `/etc/ssh/sshd_config` (`600`) et `/etc/cron.*` (`700`).
   - `UMASK 027` dans `/etc/login.defs`.
5. **Défense en profondeur existante**
   - Pare-feu `UFW` + `nftables`, `Fail2ban` (`sshd` + alerte Discord immédiate), SSO **Authelia** (`*.homelab.lan`), et centralisation + détection LogQL (`Loki` + `Grafana Alloy` + `homelab-security-watch.timer`).

L'ensemble de ces fichiers de configuration est sauvegardé automatiquement dans l'archive chiffrable quotidienne produite par [`backups/homelab-backup.sh`](../backups/homelab-backup.sh).

---

## 3. Pipeline DevSecOps CI ([`.github/workflows/devsecops.yml`](../.github/workflows/devsecops.yml))

Déclenché à chaque `push` / `pull_request` sur `main` et chaque lundi à `07:00 UTC`, avec le principe du **moindre privilège** (`permissions: contents: read`) et exécution via les **conteneurs officiels GHCR** (réduction du risque *supply chain* par rapport à des actions tierces) :

| Job CI | Outil | Portée |
| :--- | :--- | :--- |
| **`secret-scan`** | `ghcr.io/gitleaks/gitleaks:latest` | Analyse complète de l'historique Git (`.gitleaks.toml`) |
| **`shell-and-config-lint`** | `bash -n`, `ShellCheck`, Python JSON/YAML, `docker compose config -q` | Validation syntaxique et statique des scripts, dashboards, YAML et des 10 stacks Compose |
| **`trivy-security-scan`** | `ghcr.io/aquasecurity/trivy:latest` | Détection des mauvaises configurations IaC (`HIGH,CRITICAL`) et vulnérabilités/secrets (`CRITICAL`) avec exceptions documentées dans `.trivyignore` |

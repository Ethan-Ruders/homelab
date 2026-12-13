# AGENTS.md — homelab

> Instructions communes à Claude Code et Antigravity. Stable. Moins de 150 lignes. Pas de secrets.
> L'état courant est dans `.ai/HANDOFF.md`.

## Projet
- But : infrastructure-as-code et doc du homelab personnel d'Ethan (Proxmox, OPNsense, services Docker sur Serveur-Linux VM 101).
- Statut : production (usage personnel)

## Stack
- Docker Compose par service (`stacks/<service>/`), Ansible, apps Python (FastAPI) pour Career Radar et le tableau de bord
- PostgreSQL 15 (`postgres-force`), n8n, NPM + Authelia, AdGuard, Uptime Kuma, Prometheus/Loki/Grafana

## Commandes
- Déployer un radar : `stacks/radar-common/deploy.sh carriere|carriere-gpse` (sur le serveur : tests, sauvegarde, migrations, retour arrière auto)
- Tests / vérification : pytest dans `stacks/*/tests/` ; CI GitHub `devsecops.yml` (gitleaks, trivy)

## Architecture
- `stacks/` : un dossier par service (compose, app, tests) ; `stacks/radar-common/` : code partagé des deux radars
- `ansible/`, `system/`, `pki/`, `backups/` : config hôte, PKI interne, scripts de sauvegarde ; `docs/` : doc (en partie obsolète)

## Conventions et interdits
- Jamais de secret ni de `.env` dans le dépôt ; ne jamais lire les clés privées (clé age, CA hors ligne)
- Pas de push sans demande ; demander avant de toucher Livebox, Proxmox ou OPNsense
- Ne supprimer aucun fichier local d'Ethan ; Radar Carrière et Radar GPSE restent deux services séparés

<!-- memoire-partagee -->
## Mémoire partagée Claude Code / Antigravity
Deux agents (Claude Code et Antigravity) travaillent à tour de rôle sur ce projet. Ils ne partagent rien d'autre que les fichiers `.ai/`. **Si `.ai/HANDOFF.md` existe :**
- **Au démarrage :** lis `.ai/HANDOFF.md` (souvent déjà chargé dans ton contexte) et `.ai/PREFERENCES.md` s'il existe, puis compare avec `git log --oneline -10` et `git status --short`. Des commits plus récents que le « Dernier commit connu » = l'autre agent a été coupé avant sa passation : lis-les avant d'agir.
- **Avant un choix d'architecture :** vérifie `.ai/DECISIONS.md` ; ne contredis pas une décision « Acceptée » sans le dire.
- **Pendant la session :** après chaque étape significative (commit, bug résolu, décision), mets à jour la section « En cours » de `.ai/HANDOFF.md` en 1 à 3 lignes : une limite d'usage peut couper la session à tout moment.
- **« prépare la passation » / `/passation`** et **« reprends le travail » / `/reprise`** : suis les skills du même nom.
- Ta mémoire interne n'est pas vue par l'autre agent : tout ce qui sert aux deux va dans `.ai/`.
- **Jamais de secrets** (clés, tokens, mots de passe, URLs avec identifiants) dans `.ai/` ni dans ce fichier.

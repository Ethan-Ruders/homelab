# HANDOFF — état courant de homelab

> Réécrit (pas allongé) à chaque passation. Cible : 60 lignes max. Pas de secrets.

## Méta
- Mis à jour : 2026-12-13 13:15 par Claude Code
- Branche : main (non poussée)
- Dernier commit connu : 23840d3 n8n : exports des workflows Career Radar sans métadonnées de compte, au format du dépôt (+ commit « chore(ai): passation »)

## Objectif en cours
Stabiliser Career Radar v2 et le tableau de bord home.homelab.lan, puis remettre la doc du dépôt à jour.

## Fait lors de la dernière session
- Career Radar (carriere.homelab.lan, conteneur homelab-carriere) : collecteur Capgemini réparé (nouvelle URL jobstream).
- Career Radar v2 : kanban, relances, lettres via Gemini, carte, agenda iCal hors Authelia (jeton), PWA, notifications n8n vers Discord toutes les 15 min.
- Module commun stacks/radar-common partagé avec Radar GPSE (les deux services restent séparés).
- Déploiement : stacks/radar-common/deploy.sh carriere|carriere-gpse (tests, sauvegarde, migrations, retour arrière auto testé, environ 47 s de coupure).
- Tout est fusionné dans main @23840d3.
- Tableau de bord home.homelab.lan : 22 améliorations (@f0c6826) ; mises à jour auto des conteneurs à 5 h 30, après la sauvegarde de 4 h 30, sauf Authelia, NPM, AdGuard, Arcane et le tableau de bord.
- Mémoire partagée initialisée : .ai/, AGENTS.md (rempli), CLAUDE.md, .agents/rules.

## En cours (mis à jour au fil de l'eau)
- Rien de commencé. Liste de 33 améliorations Career Radar à trier : /Users/ethanruders/application/carriere-ameliorations.md (hors dépôt).

## Prochaines étapes (ordre de priorité)
1. Uptime Kuma : faire sonder /health des radars (sur / il voit Authelia et reste vert).
2. Widget Career Radar du tableau de bord : limiter ou paginer au lieu de charger 500 offres d'un coup.
3. Mettre à jour la doc obsolète du dépôt (jobs.cfg, docs/architecture.md).
4. Trier les 33 améliorations Career Radar et choisir le prochain lot.
5. DNS hors maison : tester WireGuard « À la demande » hors Wi-Fi maison.
6. PowerTrack (duo avec Adrien) : jalon du 19/12, hors de ce dépôt.

## Problèmes connus / bugs ouverts
- Doc du dépôt obsolète (jobs.cfg, architecture.md).
- Ports Ethernet de la Livebox qui se figent.
- DNS 192.168.1.22 à régler à la main sur chaque appareil (la Livebox ne permet pas de le changer).
- Synchro Nextcloud limitée par le Wi-Fi du Mac.
- Career Radar : source LBA à 0 offre (normal en décembre, offres de février à mai).
- Widget Career Radar du tableau de bord : charge 500 offres d'un coup.

## Points d'attention pour l'agent suivant
- Retour arrière Career Radar sur le serveur : ~/backups/deploy et ~/backups/carriere-v2-20261213, images *:v1-20261213.
- Clé Adzuna de GPSE gardée volontairement (masquée dans les logs) : ne pas la « corriger ».
- Demander avant de toucher Livebox, Proxmox ou OPNsense.
- Ne supprimer aucun fichier local d'Ethan ; ne jamais lire la clé age, la CA hors ligne ni un .env.
- Aucun travail non commité au moment de la passation.

## Fichiers modifiés récemment
- 5fd4585..23840d3 : stacks/carriere/ (app, migration 002, tests), stacks/dashboard/ (app, host, tests), stacks/radar-common/ (nouveau, deploy.sh), stacks/n8n/workflows/ (radar, notifications, proxy Gemini).
- Passation : .ai/, AGENTS.md, CLAUDE.md, .agents/rules/memoire-handoff.md.

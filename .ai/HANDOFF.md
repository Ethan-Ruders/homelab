# HANDOFF — état courant de homelab

> Réécrit (pas allongé) à chaque passation. Cible : 60 lignes max. Pas de secrets.

## Méta
- Mis à jour : 2026-12-14 17:27 par Antigravity
- Branche : main (non poussée)
- Dernier commit connu : 66d17af chore(ai): passation (base applicative : 23840d3)

## Objectif en cours
Synchroniser les services du homelab sur les appareils d'Ethan (iPhone, Mac, PC fixe), puis stabiliser Career Radar v2, le tableau de bord et la doc du dépôt.

## Fait lors de la dernière session
- Immich (`https://photos.homelab.lan`) connecté sur l'iPhone d'Ethan : vhost NPM vérifié (`client_max_body_size 50000M`, `/api/server/ping` OK), mot de passe admin réinitialisé via `immich-admin`, sauvegarde iOS v3 en cours (4 914 médias).
- Accès LAN direct iPhone activé via DNS Wi-Fi maison `192.168.1.22` (plus besoin de WireGuard à la maison).
- Base applicative inchangée depuis `23840d3` (Career Radar v2, `stacks/radar-common`, `deploy.sh`, tableau de bord `home.homelab.lan` + mises à jour auto 5 h 30).

## En cours (mis à jour au fil de l'eau)
- Synchro des services sur iPhone / Mac / PC fixe : Immich iPhone fait ; reste Vaultwarden (`https://vault.homelab.lan`), Nextcloud, Radar Carrière (PWA + iCal), PowerTrack.
- Liste de 33 améliorations Career Radar à trier : `/Users/ethanruders/application/carriere-ameliorations.md` (hors dépôt).

## Prochaines étapes (ordre de priorité)
1. Poursuivre la synchro des appareils : Vaultwarden (`https://vault.homelab.lan`, app Bitwarden + enregistrement du nouveau mdp Immich), puis Nextcloud, Radar Carrière PWA/iCal et PowerTrack.
2. Uptime Kuma : faire sonder `/health` des radars (sur `/` il voit Authelia et reste vert).
3. Widget Career Radar du tableau de bord : limiter ou paginer au lieu de charger 500 offres d'un coup.
4. Mettre à jour la doc obsolète du dépôt (`jobs.cfg`, `docs/architecture.md`).
5. Trier les 33 améliorations Career Radar et choisir le prochain lot.
6. DNS hors maison : tester WireGuard « À la demande » hors Wi-Fi maison.
7. PowerTrack (duo avec Adrien) : jalon du 19/12, hors de ce dépôt.

## Problèmes connus / bugs ouverts
- Doc du dépôt obsolète (`jobs.cfg`, `architecture.md`).
- Ports Ethernet de la Livebox qui se figent.
- DNS `192.168.1.22` à régler à la main sur chaque appareil (la Livebox ne permet pas de le changer).
- Synchro Nextcloud limitée par le Wi-Fi du Mac.
- Career Radar : source LBA à 0 offre (normal en décembre, offres de février à mai).
- Widget Career Radar du tableau de bord : charge 500 offres d'un coup.

## Points d'attention pour l'agent suivant
- Retour arrière Career Radar sur le serveur : `~/backups/deploy` et `~/backups/carriere-v2-20261213`, images `*:v1-20261213`.
- Clé Adzuna de GPSE gardée volontairement (masquée dans les logs) : ne pas la « corriger ».
- Demander avant de toucher Livebox, Proxmox ou OPNsense.
- Ne supprimer aucun fichier local d'Ethan ; ne jamais lire la clé age, la CA hors ligne ni un `.env`.
- Aucun code applicatif non commité au moment de la passation.

## Fichiers modifiés récemment
- `.ai/HANDOFF.md`, `.ai/JOURNAL.md` (passation Antigravity).
- Base applicative : `5fd4585..23840d3` (`stacks/carriere/`, `stacks/dashboard/`, `stacks/radar-common/`, `stacks/n8n/workflows/`).

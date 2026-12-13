# DECISIONS — registre des décisions

> Une entrée par décision durable, plus récentes EN HAUT, 5 lignes max.
> On n'efface pas : on marque « Remplacée par D-XXX ».

## D-004 — France Travail via alertes mail (2026-12-13)
- Statut : Acceptée
- Décision : offres France Travail reçues par alertes e-mail ; la source API France Travail est retirée de Career Radar.

## D-003 — Mises à jour auto des conteneurs à 5 h 30 (2026-12-13)
- Statut : Acceptée
- Décision : mise à jour nocturne après la sauvegarde de 4 h 30, retour arrière si échec ; exclus : Authelia, NPM, AdGuard, Arcane, tableau de bord.

## D-002 — Module radar-common et deploy.sh (2026-12-13)
- Statut : Acceptée
- Décision : collecteurs partagés dans stacks/radar-common, mais Career Radar et Radar GPSE restent deux services distincts.
- Déploiement uniquement via deploy.sh (tests, sauvegarde, migrations, retour arrière auto).

## D-001 — Mémoire partagée Claude Code / Antigravity (2026-12-13)
- Statut : Acceptée
- Décision : AGENTS.md (stable) + .ai/ (HANDOFF, DECISIONS, JOURNAL), skills /passation et /reprise.

"""Réglages modifiables dans l'interface (table `reglages`), avec valeurs par défaut."""
from __future__ import annotations

from datetime import date
import json
import time
from typing import Any

DEFAULTS: dict[str, Any] = {
    # Fenêtre de stage visée
    "stage_debut_min": "2027-05-27",
    "stage_fin_max": "2027-08-20",
    "stage_duree_min": 10,
    "stage_duree_max": 12,
    # Scoring / expiration
    "score_seuil_ignore": 55,
    "score_seuil_prioritaire": 85,
    "expiration_stage_jours": 40,
    "expiration_alternance_jours": 60,
    # Relances
    "relance_delai_jours": 10,
    "relance_modele": (
        "Objet : Suivi de ma candidature — {titre}\n\n"
        "Madame, Monsieur,\n\n"
        "Le {date_candidature}, je vous ai adressé ma candidature pour le poste « {titre} » "
        "au sein de {entreprise}. Je me permets de revenir vers vous afin de savoir si mon dossier "
        "a pu retenir votre attention.\n\n"
        "Je reste très motivé par cette opportunité et disponible pour un entretien à votre convenance.\n\n"
        "Je vous prie d'agréer, Madame, Monsieur, l'expression de mes salutations distinguées.\n\n"
        "Ethan Ruders"
    ),
    # Notifications Discord
    "notif_relances_heure": 8,
    "notif_resume_hebdo_jour": 6,  # 0 = lundi … 6 = dimanche
    "notif_resume_hebdo_heure": 18,
    "notif_check_apis_heure": 7,
    "alerte_source_echecs_consecutifs": 2,
    # Purge
    "purge_offres_mois": 6,
    "purge_collectes_jours": 120,
    # Secrets à faire tourner : [{"nom": ..., "expire_le": "AAAA-MM-JJ", "note": ...}]
    "secrets_suivi": [],
}

_CACHE: dict[str, Any] = {"t": 0.0, "v": None}
_TTL = 15.0


def invalidate() -> None:
    _CACHE["t"] = 0.0


def load(cur) -> dict[str, Any]:
    """Return defaults overlaid with DB values (cached 15 s)."""
    now = time.monotonic()
    if _CACHE["v"] is not None and now - _CACHE["t"] < _TTL:
        return dict(_CACHE["v"])
    values = dict(DEFAULTS)
    try:
        cur.execute("SELECT cle, valeur FROM reglages")
        for row in cur.fetchall():
            if row["cle"] in DEFAULTS:
                values[row["cle"]] = row["valeur"]
    except Exception:  # table absente (migration non appliquée) : valeurs par défaut
        cur.connection.rollback()
    _CACHE.update(t=now, v=values)
    return dict(values)


def _coerce(key: str, value: Any) -> Any:
    default = DEFAULTS[key]
    if isinstance(default, bool):
        return bool(value)
    if isinstance(default, int):
        return int(value)
    if isinstance(default, list):
        if not isinstance(value, list):
            raise ValueError(f"{key} doit être une liste")
        return value
    if key.startswith("stage_") and key.endswith(("_min", "_max")) and "duree" not in key:
        return date.fromisoformat(str(value)).isoformat()
    return str(value)


def save(cur, updates: dict[str, Any]) -> dict[str, Any]:
    for key, value in updates.items():
        if key not in DEFAULTS:
            raise ValueError(f"Réglage inconnu : {key}")
        val = _coerce(key, value)
        cur.execute(
            """
            INSERT INTO reglages (cle, valeur, updated_at) VALUES (%s, %s::jsonb, NOW())
            ON CONFLICT (cle) DO UPDATE SET valeur = EXCLUDED.valeur, updated_at = NOW()
            """,
            (key, json.dumps(val)),
        )
    invalidate()
    return load(cur)


def stage_window(s: dict[str, Any]) -> tuple[int, int, date, date]:
    return (
        int(s["stage_duree_min"]),
        int(s["stage_duree_max"]),
        date.fromisoformat(s["stage_debut_min"]),
        date.fromisoformat(s["stage_fin_max"]),
    )

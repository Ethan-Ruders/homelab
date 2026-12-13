"""Career Radar v2 : réglages, profil, sources, pipeline, relances, statistiques, carte,
lettres de motivation, agenda iCal et notifications Discord (relayées par n8n)."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import json
import logging
import os
import re
import secrets
import time
from typing import Any, Literal
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, Field

from . import settings as reglages
from .db import db_cursor
from .healthcheck import run_api_health_checks

BASE_DIR = __import__("pathlib").Path(__file__).resolve().parent
INACTIVE_SQL = "('Ignorée', 'Expirée')"


def _serialize_dates(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for r in rows:
        for k, v in list(r.items()):
            if hasattr(v, "isoformat"):
                r[k] = v.isoformat()
    return rows


def require_internal_key(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> None:
    import hmac

    expected = os.environ.get("CARRIERE_INTERNAL_API_KEY", "").strip()
    if not expected or not x_api_key or not hmac.compare_digest(x_api_key, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")


def load_settings(cur) -> dict[str, Any]:
    from .main import load_settings as _load  # import tardif : évite l'import circulaire

    return _load(cur)

logger = logging.getLogger(__name__)
router = APIRouter()
PARIS = ZoneInfo("Europe/Paris")
STATIC_DIR = BASE_DIR / "static"

N8N_GEMINI_URL = os.environ.get("N8N_GEMINI_WEBHOOK", "http://n8n:5678/webhook/carriere-gemini")
GEMINI_MODEL = "gemini-3.8-flash"
GEMINI_FALLBACK_MODEL = "gemini-3.5-flash-lite"

ZONE_LABELS = {"loperhet": "Loperhet / Brest", "lannion": "Lannion", "rennes": "Rennes", "caen": "Caen"}
ACTIVE_CANDIDATURE = ("Postulée", "Relancée", "En attente")
SOURCE_LABELS = {
    "france_travail": "France Travail",
    "lba": "La bonne alternance",
    "thales_workday": "Thales",
    "naval_group_rss": "Naval Group (RSS)",
    "orange_jobs": "Orange",
    "ovhcloud_careers": "OVHcloud",
    "cloud_temple_lucca": "Cloud Temple",
    "capgemini_api": "Capgemini",
    "cea_rss": "CEA (RSS)",
    "sopra_smartrecruiters": "Sopra Steria",
    "nokia_hcm": "Nokia",
    "arkea_rss": "Crédit Mutuel Arkéa (RSS)",
    "adzuna": "Adzuna",
}


def _now_paris() -> datetime:
    return datetime.now(PARIS)


def _fr_date(d: date | datetime | str | None) -> str:
    if not d:
        return ""
    if isinstance(d, str):
        d = date.fromisoformat(d[:10])
    return d.strftime("%d/%m/%Y")


# --------------------------------------------------------------------------------------
# Réglages & profil
# --------------------------------------------------------------------------------------


@router.get("/api/reglages")
def get_reglages():
    with db_cursor(commit=False) as cur:
        return {"valeurs": reglages.load(cur), "defauts": reglages.DEFAULTS}


@router.put("/api/reglages")
def put_reglages(payload: dict[str, Any]):
    try:
        with db_cursor() as cur:
            values = reglages.save(cur, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _SUMMARY_CACHE["t"] = 0.0
    return {"valeurs": values}


class ProfilPayload(BaseModel):
    entete: str | None = Field(default=None, max_length=2000)
    cv_texte: str | None = Field(default=None, max_length=20000)
    preferences: str | None = Field(default=None, max_length=8000)
    exemples_lettres: str | None = Field(default=None, max_length=40000)


def _load_profil(cur) -> dict[str, Any]:
    cur.execute("SELECT entete, cv_texte, preferences, exemples_lettres, updated_at FROM profil WHERE id = 1")
    row = cur.fetchone()
    return _serialize_dates([dict(row)])[0] if row else {}


@router.get("/api/profil")
def get_profil():
    with db_cursor(commit=False) as cur:
        return _load_profil(cur)


@router.put("/api/profil")
def put_profil(payload: ProfilPayload):
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="Rien à enregistrer")
    sets = ", ".join(f"{k} = %s" for k in updates)
    with db_cursor() as cur:
        cur.execute(f"UPDATE profil SET {sets}, updated_at = NOW() WHERE id = 1", list(updates.values()))
        return _load_profil(cur)


# --------------------------------------------------------------------------------------
# Relances
# --------------------------------------------------------------------------------------


def relances_dues(cur, cfg: dict[str, Any] | None = None, horizon_jours: int = 0) -> list[dict[str, Any]]:
    """Candidatures sans réponse depuis `relance_delai_jours` (offres et spontanées)."""
    cfg = cfg or reglages.load(cur)
    delai = int(cfg["relance_delai_jours"])
    cur.execute(
        """
        SELECT 'offre' AS entite_type, id, entreprise_nom AS nom, titre AS detail, zone, statut,
               date_candidature AS date_action, date_relance, url_directe AS url,
               (COALESCE(date_relance, date_candidature) + %s)::date AS relance_le
        FROM offres
        WHERE statut IN ('Postulée', 'Relancée', 'En attente')
          AND date_candidature IS NOT NULL
          AND COALESCE(date_relance, date_candidature) + %s <= CURRENT_DATE + %s
        UNION ALL
        SELECT 'entreprise', id, nom, COALESCE(spontanee_raison, libelle_naf, ''), zone, statut,
               date_contact, date_relance, COALESCE(url_carrieres, site_web, url_lba, ''),
               (COALESCE(date_relance, date_contact) + %s)::date
        FROM entreprises
        WHERE statut IN ('Contactée', 'Relancée', 'En attente')
          AND date_contact IS NOT NULL
          AND COALESCE(date_relance, date_contact) + %s <= CURRENT_DATE + %s
        ORDER BY relance_le ASC
        LIMIT 100
        """,
        (delai, delai, horizon_jours, delai, delai, horizon_jours),
    )
    return _serialize_dates([dict(r) for r in cur.fetchall()])


@router.get("/api/relances")
def get_relances(horizon: int = Query(default=0, ge=0, le=30)):
    with db_cursor(commit=False) as cur:
        return relances_dues(cur, horizon_jours=horizon)


def _fill_template(tpl: str, data: dict[str, Any]) -> str:
    def repl(m: re.Match) -> str:
        return str(data.get(m.group(1), m.group(0)))

    return re.sub(r"\{(\w+)\}", repl, tpl)


@router.get("/api/offres/{offer_id}/relance")
def relance_text(offer_id: int):
    with db_cursor(commit=False) as cur:
        cfg = reglages.load(cur)
        cur.execute("SELECT id, titre, entreprise_nom, date_candidature, contact_info FROM offres WHERE id = %s", (offer_id,))
        o = cur.fetchone()
    if not o:
        raise HTTPException(status_code=404, detail="Offre introuvable")
    text = _fill_template(
        cfg["relance_modele"],
        {
            "titre": o["titre"],
            "entreprise": o["entreprise_nom"],
            "date_candidature": _fr_date(o["date_candidature"]) or "récemment",
            "contact": o["contact_info"] or "",
        },
    )
    return {"texte": text}


# --------------------------------------------------------------------------------------
# Résumé léger (widget du tableau de bord) et feedback de score
# --------------------------------------------------------------------------------------

_SUMMARY_CACHE: dict[str, Any] = {"t": 0.0, "v": None}


@router.get("/api/summary")
def get_summary():
    now = time.monotonic()
    if _SUMMARY_CACHE["v"] is not None and now - _SUMMARY_CACHE["t"] < 60:
        return _SUMMARY_CACHE["v"]
    with db_cursor(commit=False) as cur:
        cfg = load_settings(cur)
        cur.execute(
            f"""
            SELECT
              COUNT(*) FILTER (WHERE statut = 'À voir')::int AS a_voir,
              COUNT(*) FILTER (WHERE statut = 'À postuler')::int AS a_postuler,
              COUNT(*) FILTER (WHERE statut IN ('Postulée', 'Relancée', 'En attente'))::int AS candidatures,
              COUNT(*) FILTER (WHERE statut = 'Entretien')::int AS entretiens,
              COUNT(*) FILTER (WHERE statut NOT IN {INACTIVE_SQL})::int AS actives,
              COUNT(*) FILTER (WHERE created_at >= NOW() - INTERVAL '24 hours')::int AS nouvelles_24h,
              COUNT(*) FILTER (WHERE score_ia IS NULL AND statut NOT IN {INACTIVE_SQL})::int AS a_scorer
            FROM offres
            """
        )
        counts = dict(cur.fetchone())
        cur.execute(
            f"""
            SELECT id, titre, entreprise_nom, type_contrat, zone, ville, score_ia, url_directe, statut
            FROM offres
            WHERE statut IN ('À voir', 'À postuler') AND score_ia IS NOT NULL
            ORDER BY score_ia DESC, created_at DESC
            LIMIT 5
            """
        )
        top = [dict(r) for r in cur.fetchall()]
        relances = relances_dues(cur, cfg)
        cur.execute(
            "SELECT id, titre, entreprise_nom, date_entretien FROM offres "
            "WHERE date_entretien >= NOW() - INTERVAL '2 hours' ORDER BY date_entretien LIMIT 5"
        )
        entretiens = _serialize_dates([dict(r) for r in cur.fetchall()])
        sources = sources_status(cur, cfg)
    result = {
        **counts,
        "top": top,
        "relances_dues": len(relances),
        "relances": relances[:5],
        "prochains_entretiens": entretiens,
        "sources_en_panne": [s["id"] for s in sources if s["etat"] == "panne"],
        "genere_le": _now_paris().isoformat(),
    }
    _SUMMARY_CACHE.update(t=now, v=result)
    return result


class FeedbackPayload(BaseModel):
    vote: Literal[-1, 1] | None = None
    note: str | None = Field(default=None, max_length=500)


@router.post("/api/offres/{offer_id}/feedback")
def score_feedback(offer_id: int, payload: FeedbackPayload):
    with db_cursor() as cur:
        cur.execute(
            "UPDATE offres SET score_feedback = %s, score_feedback_note = %s, updated_at = NOW() WHERE id = %s "
            "RETURNING id, score_feedback, score_feedback_note",
            (payload.vote, (payload.note or "").strip() or None, offer_id),
        )
        row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Offre introuvable")
    return dict(row)


def build_scoring_context(cur) -> dict[str, Any]:
    """Profil + corrections récentes, injectés dans le prompt Gemini par n8n."""
    profil = _load_profil(cur)
    cur.execute(
        """
        SELECT titre, entreprise_nom, type_contrat, score_ia, domaine_ia, score_feedback, score_feedback_note
        FROM offres
        WHERE score_feedback IS NOT NULL AND score_ia IS NOT NULL
        ORDER BY updated_at DESC
        LIMIT 15
        """
    )
    corrections = []
    for r in cur.fetchall():
        corrections.append({
            "offre": f"{r['titre']} — {r['entreprise_nom']} ({r['type_contrat']})",
            "score_donne": r["score_ia"],
            "avis_ethan": "trop bas, offre intéressante" if r["score_feedback"] == 1 else "trop haut, offre peu intéressante",
            "commentaire": r["score_feedback_note"] or "",
        })
    return {
        "preferences": (profil.get("preferences") or "").strip()[:3000],
        "cv": (profil.get("cv_texte") or "").strip()[:3000],
        "corrections": corrections,
    }


# --------------------------------------------------------------------------------------
# Sources
# --------------------------------------------------------------------------------------


def sources_status(cur, cfg: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    cfg = cfg or reglages.load(cur)
    seuil = int(cfg["alerte_source_echecs_consecutifs"])
    cur.execute(
        """
        SELECT id, started_at, summary FROM collectes
        WHERE type IN ('n8n_offers', 'ui_manual') AND status = 'success'
          AND started_at >= NOW() - INTERVAL '30 days'
        ORDER BY started_at DESC
        """
    )
    runs = cur.fetchall()
    cur.execute(
        """
        SELECT source,
               COUNT(*) FILTER (WHERE created_at >= NOW() - INTERVAL '7 days')::int AS offres_7j,
               COUNT(*) FILTER (WHERE created_at >= NOW() - INTERVAL '30 days')::int AS offres_30j,
               COUNT(*)::int AS offres_total,
               MAX(created_at) AS derniere_offre
        FROM offres GROUP BY source
        """
    )
    by_source = {r["source"]: dict(r) for r in cur.fetchall()}
    out = []
    for sid, label in SOURCE_LABELS.items():
        last_ok = None
        last_err = None
        last_err_at = None
        streak = 0
        streak_open = True
        fetched_7j = 0
        fetched_30j = 0
        for run in runs:
            info = ((run["summary"] or {}).get("sources") or {}).get(sid)
            if info is None:
                continue
            if "error" in info:
                if last_err is None:
                    last_err, last_err_at = info["error"], run["started_at"]
                if streak_open:
                    streak += 1
            else:
                streak_open = False
                if last_ok is None:
                    last_ok = run["started_at"]
                n = int(info.get("fetched") or 0)
                fetched_30j += n
                if run["started_at"] >= datetime.now(PARIS) - timedelta(days=7):
                    fetched_7j += n
        stats = by_source.get(sid) or {}
        if sid == "lba":  # les offres LBA sont enregistrées sous lba:<partenaire>
            stats = {
                "offres_7j": sum(v["offres_7j"] for k, v in by_source.items() if k.startswith("lba:")),
                "offres_30j": sum(v["offres_30j"] for k, v in by_source.items() if k.startswith("lba:")),
                "offres_total": sum(v["offres_total"] for k, v in by_source.items() if k.startswith("lba:")),
            }
        if streak >= seuil:
            etat = "panne"
        elif streak > 0:
            etat = "instable"
        elif last_ok and fetched_30j == 0:
            etat = "muette"
        elif last_ok:
            etat = "ok"
        else:
            etat = "inconnue"
        note = ""
        if sid == "france_travail" and not os.environ.get("FRANCE_TRAVAIL_CLIENT_ID"):
            etat, note = "non_configuree", "Identifiants France Travail absents du .env"
        out.append({
            "id": sid,
            "label": label,
            "etat": etat,
            "note": note,
            "echecs_consecutifs": streak,
            "derniere_reussite": last_ok.isoformat() if last_ok else None,
            "derniere_erreur": last_err,
            "derniere_erreur_le": last_err_at.isoformat() if last_err_at else None,
            "recuperees_7j": fetched_7j,
            "recuperees_30j": fetched_30j,
            "offres_7j": stats.get("offres_7j", 0),
            "offres_30j": stats.get("offres_30j", 0),
            "offres_total": stats.get("offres_total", 0),
        })
    mail_sources = [
        {"id": k, "offres_7j": v["offres_7j"], "offres_30j": v["offres_30j"], "offres_total": v["offres_total"]}
        for k, v in sorted(by_source.items()) if k.startswith("mail:") or k == "manuel"
    ]
    return out + [{"id": "_autres", "label": "Mails & saisies manuelles", "etat": "info", "details": mail_sources}]


@router.get("/api/sources")
def get_sources():
    with db_cursor(commit=False) as cur:
        return sources_status(cur)


@router.post("/api/sources/check")
def check_sources_now():
    with db_cursor(commit=False) as cur:
        return run_api_health_checks(cur)


# --------------------------------------------------------------------------------------
# Statistiques de candidature
# --------------------------------------------------------------------------------------


@router.get("/api/statistiques")
def get_statistiques():
    with db_cursor(commit=False) as cur:
        cur.execute(
            """
            SELECT
              COUNT(*) FILTER (WHERE date_candidature IS NOT NULL)::int AS candidatures,
              COUNT(*) FILTER (WHERE statut IN ('Entretien', 'Accepté') OR date_entretien IS NOT NULL)::int AS entretiens,
              COUNT(*) FILTER (WHERE statut = 'Accepté')::int AS acceptees,
              COUNT(*) FILTER (WHERE statut = 'Refusée')::int AS refusees,
              COUNT(*) FILTER (WHERE statut IN ('Postulée', 'Relancée', 'En attente'))::int AS sans_reponse
            FROM offres
            """
        )
        entonnoir = dict(cur.fetchone())
        cur.execute(
            """
            SELECT split_part(source, ':', 1) AS source,
                   COUNT(*)::int AS offres,
                   COUNT(*) FILTER (WHERE COALESCE(score_ia, 0) >= 70)::int AS pertinentes,
                   COUNT(*) FILTER (WHERE date_candidature IS NOT NULL)::int AS candidatures,
                   COUNT(*) FILTER (WHERE statut IN ('Entretien', 'Accepté', 'Refusée'))::int AS reponses,
                   ROUND(AVG(score_ia))::int AS score_moyen
            FROM offres GROUP BY 1 ORDER BY offres DESC
            """
        )
        par_source = [dict(r) for r in cur.fetchall()]
        cur.execute(
            """
            SELECT COALESCE(e.taille_categorie, 'Inconnue') AS taille,
                   COUNT(*) FILTER (WHERE o.date_candidature IS NOT NULL)::int AS candidatures,
                   COUNT(*) FILTER (WHERE o.statut IN ('Entretien', 'Accepté', 'Refusée'))::int AS reponses
            FROM offres o LEFT JOIN entreprises e ON e.id = o.entreprise_id
            GROUP BY 1 HAVING COUNT(*) FILTER (WHERE o.date_candidature IS NOT NULL) > 0
            ORDER BY candidatures DESC
            """
        )
        par_taille = [dict(r) for r in cur.fetchall()]
        cur.execute(
            """
            SELECT ROUND(AVG(EXTRACT(EPOCH FROM (statut_change_at - date_candidature::timestamptz)) / 86400))::int AS jours
            FROM offres
            WHERE statut IN ('Entretien', 'Accepté', 'Refusée') AND date_candidature IS NOT NULL AND statut_change_at IS NOT NULL
            """
        )
        delai = cur.fetchone()["jours"]
        cur.execute(
            """
            SELECT to_char(date_trunc('week', date_candidature), 'YYYY-MM-DD') AS semaine, COUNT(*)::int AS n
            FROM offres WHERE date_candidature IS NOT NULL
            GROUP BY 1 ORDER BY 1 DESC LIMIT 12
            """
        )
        par_semaine = [dict(r) for r in cur.fetchall()][::-1]
        cur.execute(
            """
            SELECT
              COUNT(*) FILTER (WHERE statut NOT IN ('Non contactée', 'Écartée', 'À contacter'))::int AS contactees,
              COUNT(*) FILTER (WHERE statut IN ('Entretien'))::int AS entretiens,
              COUNT(*) FILTER (WHERE statut = 'Refus')::int AS refus
            FROM entreprises
            """
        )
        spontanees = dict(cur.fetchone())
    cand = entonnoir["candidatures"] or 0
    taux = round(100 * (entonnoir["entretiens"] + entonnoir["refusees"]) / cand) if cand else None
    return {
        "entonnoir": entonnoir,
        "taux_reponse_pct": taux,
        "delai_reponse_moyen_jours": delai,
        "par_source": par_source,
        "par_taille": par_taille,
        "par_semaine": par_semaine,
        "spontanees": spontanees,
    }


# --------------------------------------------------------------------------------------
# Fiche entreprise & carte
# --------------------------------------------------------------------------------------


@router.get("/api/entreprises/{company_id}/fiche")
def company_fiche(company_id: int):
    with db_cursor(commit=False) as cur:
        cur.execute("SELECT * FROM entreprises WHERE id = %s", (company_id,))
        ent = cur.fetchone()
        if not ent:
            raise HTTPException(status_code=404, detail="Entreprise introuvable")
        ent = _serialize_dates([dict(ent)])[0]
        cur.execute(
            """
            SELECT id, titre, type_contrat, statut, score_ia, url_directe, date_publication, date_candidature,
                   created_at, is_starred
            FROM offres
            WHERE entreprise_id = %s OR (entreprise_id IS NULL AND f_unaccent(lower(entreprise_nom)) = f_unaccent(lower(%s)))
            ORDER BY created_at DESC LIMIT 100
            """,
            (company_id, ent["nom"]),
        )
        offres = _serialize_dates([dict(r) for r in cur.fetchall()])
        cur.execute(
            "SELECT id, offre_id, entreprise_id, LEFT(contenu, 160) AS extrait, created_at, updated_at FROM lettres "
            "WHERE entreprise_id = %s OR offre_id = ANY(%s) ORDER BY updated_at DESC",
            (company_id, [o["id"] for o in offres] or [0]),
        )
        lettres = _serialize_dates([dict(r) for r in cur.fetchall()])
    q = re.sub(r"\s+", "+", ent["nom"].strip())
    liens = {
        "linkedin": f"https://www.linkedin.com/search/results/companies/?keywords={q}",
        "linkedin_personnes": f"https://www.linkedin.com/search/results/people/?keywords={q}+recrutement",
        "glassdoor": f"https://www.glassdoor.fr/Search/results.htm?keyword={q}",
        "societe": f"https://www.societe.com/cgi-bin/search?champs={q}",
        "google_actus": f"https://www.google.com/search?q={q}&tbm=nws",
    }
    return {"entreprise": ent, "offres": offres, "lettres": lettres, "liens": liens}


@router.get("/api/carte")
def carte(zone: str | None = Query(default=None), spontanees: bool = Query(default=False)):
    with db_cursor(commit=False) as cur:
        cur.execute("SELECT code, label, lat, lon, iso20_geojson, iso30_geojson FROM zones ORDER BY code")
        zones = [dict(r) for r in cur.fetchall()]
        where = ["lat IS NOT NULL", "lon IS NOT NULL", "statut != 'Écartée'"]
        params: list[Any] = []
        if zone:
            where.append("zone = %s")
            params.append(zone)
        if spontanees:
            where.append("spontanee_recommandee = TRUE")
        cur.execute(
            f"""
            SELECT id, nom, zone, ville, lat, lon, taille_categorie, priorite, statut, spontanee_recommandee,
                   spontanee_score, trajet_tranche,
                   (SELECT COUNT(*) FROM offres o WHERE o.entreprise_id = e.id AND o.statut NOT IN {INACTIVE_SQL})::int AS offres_actives
            FROM entreprises e WHERE {' AND '.join(where)}
            """,
            params,
        )
        ents = [dict(r) for r in cur.fetchall()]
    return {"zones": zones, "entreprises": ents}


# --------------------------------------------------------------------------------------
# Lettres de motivation (Gemini via n8n, modèle 3 paragraphes)
# --------------------------------------------------------------------------------------

LETTRE_SCHEMA = {
    "type": "OBJECT",
    "required": ["objet", "paragraphe_motivation", "paragraphe_competences", "paragraphe_qualites", "conclusion"],
    "properties": {
        "objet": {"type": "STRING"},
        "paragraphe_motivation": {"type": "STRING"},
        "paragraphe_competences": {"type": "STRING"},
        "paragraphe_qualites": {"type": "STRING"},
        "conclusion": {"type": "STRING"},
    },
}


def build_lettre_prompt(profil: dict[str, Any], cible: dict[str, Any], consigne: str = "") -> str:
    return "\n".join([
        "Tu rédiges une lettre de motivation en français pour Ethan Ruders, à la première personne, "
        "en reprenant fidèlement son style, son ton et ses tournures (exemples de ses propres lettres ci-dessous).",
        "",
        "STRUCTURE OBLIGATOIRE — exactement 3 paragraphes de corps, dans cet ordre, puis une courte conclusion :",
        "1. paragraphe_motivation : qui il est (élève-ingénieur 1re année ENSSAT…), ce qu'il recherche (dates, stage et/ou "
        "alternance selon l'offre) et SA MOTIVATION pour CETTE entreprise et CE poste : un lien concret et sincère "
        "(activité de l'entreprise, site/région, mission de l'offre, parcours). Pas de flatterie générique.",
        "2. paragraphe_competences : SES COMPÉTENCES : formation (DUT R&T cyber, CUPGE), stage R&D EDF Lab, puis les "
        "compétences techniques les plus utiles POUR CETTE OFFRE (choisir et ordonner selon la description, ne rien inventer).",
        "3. paragraphe_qualites : SES QUALITÉS humaines, illustrées par ses engagements réels (Home Lab en autonomie, "
        "Brigadier-Chef réserviste Gendarmerie : rigueur, discrétion, sens des responsabilités ; aïkido ceinture noire ; "
        "force athlétique : persévérance), reliées aux besoins du poste.",
        "conclusion : 1 à 2 phrases (souhait d'entretien + formule de politesse « Dans cette attente, je vous prie "
        "d'agréer, Madame, Monsieur, l'expression de mes salutations distinguées. »).",
        "",
        "Règles : chaque paragraphe fait 4 à 7 phrases, vocabulaire précis, pas de listes à puces, pas de markdown, "
        "aucune compétence ou expérience absente du CV, pas de formule creuse (« dynamique », « passionné » répétés). "
        "objet : « Candidature à … » adapté à l'offre (intitulé, période).",
        f"Consigne supplémentaire d'Ethan : {consigne}" if consigne else "",
        "",
        "=== CV D'ETHAN ===",
        (profil.get("cv_texte") or "")[:6000],
        "",
        "=== PRÉFÉRENCES / PROJET ===",
        (profil.get("preferences") or "")[:2000],
        "",
        "=== EXEMPLES DE SES LETTRES (style à imiter, ne pas recopier mot pour mot) ===",
        (profil.get("exemples_lettres") or "")[:14000],
        "",
        "=== CIBLE ===",
        json.dumps(cible, ensure_ascii=False, default=str)[:6000],
    ])


def _call_gemini_via_n8n(prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
    key = os.environ.get("CARRIERE_INTERNAL_API_KEY", "").strip()
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": schema,
            "temperature": 0.6,
            "maxOutputTokens": 4096,
            "thinkingConfig": {"thinkingBudget": 512},
        },
    }
    last_exc: Exception | None = None
    for model in (GEMINI_MODEL, GEMINI_FALLBACK_MODEL):
        try:
            r = httpx.post(
                N8N_GEMINI_URL,
                headers={"X-API-Key": key},
                json={"model": model, "body": body},
                timeout=120.0,
            )
            r.raise_for_status()
            data = r.json()
            if isinstance(data, list):
                data = data[0] if data else {}
            parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
            text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
            text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
            return json.loads(text)
        except Exception as exc:  # essai du modèle de secours
            last_exc = exc
            logger.warning("Gemini (%s) via n8n a échoué : %s", model, str(exc)[:200])
    raise HTTPException(status_code=502, detail=f"Génération impossible : {str(last_exc)[:200]}")


def assemble_lettre(profil: dict[str, Any], cible: dict[str, Any], parts: dict[str, Any]) -> str:
    entete = (profil.get("entete") or "Ethan Ruders").strip()
    ville_lettre = "Lannion"
    lignes = [
        entete,
        "",
        f"{cible.get('entreprise') or ''} — Service Recrutement".strip(" —"),
        cible.get("lieu") or "",
        "",
        f"{ville_lettre}, le {_now_paris().strftime('%d/%m/%Y')}",
        "",
        f"Objet : {parts.get('objet', '').strip()}",
        "",
        "Madame, Monsieur,",
        "",
        parts.get("paragraphe_motivation", "").strip(),
        "",
        parts.get("paragraphe_competences", "").strip(),
        "",
        parts.get("paragraphe_qualites", "").strip(),
        "",
        parts.get("conclusion", "").strip(),
        "",
        "Ethan Ruders",
    ]
    text = "\n".join(lignes)
    return re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"


class LettrePayload(BaseModel):
    consigne: str | None = Field(default=None, max_length=1000)


@router.post("/api/offres/{offer_id}/lettre")
def generate_lettre_offre(offer_id: int, payload: LettrePayload | None = None):
    with db_cursor(commit=False) as cur:
        profil = _load_profil(cur)
        cur.execute(
            """
            SELECT o.id, o.titre, o.type_contrat, o.entreprise_nom, o.ville, o.zone, o.description,
                   o.date_debut_stage, o.date_fin_stage, o.duree_semaines_min, o.duree_semaines_max,
                   COALESCE(NULLIF(o.entreprise_resume, ''), e.description) AS activite, o.entreprise_id
            FROM offres o LEFT JOIN entreprises e ON e.id = o.entreprise_id WHERE o.id = %s
            """,
            (offer_id,),
        )
        o = cur.fetchone()
    if not o:
        raise HTTPException(status_code=404, detail="Offre introuvable")
    if not (profil.get("cv_texte") or "").strip():
        raise HTTPException(status_code=400, detail="Renseigne d'abord ton CV dans Réglages → Profil")
    cible = {
        "type": "offre",
        "entreprise": o["entreprise_nom"],
        "lieu": f"Site de {o['ville']}" if o["ville"] else ZONE_LABELS.get(o["zone"], ""),
        "intitule_offre": o["titre"],
        "contrat": o["type_contrat"],
        "activite_entreprise": o["activite"],
        "periode": {
            "debut": o["date_debut_stage"], "fin": o["date_fin_stage"],
            "duree_semaines": [o["duree_semaines_min"], o["duree_semaines_max"]],
        },
        "description_offre": (o["description"] or "")[:4000],
    }
    parts = _call_gemini_via_n8n(build_lettre_prompt(profil, cible, (payload.consigne if payload else "") or ""), LETTRE_SCHEMA)
    contenu = assemble_lettre(profil, cible, parts)
    with db_cursor() as cur:
        cur.execute(
            "INSERT INTO lettres (offre_id, entreprise_id, contenu, modele) VALUES (%s, %s, %s, %s) RETURNING *",
            (offer_id, o["entreprise_id"], contenu, GEMINI_MODEL),
        )
        return _serialize_dates([dict(cur.fetchone())])[0]


@router.post("/api/entreprises/{company_id}/lettre")
def generate_lettre_spontanee(company_id: int, payload: LettrePayload | None = None):
    with db_cursor(commit=False) as cur:
        profil = _load_profil(cur)
        cur.execute("SELECT * FROM entreprises WHERE id = %s", (company_id,))
        e = cur.fetchone()
    if not e:
        raise HTTPException(status_code=404, detail="Entreprise introuvable")
    if not (profil.get("cv_texte") or "").strip():
        raise HTTPException(status_code=400, detail="Renseigne d'abord ton CV dans Réglages → Profil")
    cible = {
        "type": "candidature spontanée (stage été 2027 puis alternance 2027-2029)",
        "entreprise": e["nom"],
        "lieu": f"Site de {e['ville']}" if e["ville"] else ZONE_LABELS.get(e["zone"], ""),
        "activite_entreprise": e["description"] or e["libelle_naf"],
        "angle_conseille": e["spontanee_raison"],
        "domaines": e["domaine_tags"],
        "taille": e["taille_categorie"],
    }
    parts = _call_gemini_via_n8n(build_lettre_prompt(profil, cible, (payload.consigne if payload else "") or ""), LETTRE_SCHEMA)
    contenu = assemble_lettre(profil, cible, parts)
    with db_cursor() as cur:
        cur.execute(
            "INSERT INTO lettres (offre_id, entreprise_id, contenu, modele) VALUES (NULL, %s, %s, %s) RETURNING *",
            (company_id, contenu, GEMINI_MODEL),
        )
        return _serialize_dates([dict(cur.fetchone())])[0]


@router.get("/api/lettres")
def list_lettres(offre_id: int | None = None, entreprise_id: int | None = None):
    where, params = ["1=1"], []
    if offre_id is not None:
        where.append("offre_id = %s")
        params.append(offre_id)
    if entreprise_id is not None:
        where.append("entreprise_id = %s")
        params.append(entreprise_id)
    with db_cursor(commit=False) as cur:
        cur.execute(f"SELECT * FROM lettres WHERE {' AND '.join(where)} ORDER BY updated_at DESC LIMIT 50", params)
        return _serialize_dates([dict(r) for r in cur.fetchall()])


class LettreUpdate(BaseModel):
    contenu: str = Field(..., min_length=10, max_length=20000)


@router.put("/api/lettres/{lettre_id}")
def update_lettre(lettre_id: int, payload: LettreUpdate):
    with db_cursor() as cur:
        cur.execute(
            "UPDATE lettres SET contenu = %s, updated_at = NOW() WHERE id = %s RETURNING *",
            (payload.contenu, lettre_id),
        )
        row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Lettre introuvable")
    return _serialize_dates([dict(row)])[0]


@router.delete("/api/lettres/{lettre_id}")
def delete_lettre(lettre_id: int):
    with db_cursor() as cur:
        cur.execute("DELETE FROM lettres WHERE id = %s", (lettre_id,))
        return {"supprimees": cur.rowcount}


@router.get("/lettres/{lettre_id}/imprimer", response_class=HTMLResponse)
def print_lettre(lettre_id: int):
    import html as _html

    with db_cursor(commit=False) as cur:
        cur.execute("SELECT contenu FROM lettres WHERE id = %s", (lettre_id,))
        row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Lettre introuvable")
    blocks = [b.strip() for b in row["contenu"].split("\n\n")]
    body = "".join(
        f"<p class=\"{'objet' if b.startswith('Objet') else ''}\">{_html.escape(b).replace(chr(10), '<br>')}</p>"
        for b in blocks if b
    )
    return f"""<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8"><title>Lettre de motivation</title>
<style>@page {{ size: A4; margin: 2cm 2.2cm; }}
body {{ font-family: Georgia, 'Times New Roman', serif; font-size: 11pt; line-height: 1.45; color: #111; max-width: 17cm; margin: 1.5cm auto; }}
p {{ margin: 0 0 0.75em; text-align: justify; }} p.objet {{ font-weight: bold; }}
@media print {{ .noprint {{ display: none; }} body {{ margin: 0; }} }}</style></head>
<body><div class="noprint" style="font-family:sans-serif;margin-bottom:1em"><button onclick="print()">Imprimer / Enregistrer en PDF</button></div>
{body}</body></html>"""


# --------------------------------------------------------------------------------------
# Agenda iCal (relances + entretiens) — abonnement Nextcloud via jeton
# --------------------------------------------------------------------------------------


def _ical_token(cur) -> str:
    cur.execute("SELECT data FROM notif_state WHERE cle = 'ical_token'")
    row = cur.fetchone()
    if row and (row["data"] or {}).get("token"):
        return row["data"]["token"]
    tok = secrets.token_urlsafe(24)
    cur.execute(
        "INSERT INTO notif_state (cle, last_sent, data) VALUES ('ical_token', NOW(), %s::jsonb) "
        "ON CONFLICT (cle) DO UPDATE SET data = EXCLUDED.data",
        (json.dumps({"token": tok}),),
    )
    return tok


def _ics_escape(s: str) -> str:
    return str(s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def build_ics(cur) -> str:
    cfg = reglages.load(cur)
    events = []
    for r in relances_dues(cur, cfg, horizon_jours=60):
        d = date.fromisoformat(r["relance_le"][:10])
        events.append((
            f"relance-{r['entite_type']}-{r['id']}@carriere.homelab.lan",
            f"DTSTART;VALUE=DATE:{d:%Y%m%d}", f"DTEND;VALUE=DATE:{d + timedelta(days=1):%Y%m%d}",
            f"Relancer {r['nom']}", f"{r['detail']}\n{r['url'] or ''}",
        ))
    cur.execute(
        "SELECT id, titre, entreprise_nom, date_entretien, url_directe FROM offres WHERE date_entretien IS NOT NULL "
        "UNION ALL SELECT id, 'Candidature spontanée', nom, date_entretien, COALESCE(url_carrieres, site_web, '') "
        "FROM entreprises WHERE date_entretien IS NOT NULL"
    )
    for r in cur.fetchall():
        start = r["date_entretien"].astimezone(ZoneInfo("UTC"))
        events.append((
            f"entretien-{r['id']}-{start:%Y%m%d%H%M}@carriere.homelab.lan",
            f"DTSTART:{start:%Y%m%dT%H%M%SZ}", f"DTEND:{start + timedelta(hours=1):%Y%m%dT%H%M%SZ}",
            f"Entretien {r['entreprise_nom']}", f"{r['titre']}\n{r['url_directe'] or ''}",
        ))
    stamp = datetime.now(ZoneInfo("UTC")).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Homelab//Career Radar//FR",
             "X-WR-CALNAME:Career Radar", "CALSCALE:GREGORIAN"]
    for uid, dtstart, dtend, summary, desc in events:
        lines += ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{stamp}", dtstart, dtend,
                  f"SUMMARY:{_ics_escape(summary)}", f"DESCRIPTION:{_ics_escape(desc)}", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


@router.get("/api/agenda.ics")
def agenda_ics():
    with db_cursor(commit=False) as cur:
        ics = build_ics(cur)
    return Response(ics, media_type="text/calendar; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="career-radar.ics"'})


@router.get("/api/agenda/abonnement")
def agenda_abonnement():
    with db_cursor() as cur:
        tok = _ical_token(cur)
    return {"url_interne": f"http://homelab-carriere:8000/ical/{tok}.ics",
            "url": f"https://carriere.homelab.lan/ical/{tok}.ics"}


@router.get("/ical/{token}.ics")
def agenda_public(token: str):
    with db_cursor() as cur:
        if not secrets.compare_digest(token, _ical_token(cur)):
            raise HTTPException(status_code=404, detail="Not Found")
        ics = build_ics(cur)
    return Response(ics, media_type="text/calendar; charset=utf-8")


# --------------------------------------------------------------------------------------
# Notifications Discord (file d'attente lue par n8n toutes les 30 min)
# --------------------------------------------------------------------------------------

COLORS = {"rouge": 0xEF4444, "vert": 0x22C55E, "orange": 0xF59E0B, "bleu": 0x38BDF8, "violet": 0x6366F1}


def _state(cur, cle: str) -> dict[str, Any] | None:
    cur.execute("SELECT last_sent, data FROM notif_state WHERE cle = %s", (cle,))
    row = cur.fetchone()
    return dict(row) if row else None


def _set_state(cur, cle: str, data: dict[str, Any] | None = None) -> None:
    cur.execute(
        "INSERT INTO notif_state (cle, last_sent, data) VALUES (%s, NOW(), %s::jsonb) "
        "ON CONFLICT (cle) DO UPDATE SET last_sent = NOW(), data = EXCLUDED.data",
        (cle, json.dumps(data or {})),
    )


def _enqueue(cur, cle: str, canal: str, title: str, description: str, color: str = "bleu",
             fields: list[dict[str, Any]] | None = None, content: str | None = None) -> None:
    embed = {"title": title[:256], "description": description[:4000], "color": COLORS.get(color, COLORS["bleu"]),
             "footer": {"text": "Career Radar · carriere.homelab.lan"}}
    if fields:
        embed["fields"] = [{"name": f["name"][:256], "value": str(f["value"])[:1024] or "—",
                            "inline": f.get("inline", False)} for f in fields[:20]]
    payload: dict[str, Any] = {"embeds": [embed]}
    if content:
        payload["content"] = content[:1900]
    cur.execute("INSERT INTO notif_queue (cle, canal, payload) VALUES (%s, %s, %s::jsonb)", (cle, canal, json.dumps(payload)))


def _offer_line(o: dict[str, Any]) -> str:
    return f"**{o['score_ia']}** · [{o['titre'][:90]}]({o['url_directe']}) — {o['entreprise_nom']} ({ZONE_LABELS.get(o['zone'], o['zone'])})"


def generate_notifications(cur, now: datetime | None = None) -> dict[str, int]:
    """Compute due notifications and push them in `notif_queue`. Idempotent (notif_state)."""
    now = now or _now_paris()
    cfg = load_settings(cur)
    today = now.date().isoformat()
    made: dict[str, int] = {}

    def bump(k: str) -> None:
        made[k] = made.get(k, 0) + 1

    # 1. Sources en panne / rétablies
    for src in sources_status(cur, cfg):
        if src["id"] == "_autres" or src["etat"] == "non_configuree":
            continue
        key = f"source:{src['id']}"
        st = _state(cur, key)
        alerted = bool(st and (st["data"] or {}).get("en_panne"))
        if src["etat"] == "panne" and not alerted:
            _enqueue(cur, key, "infra", f"🔴 Career Radar : source « {src['label']} » en panne",
                     f"{src['echecs_consecutifs']} collectes consécutives en échec.\n"
                     f"Dernière erreur : `{(src['derniere_erreur'] or '')[:300]}`\n"
                     f"Dernière réussite : {src['derniere_reussite'] or 'jamais (30 j)'}\n"
                     "→ Onglet **Sources** de https://carriere.homelab.lan/sources", "rouge")
            _set_state(cur, key, {"en_panne": True})
            bump("sources")
        elif alerted and src["etat"] == "ok":
            _enqueue(cur, key, "infra", f"🟢 Career Radar : source « {src['label']} » rétablie",
                     "La dernière collecte a réussi.", "vert")
            _set_state(cur, key, {"en_panne": False})
            bump("sources")

    # 2. Contrôle quotidien des API (et IMAP), alerte seulement si échec
    st = _state(cur, "check_apis")
    if now.hour >= int(cfg["notif_check_apis_heure"]) and (not st or (st["data"] or {}).get("jour") != today):
        try:
            res = run_api_health_checks(cur)
            ko = [c for c in res["checks"] if not c["ok"]]
            if ko:
                _enqueue(cur, "check_apis", "infra", f"⚠️ Career Radar : {len(ko)}/{res['total']} contrôles en échec",
                         "\n".join(f"• **{c['label']}** — {c['detail']}" for c in ko), "orange")
                bump("check_apis")
            _set_state(cur, "check_apis", {"jour": today, "ko": [c["id"] for c in ko]})
        except Exception as exc:
            logger.warning("check-apis quotidien : %s", exc)

    # 3. Relances et entretiens du jour (matin)
    st = _state(cur, "relances")
    if now.hour >= int(cfg["notif_relances_heure"]) and (not st or (st["data"] or {}).get("jour") != today):
        dues = relances_dues(cur, cfg)
        cur.execute(
            "SELECT titre, entreprise_nom, date_entretien FROM offres "
            "WHERE date_entretien::date BETWEEN %s AND %s ORDER BY date_entretien",
            (now.date(), now.date() + timedelta(days=1)),
        )
        entretiens = cur.fetchall()
        if dues or entretiens:
            lines = [f"• **{r['nom']}** — {r['detail'][:80]} (candidature du {_fr_date(r['date_action'])})" for r in dues[:15]]
            fields = [{"name": "🗓️ Entretiens aujourd'hui / demain",
                       "value": "\n".join(f"• {e['date_entretien'].astimezone(PARIS):%d/%m %H:%M} — {e['entreprise_nom']} ({e['titre'][:60]})" for e in entretiens)}] if entretiens else None
            _enqueue(cur, "relances", "career", f"📬 {len(dues)} relance(s) à faire aujourd'hui",
                     ("\n".join(lines) or "Aucune relance due.") + "\n\nModèle de relance dans la fiche de chaque offre → https://carriere.homelab.lan/pipeline",
                     "orange", fields)
            bump("relances")
        _set_state(cur, "relances", {"jour": today})

    # 4. Offres prioritaires (score ≥ seuil) : message mis en avant à la place de l'embed groupé
    seuil_p = int(cfg["score_seuil_prioritaire"])
    cur.execute(
        f"""
        SELECT id, titre, entreprise_nom, zone, score_ia, url_directe, resume_ia, raison_score, type_contrat
        FROM offres
        WHERE alerte_prioritaire_at IS NULL AND notified_at IS NULL AND score_ia >= %s
          AND statut NOT IN {INACTIVE_SQL}
        ORDER BY score_ia DESC LIMIT 10
        """,
        (seuil_p,),
    )
    for o in cur.fetchall():
        _enqueue(cur, f"prioritaire:{o['id']}", "career", f"🔥 Offre prioritaire ({o['score_ia']}/100) : {o['titre'][:200]}",
                 f"**{o['entreprise_nom']}** · {ZONE_LABELS.get(o['zone'], o['zone'])} · {o['type_contrat']}\n\n"
                 f"{(o['resume_ia'] or '')[:600]}\n\n[Voir l'annonce]({o['url_directe']}) · "
                 f"[Fiche](https://carriere.homelab.lan/offres?offre={o['id']})", "violet")
        cur.execute("UPDATE offres SET alerte_prioritaire_at = NOW(), notified_at = NOW() WHERE id = %s", (o["id"],))
        bump("prioritaires")

    # 5. Résumé hebdomadaire
    iso_week = f"{now.isocalendar().year}-W{now.isocalendar().week}"
    st = _state(cur, "hebdo")
    if (now.weekday() == int(cfg["notif_resume_hebdo_jour"]) and now.hour >= int(cfg["notif_resume_hebdo_heure"])
            and (not st or (st["data"] or {}).get("semaine") != iso_week)):
        cur.execute(
            f"""
            SELECT
              COUNT(*) FILTER (WHERE created_at >= NOW() - INTERVAL '7 days')::int AS nouvelles,
              COUNT(*) FILTER (WHERE created_at >= NOW() - INTERVAL '7 days' AND score_ia >= 70)::int AS pertinentes,
              COUNT(*) FILTER (WHERE date_candidature >= CURRENT_DATE - 7)::int AS envoyees,
              COUNT(*) FILTER (WHERE statut_change_at >= NOW() - INTERVAL '7 days' AND statut IN ('Entretien', 'Accepté', 'Refusée'))::int AS reponses,
              COUNT(*) FILTER (WHERE statut IN ('À voir', 'À postuler'))::int AS a_traiter
            FROM offres
            """
        )
        w = dict(cur.fetchone())
        cur.execute(
            f"SELECT id, titre, entreprise_nom, zone, score_ia, url_directe FROM offres WHERE statut IN ('À voir', 'À postuler') "
            f"AND created_at >= NOW() - INTERVAL '7 days' AND score_ia IS NOT NULL ORDER BY score_ia DESC LIMIT 5"
        )
        top = cur.fetchall()
        dues = relances_dues(cur, cfg)
        pannes = [s["label"] for s in sources_status(cur, cfg) if s.get("etat") == "panne"]
        fields = [
            {"name": "Offres", "value": f"{w['nouvelles']} nouvelles · {w['pertinentes']} pertinentes (≥ 70)", "inline": True},
            {"name": "Candidatures", "value": f"{w['envoyees']} envoyées · {w['reponses']} réponses", "inline": True},
            {"name": "À traiter", "value": f"{w['a_traiter']} offres · {len(dues)} relances", "inline": True},
        ]
        if top:
            fields.append({"name": "Top de la semaine", "value": "\n".join(_offer_line(o) for o in top)})
        if pannes:
            fields.append({"name": "Sources en panne", "value": ", ".join(pannes)})
        _enqueue(cur, "hebdo", "career", f"🗞️ Bilan de la semaine {now.isocalendar().week}",
                 "Ton point hebdo stages & alternance.", "bleu", fields)
        _set_state(cur, "hebdo", {"semaine": iso_week})
        bump("hebdo")

    # 6. Secrets à faire tourner (14 jours avant expiration, rappel hebdomadaire)
    for sec in cfg.get("secrets_suivi") or []:
        try:
            exp = date.fromisoformat(str(sec.get("expire_le"))[:10])
        except ValueError:
            continue
        days = (exp - now.date()).days
        key = f"secret:{sec.get('nom')}"
        st = _state(cur, key)
        if days <= 14 and (not st or (st["last_sent"] and st["last_sent"] < datetime.now(PARIS) - timedelta(days=7))):
            _enqueue(cur, key, "infra", f"🔑 Secret à renouveler : {sec.get('nom')}",
                     f"Expire le {_fr_date(exp)} ({'dépassé' if days < 0 else f'dans {days} j'}). {sec.get('note') or ''}", "orange")
            _set_state(cur, key, {"expire_le": exp.isoformat()})
            bump("secrets")

    # 7. Purge (une fois par jour)
    st = _state(cur, "purge")
    if not st or (st["data"] or {}).get("jour") != today:
        mois = int(cfg["purge_offres_mois"])
        cur.execute(
            "DELETE FROM offres WHERE statut IN ('Ignorée', 'Expirée') AND is_starred = FALSE "
            "AND updated_at < NOW() - make_interval(months => %s) AND NOT EXISTS (SELECT 1 FROM lettres l WHERE l.offre_id = offres.id)",
            (mois,),
        )
        po = cur.rowcount
        cur.execute("DELETE FROM collectes WHERE started_at < NOW() - make_interval(days => %s)", (int(cfg["purge_collectes_jours"]),))
        pc = cur.rowcount
        cur.execute("DELETE FROM notif_queue WHERE created_at < NOW() - INTERVAL '30 days'")
        _set_state(cur, "purge", {"jour": today, "offres": po, "collectes": pc})

    # Les messages jamais envoyés depuis 24 h sont abandonnés (Discord indisponible).
    cur.execute("UPDATE notif_queue SET sent_at = NOW() WHERE sent_at IS NULL AND created_at < NOW() - INTERVAL '24 hours'")
    return made


@router.get("/api/internal/notifications", dependencies=[Depends(require_internal_key)])
def internal_notifications():
    with db_cursor() as cur:
        made = generate_notifications(cur)
        cur.execute("SELECT id, canal, payload FROM notif_queue WHERE sent_at IS NULL ORDER BY id LIMIT 20")
        items = [dict(r) for r in cur.fetchall()]
    return {"generees": made, "messages": items}


class AckPayload(BaseModel):
    ids: list[int] = Field(default_factory=list)


@router.post("/api/internal/notifications/ack", dependencies=[Depends(require_internal_key)])
def internal_notifications_ack(payload: AckPayload):
    with db_cursor() as cur:
        cur.execute("UPDATE notif_queue SET sent_at = NOW() WHERE id = ANY(%s) AND sent_at IS NULL", (payload.ids,))
        return {"acquittes": cur.rowcount}


# --------------------------------------------------------------------------------------
# Icônes / PWA
# --------------------------------------------------------------------------------------


@router.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse(STATIC_DIR / "icon-192.png", media_type="image/png")


@router.get("/apple-touch-icon.png", include_in_schema=False)
@router.get("/apple-touch-icon-precomposed.png", include_in_schema=False)
def apple_icon():
    return FileResponse(STATIC_DIR / "icon-180.png", media_type="image/png")


@router.get("/manifest.webmanifest", include_in_schema=False)
def manifest():
    return FileResponse(STATIC_DIR / "manifest.webmanifest", media_type="application/manifest+json")

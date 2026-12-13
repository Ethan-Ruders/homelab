"""FastAPI backend for Homelab Career Radar (web CRM, Excel export, internal n8n hooks)."""
from __future__ import annotations

from datetime import date, timedelta
import hmac
import json
import os
from pathlib import Path
import threading
import time
import uuid
from typing import Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, field_validator
from starlette.requests import Request


def _validate_http_url(v: str | None) -> str | None:
    if v is None:
        return None
    s = v.strip()
    if not s:
        return ""
    if not s.lower().startswith(("http://", "https://")):
        raise ValueError("URL must use http:// or https://")
    return s

from . import mail_ingest as _mail_ingest
from . import offers_collect as _offers_collect
from . import settings as reglages
from .companies_sync import sync_all_companies
from .db import db_cursor
from .excel_export import build_workbook_bytes
from .healthcheck import run_api_health_checks
from .mail_ingest import fetch_unseen_alert_emails, ingest_email_offers, mark_emails_seen
from .offers_collect import collect_all_offers, extract_stage_timing

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

DEFAULT_STAGE_MIN_WEEKS = 10
DEFAULT_STAGE_MAX_WEEKS = 12
DEFAULT_STAGE_START_MIN = date(2027, 5, 27)
DEFAULT_STAGE_END_MAX = date(2027, 8, 20)
STAGE_EXPIRE_DAYS = 40
ALTERNANCE_EXPIRE_DAYS = 60

OFFER_STATUTS = (
    "À voir", "À postuler", "Postulée", "Relancée", "Entretien", "En attente",
    "Accepté", "Refusée", "Ignorée", "Expirée",
)
COMPANY_STATUTS = (
    "Non contactée", "À contacter", "Contactée", "Relancée", "Entretien",
    "En attente", "Refus", "Écartée",
)
OfferStatut = Literal[
    "À voir", "À postuler", "Postulée", "Relancée", "Entretien", "En attente",
    "Accepté", "Refusée", "Ignorée", "Expirée",
]
CompanyStatut = Literal[
    "Non contactée", "À contacter", "Contactée", "Relancée", "Entretien",
    "En attente", "Refus", "Écartée",
]
INACTIVE_SQL = "('Ignorée', 'Expirée')"

app = FastAPI(title="Homelab Career Radar", version="2.0.0")
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


def load_settings(cur) -> dict[str, Any]:
    """Load UI settings and push them into module-level knobs used by collectors."""
    global DEFAULT_STAGE_MIN_WEEKS, DEFAULT_STAGE_MAX_WEEKS, DEFAULT_STAGE_START_MIN, DEFAULT_STAGE_END_MAX
    global STAGE_EXPIRE_DAYS, ALTERNANCE_EXPIRE_DAYS
    cfg = reglages.load(cur)
    (DEFAULT_STAGE_MIN_WEEKS, DEFAULT_STAGE_MAX_WEEKS,
     DEFAULT_STAGE_START_MIN, DEFAULT_STAGE_END_MAX) = reglages.stage_window(cfg)
    STAGE_EXPIRE_DAYS = int(cfg["expiration_stage_jours"])
    ALTERNANCE_EXPIRE_DAYS = int(cfg["expiration_alternance_jours"])
    _offers_collect.apply_runtime_settings(cfg)
    _mail_ingest.SCORE_SEUIL_IGNORE = int(cfg["score_seuil_ignore"])
    return cfg


_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


@app.middleware("http")
async def guard_requests(request, call_next):
    """Keep /api/internal/* off the reverse proxy and reject cross-site writes (CSRF)."""
    path = request.url.path
    host = (request.headers.get("host") or "").split(":")[0].lower()
    proxied = bool(request.headers.get("x-forwarded-for") or request.headers.get("x-real-ip")) or host.endswith(".lan")
    if path.startswith("/api/internal/") and proxied:
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    if request.method in _UNSAFE_METHODS and not path.startswith("/api/internal/"):
        site = request.headers.get("sec-fetch-site")
        origin = request.headers.get("origin")
        fwd_host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").lower()
        if site and site not in ("same-origin", "none"):
            return JSONResponse({"detail": "Requête inter-sites refusée"}, status_code=403)
        if origin and origin != "null":
            from urllib.parse import urlparse
            if urlparse(origin).netloc.lower() != fwd_host:
                return JSONResponse({"detail": "Origine refusée"}, status_code=403)
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    return response


def require_internal_key(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> None:
    expected = os.environ.get("CARRIERE_INTERNAL_API_KEY", "").strip()
    if not expected or not x_api_key or not hmac.compare_digest(x_api_key, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")


class OfferCreate(BaseModel):
    entreprise_nom: str = Field(..., min_length=1, max_length=200)
    titre: str = Field(..., min_length=1, max_length=300)
    type_contrat: str = Field(default="alternance")
    duree_semaines_min: int | None = Field(default=None, ge=1, le=60)
    duree_semaines_max: int | None = Field(default=None, ge=1, le=60)
    date_debut_stage: date | None = None
    date_fin_stage: date | None = None
    zone: str = Field(default="loperhet")
    ville: str | None = None
    url_directe: str = Field(..., min_length=4, max_length=1000)
    entreprise_resume: str | None = None
    description: str | None = None
    statut: OfferStatut = "À postuler"
    date_candidature: date | None = None
    date_relance: date | None = None
    contact_info: str | None = None
    notes: str | None = None
    is_starred: bool = False

    _check_url = field_validator("url_directe")(_validate_http_url)


class OfferPatch(BaseModel):
    statut: OfferStatut | None = None
    date_entretien: str | None = None
    date_candidature: date | None = None
    date_relance: date | None = None
    contact_info: str | None = None
    notes: str | None = None
    resume_ia: str | None = None
    entreprise_resume: str | None = None
    is_starred: bool | None = None
    duree_semaines_min: int | None = Field(default=None, ge=1, le=60)
    duree_semaines_max: int | None = Field(default=None, ge=1, le=60)
    date_debut_stage: date | None = None
    date_fin_stage: date | None = None


class CompanyCreate(BaseModel):
    nom: str = Field(..., min_length=1, max_length=250)
    zone: str = Field(default="loperhet")
    ville: str | None = None
    trajet_tranche: str | None = "<=20min"
    taille_categorie: str | None = "PME"
    description: str | None = None
    site_web: str | None = None
    url_carrieres: str | None = None
    statut: CompanyStatut = "Non contactée"
    priorite: int = Field(default=2, ge=1, le=3)
    spontanee_recommandee: bool = False
    spontanee_score: int | None = Field(default=None, ge=0, le=100)
    spontanee_raison: str | None = None
    contact_nom: str | None = None
    contact_email: str | None = None
    date_contact: date | None = None
    date_relance: date | None = None
    notes: str | None = None

    _check_urls = field_validator("site_web", "url_carrieres")(_validate_http_url)


class CompanyPatch(BaseModel):
    statut: CompanyStatut | None = None
    date_entretien: str | None = None
    contact_nom: str | None = None
    contact_email: str | None = None
    date_contact: date | None = None
    date_relance: date | None = None
    notes: str | None = None
    site_web: str | None = None
    url_carrieres: str | None = None
    description: str | None = None
    priorite: int | None = Field(default=None, ge=1, le=3)
    spontanee_recommandee: bool | None = None
    spontanee_score: int | None = Field(default=None, ge=0, le=100)
    spontanee_raison: str | None = None

    _check_urls = field_validator("site_web", "url_carrieres")(_validate_http_url)


class ScoreItem(BaseModel):
    id: int
    score_ia: int = Field(..., ge=0, le=100)
    domaine_ia: str | None = None
    resume_ia: str | None = None
    entreprise_resume: str | None = None
    raison_score: str | None = None
    duree_semaines_min: int | None = Field(default=None, ge=1, le=60)
    duree_semaines_max: int | None = Field(default=None, ge=1, le=60)
    date_debut_stage: date | None = None
    date_fin_stage: date | None = None


class ApplyScoresPayload(BaseModel):
    scores: list[ScoreItem] = Field(default_factory=list)


class MarkNotifiedPayload(BaseModel):
    ids: list[int] = Field(default_factory=list)


class EmailOfferItem(BaseModel):
    source: str = Field(default="mail:alerte", max_length=40)
    entreprise_nom: str = Field(..., min_length=1, max_length=200)
    titre: str = Field(..., min_length=1, max_length=300)
    type_contrat: str = Field(..., min_length=4, max_length=20)
    zone: str | None = Field(default=None, max_length=20)
    ville: str | None = Field(default=None, max_length=200)
    url_directe: str = Field(..., min_length=8, max_length=1000)
    description: str | None = None
    score_ia: int | None = Field(default=None, ge=0, le=100)
    domaine_ia: str | None = Field(default=None, max_length=60)
    resume_ia: str | None = None
    entreprise_resume: str | None = None
    duree_semaines_min: int | None = Field(default=None, ge=1, le=60)
    duree_semaines_max: int | None = Field(default=None, ge=1, le=60)
    date_debut_stage: date | None = None
    date_fin_stage: date | None = None

    _check_url = field_validator("url_directe")(_validate_http_url)


class IngestEmailOffersPayload(BaseModel):
    offers: list[EmailOfferItem] = Field(default_factory=list)
    mark_seen_uids: list[str] = Field(default_factory=list)


def _expire_stale_offers(cur) -> int:
    """Mark stale unstarred offers as Expirée (délais réglables, 40 j / 60 j par défaut)."""
    load_settings(cur)
    cur.execute(
        """
        UPDATE offres
        SET statut = 'Expirée', updated_at = NOW()
        WHERE statut IN ('À voir', 'À postuler')
          AND is_starred = FALSE
          AND (
              (type_contrat = 'stage' AND (CURRENT_DATE - COALESCE(date_publication, created_at::date)) >= %s)
              OR (type_contrat != 'stage' AND (CURRENT_DATE - COALESCE(date_publication, created_at::date)) >= %s)
          )
        """,
        (STAGE_EXPIRE_DAYS, ALTERNANCE_EXPIRE_DAYS),
    )
    return cur.rowcount


def _fetch_pending_notifications(cur) -> list[dict[str, Any]]:
    cur.execute(
        """
        SELECT o.id, o.source, o.titre, o.type_contrat, o.zone, o.ville,
               COALESCE(o.trajet_tranche, e.trajet_tranche, 'Zone cible') AS trajet_tranche,
               o.entreprise_nom,
               COALESCE(NULLIF(o.entreprise_resume, ''), e.description, '') AS entreprise_resume,
               o.url_directe, o.date_publication, o.score_ia, o.domaine_ia, o.resume_ia,
               e.taille_categorie, e.effectif_label
        FROM offres o
        LEFT JOIN entreprises e ON e.id = o.entreprise_id
        WHERE o.notified_at IS NULL
          AND COALESCE(o.score_ia, 0) >= %s
          AND COALESCE(o.score_ia, 0) < %s
          AND o.statut NOT IN ('Ignorée', 'Refusée', 'Expirée')
        ORDER BY o.score_ia DESC, o.date_publication DESC NULLS LAST, o.id ASC
        LIMIT 25
        """,
        (int(reglages.load(cur)["score_seuil_ignore"]), int(reglages.load(cur)["score_seuil_prioritaire"])),
    )
    rows = [dict(r) for r in cur.fetchall()]
    for r in rows:
        if r.get("date_publication"):
            r["date_publication"] = str(r["date_publication"])
    return rows


def _fetch_unscored_offers(cur, limit: int = 25) -> list[dict[str, Any]]:
    cur.execute(
        """
        SELECT o.id, o.source, o.titre, o.type_contrat, o.zone, o.ville,
               COALESCE(o.trajet_tranche, e.trajet_tranche, '') AS trajet_tranche,
               o.entreprise_nom,
               COALESCE(NULLIF(o.entreprise_resume, ''), e.description, '') AS entreprise_resume,
               LEFT(COALESCE(o.description, ''), 1400) AS description,
               e.taille_categorie, e.libelle_naf
        FROM offres o
        LEFT JOIN entreprises e ON e.id = o.entreprise_id
        WHERE o.score_ia IS NULL
          AND o.statut NOT IN ('Ignorée', 'Ignoré', 'Expirée', 'Expiré')
        ORDER BY o.created_at DESC, o.id DESC
        LIMIT %s
        """,
        (limit,),
    )
    return [dict(r) for r in cur.fetchall()]


def _serialize_dates(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for r in rows:
        for k, v in list(r.items()):
            if hasattr(v, "isoformat"):
                r[k] = v.isoformat()
    return rows


def _stage_filter_clause(mode: str, alias: str = "o.") -> str:
    """Return SQL predicate (6 placeholders) for stage duration, start >= 27 May, and end <= mid-August."""
    dur_overlap = (
        f"{alias}duree_semaines_min IS NOT NULL AND {alias}duree_semaines_min <= %s "
        f"AND COALESCE({alias}duree_semaines_max, {alias}duree_semaines_min) >= %s"
    )
    dur_clause = (
        dur_overlap
        if mode in ("strict", "duree_ok")
        else f"({alias}duree_semaines_min IS NULL OR ({dur_overlap}))"
    )
    start_clause = (
        f"{alias}date_debut_stage IS NOT NULL AND {alias}date_debut_stage >= %s"
        if mode == "strict"
        else f"({alias}date_debut_stage IS NULL OR {alias}date_debut_stage >= %s)"
    )
    end_explicit = f"({alias}date_fin_stage IS NULL OR {alias}date_fin_stage <= %s)"
    implied_cmp = f"({alias}date_debut_stage + (COALESCE({alias}duree_semaines_min, %s) * 7)) <= %s"
    end_implied = implied_cmp if mode == "strict" else f"({alias}date_debut_stage IS NULL OR {implied_cmp})"
    return f"{dur_clause} AND {start_clause} AND {end_explicit} AND {end_implied}"


@app.get("/", response_class=HTMLResponse)
@app.get("/offres", response_class=HTMLResponse)
@app.get("/offres/stages", response_class=HTMLResponse)
@app.get("/offres/alternances", response_class=HTMLResponse)
@app.get("/selection", response_class=HTMLResponse)
@app.get("/selection/stages", response_class=HTMLResponse)
@app.get("/selection/alternances", response_class=HTMLResponse)
@app.get("/spontanees", response_class=HTMLResponse)
@app.get("/spontanees/loperhet", response_class=HTMLResponse)
@app.get("/spontanees/lannion", response_class=HTMLResponse)
@app.get("/spontanees/rennes", response_class=HTMLResponse)
@app.get("/spontanees/caen", response_class=HTMLResponse)
@app.get("/entreprises", response_class=HTMLResponse)
@app.get("/entreprises/carte", response_class=HTMLResponse)
@app.get("/pipeline", response_class=HTMLResponse)
@app.get("/sources", response_class=HTMLResponse)
@app.get("/statistiques", response_class=HTMLResponse)
@app.get("/reglages", response_class=HTMLResponse)
def index(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})


@app.get("/health")
def health():
    with db_cursor(commit=False) as cur:
        cur.execute("SELECT COUNT(*)::int AS entreprises FROM entreprises")
        ec = cur.fetchone()["entreprises"]
        cur.execute("SELECT COUNT(*)::int AS offres FROM offres")
        oc = cur.fetchone()["offres"]
    return {"status": "ok", "db": "connected", "entreprises": ec, "offres": oc}


@app.get("/api/stats")
def get_stats():
    with db_cursor(commit=True) as cur:
        _expire_stale_offers(cur)
        cur.execute("SELECT statut, COUNT(*)::int AS total FROM offres GROUP BY statut ORDER BY total DESC")
        offres_statut = [dict(r) for r in cur.fetchall()]

        cur.execute("SELECT zone, COUNT(*)::int AS total FROM offres GROUP BY zone ORDER BY zone")
        offres_zone = [dict(r) for r in cur.fetchall()]

        cur.execute(
            "SELECT type_contrat, COUNT(*)::int AS total FROM offres WHERE statut NOT IN ('Ignorée', 'Ignoré', 'Expirée', 'Expiré') GROUP BY type_contrat ORDER BY type_contrat"
        )
        offres_contrat = [dict(r) for r in cur.fetchall()]

        cur.execute(
            "SELECT type_contrat, COUNT(*)::int AS total FROM offres WHERE is_starred = TRUE AND statut NOT IN ('Ignorée', 'Ignoré', 'Expirée', 'Expiré') GROUP BY type_contrat ORDER BY type_contrat"
        )
        selection_contrat = [dict(r) for r in cur.fetchall()]

        cur.execute(
            """
            SELECT zone,
                   COUNT(*)::int AS total,
                   SUM(CASE WHEN trajet_tranche = '<=20min' THEN 1 ELSE 0 END)::int AS sous_20min,
                   SUM(CASE WHEN trajet_tranche = '20-30min' THEN 1 ELSE 0 END)::int AS entre_20_30min,
                   SUM(CASE WHEN priorite = 1 THEN 1 ELSE 0 END)::int AS grands_acteurs,
                   SUM(CASE WHEN lba_potentiel THEN 1 ELSE 0 END)::int AS lba_potentiel,
                   SUM(CASE WHEN statut NOT IN ('Non contactée', 'Écartée') THEN 1 ELSE 0 END)::int AS suivies
            FROM entreprises
            GROUP BY zone
            ORDER BY zone
            """
        )
        entreprises_zone = [dict(r) for r in cur.fetchall()]

        from .extras import relances_dues

        relances = relances_dues(cur)

        cur.execute(
            "SELECT COUNT(*)::int AS cnt FROM offres WHERE is_starred = TRUE AND statut NOT IN ('Ignorée', 'Ignoré', 'Expirée', 'Expiré')"
        )
        offres_pointees = cur.fetchone()["cnt"]

        single_stage_params = (
            DEFAULT_STAGE_MAX_WEEKS,
            DEFAULT_STAGE_MIN_WEEKS,
            DEFAULT_STAGE_START_MIN,
            DEFAULT_STAGE_END_MAX,
            DEFAULT_STAGE_MIN_WEEKS,
            DEFAULT_STAGE_END_MAX,
        )
        stage_params = single_stage_params * 3
        cur.execute(
            f"""
            SELECT
                COUNT(*) FILTER (WHERE {_stage_filter_clause('strict', '')})::int AS strict,
                COUNT(*) FILTER (WHERE {_stage_filter_clause('duree_ok', '')})::int AS duree_ok,
                COUNT(*) FILTER (WHERE {_stage_filter_clause('compatible', '')})::int AS compatible
            FROM offres
            WHERE type_contrat = 'stage'
              AND statut NOT IN ('Ignorée', 'Ignoré', 'Expirée', 'Expiré')
            """,
            stage_params,
        )
        sf_row = cur.fetchone()
        stages_filtre = {
            "strict": sf_row["strict"],
            "duree_ok": sf_row["duree_ok"],
            "compatible": sf_row["compatible"],
        }

        cur.execute(
            """
            SELECT zone,
                   COUNT(*)::int AS total,
                   SUM(CASE WHEN COALESCE(spontanee_score, 0) >= 90 THEN 1 ELSE 0 END)::int AS top_prio,
                   SUM(CASE WHEN lba_potentiel THEN 1 ELSE 0 END)::int AS lba,
                   SUM(CASE WHEN statut NOT IN ('Non contactée', 'Écartée') THEN 1 ELSE 0 END)::int AS suivies
            FROM entreprises
            WHERE spontanee_recommandee = TRUE AND statut != 'Écartée'
            GROUP BY zone
            ORDER BY zone
            """
        )
        spontanees_zone = [dict(r) for r in cur.fetchall()]
        spontanees_total = sum(x["total"] for x in spontanees_zone)

        cur.execute("SELECT id, started_at, finished_at, type, status, summary FROM collectes ORDER BY id DESC LIMIT 1")
        row = cur.fetchone()
        last_collect = _serialize_dates([dict(row)])[0] if row else None

    return {
        "offres_par_statut": offres_statut,
        "offres_par_zone": offres_zone,
        "offres_par_contrat": offres_contrat,
        "selection_par_contrat": selection_contrat,
        "offres_pointees": offres_pointees,
        "stages_filtre": stages_filtre,
        "entreprises_par_zone": entreprises_zone,
        "spontanees_par_zone": spontanees_zone,
        "spontanees_total": spontanees_total,
        "relances": relances,
        "derniere_collecte": last_collect,
    }


@app.get("/api/offres")
def list_offres(
    zone: str | None = Query(default=None),
    type_contrat: str | None = Query(default=None),
    statut: str | None = Query(default=None),
    score_min: int | None = Query(default=None),
    starred: bool | None = Query(default=None),
    stage_filter: str | None = Query(default=None),
    duree_min: int = Query(default=DEFAULT_STAGE_MIN_WEEKS, ge=1, le=60),
    duree_max: int = Query(default=DEFAULT_STAGE_MAX_WEEKS, ge=1, le=60),
    debut_min: date = Query(default=DEFAULT_STAGE_START_MIN),
    fin_max: date = Query(default=DEFAULT_STAGE_END_MAX),
    q: str | None = Query(default=None),
    statuts: str | None = Query(default=None, description="Liste séparée par des virgules"),
    entreprise_id: int | None = Query(default=None),
    light: bool = Query(default=False, description="Sans description complète"),
    limit: int = Query(default=500, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
):
    where = ["1=1"]
    params: list[Any] = []
    if entreprise_id is not None:
        where.append("o.entreprise_id = %s")
        params.append(entreprise_id)
    if zone:
        where.append("o.zone = %s")
        params.append(zone)
    if type_contrat:
        where.append("o.type_contrat = %s")
        params.append(type_contrat)
    if stage_filter in ("strict", "duree_ok", "compatible"):
        if type_contrat != "stage":
            where.append("o.type_contrat = 'stage'")
        where.append(_stage_filter_clause(stage_filter, "o."))
        params.extend([duree_max, duree_min, debut_min, fin_max, duree_min, fin_max])
    if statuts:
        wanted = [x.strip() for x in statuts.split(",") if x.strip() in OFFER_STATUTS]
        where.append("o.statut = ANY(%s)")
        params.append(wanted)
    elif statut:
        where.append("o.statut = %s")
        params.append(statut)
    elif entreprise_id is None:
        where.append(f"o.statut NOT IN {INACTIVE_SQL}")
    if score_min is not None:
        where.append("COALESCE(o.score_ia, 0) >= %s")
        params.append(score_min)
    if starred is True:
        where.append("o.is_starred = TRUE")
    if q and q.strip():
        # Recherche sans accents : tous les mots doivent apparaître (titre, entreprise, ville, résumés, description).
        hay = (
            "f_unaccent(lower(o.titre || ' ' || o.entreprise_nom || ' ' || COALESCE(o.ville,'') || ' ' || "
            "COALESCE(o.resume_ia,'') || ' ' || COALESCE(o.domaine_ia,'') || ' ' || COALESCE(o.description,'') || ' ' || "
            "COALESCE(o.notes,'')))"
        )
        for word in q.strip().split()[:8]:
            where.append(f"{hay} LIKE '%%' || f_unaccent(lower(%s)) || '%%'")
            params.append(word)

    desc_col = "LEFT(COALESCE(o.description, ''), 0) AS description" if light else "o.description"
    params.extend([limit, offset])
    sql = f"""
        SELECT o.id, o.source, o.entreprise_id, o.entreprise_nom,
               COALESCE(NULLIF(o.entreprise_resume, ''), e.description, '') AS entreprise_resume,
               o.titre, o.type_contrat, o.duree_semaines_min, o.duree_semaines_max, o.date_debut_stage, o.date_fin_stage,
               o.zone, o.ville,
               COALESCE(o.trajet_tranche, e.trajet_tranche) AS trajet_tranche,
               o.url_directe, {desc_col}, o.date_publication,
               o.raison_score, o.score_feedback, o.score_feedback_note, o.urls_alternatives,
               o.date_entretien, o.statut_change_at,
               (SELECT COUNT(*) FROM lettres l WHERE l.offre_id = o.id)::int AS nb_lettres,
               GREATEST(0, (CURRENT_DATE - COALESCE(o.date_publication, o.created_at::date)))::int AS age_jours,
               (CASE WHEN o.type_contrat = 'stage' THEN {STAGE_EXPIRE_DAYS} ELSE {ALTERNANCE_EXPIRE_DAYS} END)::int AS expire_apres_jours,
               (o.date_publication IS NOT NULL) AS has_date_pub,
               o.score_ia, o.domaine_ia,
               o.resume_ia, o.statut, o.is_starred, o.date_candidature, o.date_relance,
               o.contact_info, o.notes, o.notified_at, o.created_at, o.updated_at,
               e.taille_categorie, e.effectif_label, e.site_web, e.url_carrieres
        FROM offres o
        LEFT JOIN entreprises e ON e.id = o.entreprise_id
        WHERE {' AND '.join(where)}
        ORDER BY COALESCE(o.score_ia, 50) DESC, o.date_publication DESC NULLS LAST, o.id DESC
        LIMIT %s OFFSET %s
    """
    with db_cursor(commit=False) as cur:
        load_settings(cur)
        cur.execute(sql, params)
        return _serialize_dates([dict(r) for r in cur.fetchall()])


@app.post("/api/offres")
def create_offer(payload: OfferCreate):
    ext_id = f"manual-{os.urandom(6).hex()}"
    dmin = payload.duree_semaines_min
    dmax = payload.duree_semaines_max
    start_dt = payload.date_debut_stage
    end_dt = payload.date_fin_stage
    if payload.type_contrat == "stage" and (dmin is None or start_dt is None or end_dt is None):
        p_dmin, p_dmax, p_start, p_end = extract_stage_timing(payload.titre, payload.description)
        if dmin is None:
            dmin = p_dmin
            dmax = p_dmax
        elif dmax is None:
            dmax = dmin
        if start_dt is None:
            start_dt = p_start
        if end_dt is None:
            end_dt = p_end

    with db_cursor() as cur:
        cur.execute(
            "SELECT id, description, trajet_tranche FROM entreprises WHERE LOWER(nom) LIKE %s ORDER BY priorite ASC LIMIT 1",
            (f"%{payload.entreprise_nom.strip().lower()}%",),
        )
        ent = cur.fetchone()
        cur.execute(
            """
            INSERT INTO offres (
                source, external_id, dedup_hash, entreprise_id, entreprise_nom, entreprise_resume,
                titre, type_contrat, duree_semaines_min, duree_semaines_max, date_debut_stage, date_fin_stage,
                zone, ville, trajet_tranche, url_directe, description,
                date_publication, score_ia, statut, is_starred, date_candidature, date_relance, contact_info, notes
            )
            VALUES (
                'manuel', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                CURRENT_DATE, 80, %s, %s, %s, %s, %s, %s
            )
            RETURNING *
            """,
            (
                ext_id,
                ext_id,
                ent["id"] if ent else None,
                payload.entreprise_nom.strip(),
                payload.entreprise_resume or (ent["description"] if ent else None),
                payload.titre.strip(),
                payload.type_contrat,
                dmin,
                dmax,
                start_dt,
                end_dt,
                payload.zone,
                payload.ville,
                ent["trajet_tranche"] if ent else None,
                payload.url_directe.strip(),
                payload.description,
                payload.statut,
                payload.is_starred,
                payload.date_candidature,
                payload.date_relance,
                payload.contact_info,
                payload.notes,
            ),
        )
        row = dict(cur.fetchone())
    return _serialize_dates([row])[0]


@app.patch("/api/offres/{offer_id}")
def patch_offer(offer_id: int, payload: OfferPatch):
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")
    if "date_entretien" in updates and not updates["date_entretien"]:
        updates["date_entretien"] = None
    new_statut = updates.get("statut")
    today = date.today()
    if new_statut == "Postulée" and "date_candidature" not in updates:
        updates["date_candidature_auto"] = today
    if new_statut == "Relancée" and "date_relance" not in updates:
        updates["date_relance"] = today
    auto_cand = updates.pop("date_candidature_auto", None)
    sets = [f"{k} = %s" for k in updates]
    vals_extra: list[Any] = []
    if auto_cand:
        sets.append("date_candidature = COALESCE(date_candidature, %s)")
        vals_extra.append(auto_cand)
    if new_statut:
        sets.append("statut_change_at = CASE WHEN statut IS DISTINCT FROM %s THEN NOW() ELSE statut_change_at END")
        vals_extra.append(new_statut)
    sets.append("updated_at = NOW()")
    vals = list(updates.values()) + vals_extra + [offer_id]
    with db_cursor() as cur:
        cur.execute(f"UPDATE offres SET {', '.join(sets)} WHERE id = %s RETURNING *", vals)
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Offre introuvable")
        return _serialize_dates([dict(row)])[0]


@app.get("/api/entreprises")
def list_entreprises(
    zone: str | None = Query(default=None),
    trajet_tranche: str | None = Query(default=None),
    taille_categorie: str | None = Query(default=None),
    lba_potentiel: bool | None = Query(default=None),
    spontanee: bool | None = Query(default=None),
    score_min: int | None = Query(default=None),
    statut: str | None = Query(default=None),
    q: str | None = Query(default=None),
):
    where = ["1=1"]
    params: list[Any] = []
    if zone:
        where.append("e.zone = %s")
        params.append(zone)
    if trajet_tranche:
        where.append("e.trajet_tranche = %s")
        params.append(trajet_tranche)
    if taille_categorie:
        where.append("e.taille_categorie = %s")
        params.append(taille_categorie)
    if lba_potentiel is not None:
        where.append("e.lba_potentiel = %s")
        params.append(lba_potentiel)
    if spontanee is True:
        where.append("e.spontanee_recommandee = TRUE")
        if score_min is not None:
            where.append("COALESCE(e.spontanee_score, 0) >= %s")
            params.append(score_min)
        if not statut:
            where.append("e.statut != 'Écartée'")
    if statut:
        where.append("e.statut = %s")
        params.append(statut)
    if q:
        where.append("(e.nom ILIKE %s OR COALESCE(e.ville,'') ILIKE %s OR COALESCE(e.description,'') ILIKE %s OR COALESCE(e.libelle_naf,'') ILIKE %s OR COALESCE(e.spontanee_raison,'') ILIKE %s)")
        like = f"%{q.strip()}%"
        params.extend([like, like, like, like, like])

    order_sql = (
        "ORDER BY e.spontanee_score DESC NULLS LAST, e.lba_potentiel DESC, e.priorite ASC, e.distance_km ASC NULLS LAST, e.nom ASC"
        if spontanee is True
        else "ORDER BY e.priorite ASC, e.lba_potentiel DESC, e.distance_km ASC NULLS LAST, e.nom ASC"
    )
    sql = f"""
        SELECT e.*, COALESCE(oc.cnt, 0)::int AS nb_offres
        FROM entreprises e
        LEFT JOIN (
            SELECT entreprise_id, COUNT(*) AS cnt
            FROM offres
            WHERE entreprise_id IS NOT NULL
            GROUP BY entreprise_id
        ) oc ON oc.entreprise_id = e.id
        WHERE {' AND '.join(where)}
        {order_sql}
        LIMIT 1000
    """
    with db_cursor(commit=False) as cur:
        cur.execute(sql, params)
        return _serialize_dates([dict(r) for r in cur.fetchall()])


@app.post("/api/entreprises")
def create_company(payload: CompanyCreate):
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO entreprises (
                siret, nom, zone, ville, trajet_tranche, taille_categorie,
                priorite, description, site_web, url_carrieres, statut,
                spontanee_recommandee, spontanee_score, spontanee_raison,
                contact_nom, contact_email, date_contact, date_relance, notes, source
            )
            VALUES (NULL, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'manuel')
            RETURNING *
            """,
            (
                payload.nom.strip(),
                payload.zone,
                payload.ville,
                payload.trajet_tranche,
                payload.taille_categorie,
                payload.priorite,
                payload.description,
                payload.site_web,
                payload.url_carrieres,
                payload.statut,
                payload.spontanee_recommandee,
                payload.spontanee_score,
                payload.spontanee_raison,
                payload.contact_nom,
                payload.contact_email,
                payload.date_contact,
                payload.date_relance,
                payload.notes,
            ),
        )
        return _serialize_dates([dict(cur.fetchone())])[0]


@app.patch("/api/entreprises/{company_id}")
def patch_company(company_id: int, payload: CompanyPatch):
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")
    if "date_entretien" in updates and not updates["date_entretien"]:
        updates["date_entretien"] = None
    if updates.get("statut") == "Relancée" and "date_relance" not in updates:
        updates["date_relance"] = date.today()
    sets = [f"{k} = %s" for k in updates]
    sets.append("updated_at = NOW()")
    vals = list(updates.values()) + [company_id]
    with db_cursor() as cur:
        cur.execute(f"UPDATE entreprises SET {', '.join(sets)} WHERE id = %s RETURNING *", vals)
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Entreprise introuvable")
        return _serialize_dates([dict(row)])[0]


@app.get("/api/export.xlsx")
def export_excel():
    with db_cursor(commit=False) as cur:
        cur.execute(
            """
            SELECT o.*, COALESCE(NULLIF(o.entreprise_resume, ''), e.description, '') AS entreprise_resume
            FROM offres o
            LEFT JOIN entreprises e ON e.id = o.entreprise_id
            WHERE o.statut NOT IN ('Ignorée', 'Ignoré', 'Expirée', 'Expiré')
            ORDER BY COALESCE(o.score_ia, 50) DESC, o.id DESC
            """
        )
        offres = [dict(r) for r in cur.fetchall()]
        cur.execute(
            "SELECT * FROM entreprises ORDER BY priorite ASC, lba_potentiel DESC, zone ASC, nom ASC"
        )
        entreprises = [dict(r) for r in cur.fetchall()]

    xlsx = build_workbook_bytes(offres, entreprises)
    return Response(
        content=xlsx,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="homelab_carriere_suivi.xlsx"'},
    )


def _run_collect_offers(trigger_type: str) -> dict[str, Any]:
    with db_cursor() as cur:
        cur.execute("INSERT INTO collectes (type, status) VALUES (%s, 'running') RETURNING id", (trigger_type,))
        cid = cur.fetchone()["id"]
    try:
        with db_cursor() as cur:
            load_settings(cur)
            summary = collect_all_offers(cur)
            summary["expired_auto"] = _expire_stale_offers(cur)
            unscored = _fetch_unscored_offers(cur, limit=25)
            pending = _fetch_pending_notifications(cur)
            scoring_context = build_scoring_context(cur)
        with db_cursor() as cur:
            cur.execute(
                "UPDATE collectes SET finished_at = NOW(), status = 'success', summary = %s::jsonb WHERE id = %s",
                (json.dumps(summary), cid),
            )
        return {
            "collect_id": cid,
            "run_summary": summary,
            "unscored_offers": unscored,
            "pending_to_notify": pending,
            "scoring_context": scoring_context,
        }
    except Exception as exc:
        with db_cursor() as cur:
            cur.execute(
                "UPDATE collectes SET finished_at = NOW(), status = 'error', summary = %s::jsonb WHERE id = %s",
                (json.dumps({"error": str(exc)[:500]}), cid),
            )
        raise


# --- Collecte en arrière-plan -------------------------------------------------
# Une collecte dure 30 s à plus de 2 min : elle tourne dans un thread, une seule à la
# fois (un seul worker uvicorn, registre en mémoire). n8n et l'interface lancent la
# collecte puis interrogent son état.
COLLECT_JOB_MAX_SECONDS = 15 * 60
_collect_lock = threading.Lock()
_collect_jobs: dict[str, dict[str, Any]] = {}


def _job_view(job: dict[str, Any], *, full: bool) -> dict[str, Any]:
    if job["status"] == "running" and time.time() - job["started"] > COLLECT_JOB_MAX_SECONDS:
        job.update(status="error", error="Collecte bloquée depuis plus de 15 min", finished=time.time())
    view = {
        "job_id": job["id"],
        "status": job["status"],
        "trigger": job["trigger"],
        "duree_s": round((job.get("finished") or time.time()) - job["started"]),
    }
    if job["status"] == "error":
        view["error"] = job.get("error")
    if job["status"] == "success":
        res = job.get("result") or {}
        view.update(res if full else {"collect_id": res.get("collect_id"), "run_summary": res.get("run_summary")})
    return view


def _collect_worker(job: dict[str, Any]) -> None:
    try:
        job["result"] = _run_collect_offers(job["trigger"])
        job["status"] = "success"
    except Exception as exc:  # noqa: BLE001 — l'erreur est déjà tracée dans `collectes`
        job["status"] = "error"
        job["error"] = _offers_collect._sanitize_error(exc)
    finally:
        job["finished"] = time.time()


def start_collect_job(trigger: str) -> tuple[dict[str, Any], bool]:
    """Lance une collecte, ou renvoie celle déjà en cours. Retourne (job, créé)."""
    with _collect_lock:
        for job in _collect_jobs.values():
            if job["status"] == "running":
                _job_view(job, full=False)  # applique le délai maximal
                if job["status"] == "running":
                    return job, False
        job = {"id": uuid.uuid4().hex[:12], "trigger": trigger, "status": "running", "started": time.time()}
        _collect_jobs[job["id"]] = job
        for old in sorted(_collect_jobs.values(), key=lambda j: j["started"])[:-10]:
            _collect_jobs.pop(old["id"], None)
        job["thread"] = threading.Thread(target=_collect_worker, args=(job,), name=f"collect-{job['id']}", daemon=True)
        job["thread"].start()
        return job, True


def _get_job(job_id: str) -> dict[str, Any]:
    job = _collect_jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Collecte inconnue (l'appli a peut-être redémarré)")
    return job


@app.post("/api/ui/collect-offers", status_code=202)
def ui_collect_offers():
    job, _ = start_collect_job("ui_manual")
    return _job_view(job, full=False)


@app.get("/api/ui/collect-offers/{job_id}")
def ui_collect_status(job_id: str):
    return _job_view(_get_job(job_id), full=False)


@app.post("/api/internal/sync-companies", dependencies=[Depends(require_internal_key)])
def internal_sync_companies(force: bool = Query(default=False)):
    with db_cursor() as cur:
        cur.execute("INSERT INTO collectes (type, status) VALUES ('companies', 'running') RETURNING id")
        cid = cur.fetchone()["id"]
    try:
        with db_cursor() as cur:
            summary = sync_all_companies(cur, force_refresh_zones=force)
        with db_cursor() as cur:
            cur.execute(
                "UPDATE collectes SET finished_at = NOW(), status = 'success', summary = %s::jsonb WHERE id = %s",
                (json.dumps(summary), cid),
            )
        return {"collect_id": cid, "summary": summary}
    except Exception as exc:
        with db_cursor() as cur:
            cur.execute(
                "UPDATE collectes SET finished_at = NOW(), status = 'error', summary = %s::jsonb WHERE id = %s",
                (json.dumps({"error": str(exc)[:500]}), cid),
            )
        raise


@app.post("/api/internal/collect-offers", dependencies=[Depends(require_internal_key)])
def internal_collect_offers(mode: Literal["sync", "async"] = Query(default="sync")):
    """`mode=async` : renvoie tout de suite {job_id, status} ; `sync` (compatibilité) attend la fin."""
    job, _ = start_collect_job("n8n_offers")
    if mode == "async":
        return JSONResponse(_job_view(job, full=False), status_code=202)
    job["thread"].join(timeout=COLLECT_JOB_MAX_SECONDS)
    if job["status"] != "success":
        raise HTTPException(status_code=500, detail=job.get("error") or "Collecte inachevée")
    return job["result"]


@app.get("/api/internal/collect-offers/{job_id}", dependencies=[Depends(require_internal_key)])
def internal_collect_status(job_id: str):
    """État d'une collecte ; une fois terminée, contient le même résultat que le mode synchrone."""
    return _job_view(_get_job(job_id), full=True)


@app.post("/api/internal/apply-scores", dependencies=[Depends(require_internal_key)])
def internal_apply_scores(payload: ApplyScoresPayload):
    updated = 0
    with db_cursor() as cur:
        seuil = int(load_settings(cur)["score_seuil_ignore"])
        for item in payload.scores:
            cur.execute(
                """
                UPDATE offres SET
                    score_ia = %s,
                    domaine_ia = COALESCE(%s, domaine_ia),
                    resume_ia = COALESCE(%s, resume_ia),
                    entreprise_resume = COALESCE(NULLIF(%s, ''), entreprise_resume),
                    raison_score = COALESCE(NULLIF(%s, ''), raison_score),
                    duree_semaines_min = COALESCE(duree_semaines_min, %s),
                    duree_semaines_max = COALESCE(duree_semaines_max, %s),
                    date_debut_stage = COALESCE(date_debut_stage, %s),
                    date_fin_stage = COALESCE(date_fin_stage, %s),
                    statut = CASE WHEN %s < %s AND statut = 'À voir' THEN 'Ignorée' ELSE statut END,
                    updated_at = NOW()
                WHERE id = %s
                """,
                (
                    item.score_ia,
                    item.domaine_ia,
                    item.resume_ia,
                    item.entreprise_resume,
                    item.raison_score,
                    item.duree_semaines_min,
                    item.duree_semaines_max,
                    item.date_debut_stage,
                    item.date_fin_stage,
                    item.score_ia,
                    seuil,
                    item.id,
                ),
            )
            updated += cur.rowcount
        pending = _fetch_pending_notifications(cur)
    return {"updated": updated, "pending_to_notify": pending}


@app.post("/api/internal/mark-notified", dependencies=[Depends(require_internal_key)])
def internal_mark_notified(payload: MarkNotifiedPayload):
    if not payload.ids:
        return {"marked": 0}
    with db_cursor() as cur:
        cur.execute(
            "UPDATE offres SET notified_at = NOW(), updated_at = NOW() WHERE id = ANY(%s) AND notified_at IS NULL",
            (payload.ids,),
        )
        return {"marked": cur.rowcount}


@app.post("/api/internal/fetch-alert-emails", dependencies=[Depends(require_internal_key)])
def internal_fetch_alert_emails(
    limit: int = Query(default=8, ge=1, le=30),
    mailbox: str = Query(default="gmail", pattern="^(gmail|enssat)$"),
):
    return fetch_unseen_alert_emails(limit=limit, mailbox=mailbox)


@app.post("/api/internal/ingest-email-offers", dependencies=[Depends(require_internal_key)])
def internal_ingest_email_offers(payload: IngestEmailOffersPayload):
    offers_dicts = [item.model_dump() for item in payload.offers]
    with db_cursor() as cur:
        cur.execute("INSERT INTO collectes (type, status) VALUES ('mail_imap', 'running') RETURNING id")
        cid = cur.fetchone()["id"]
    try:
        with db_cursor() as cur:
            summary = ingest_email_offers(cur, offers_dicts)
            pending = _fetch_pending_notifications(cur)
        marked_seen = mark_emails_seen(payload.mark_seen_uids)
        summary["marked_seen"] = marked_seen
        with db_cursor() as cur:
            cur.execute(
                "UPDATE collectes SET finished_at = NOW(), status = 'success', summary = %s::jsonb WHERE id = %s",
                (json.dumps(summary), cid),
            )
        return {"collect_id": cid, "summary": summary, "pending_to_notify": pending}
    except Exception as exc:
        with db_cursor() as cur:
            cur.execute(
                "UPDATE collectes SET finished_at = NOW(), status = 'error', summary = %s::jsonb WHERE id = %s",
                (json.dumps({"error": str(exc)[:500]}), cid),
            )
        raise


@app.get("/api/internal/check-apis", dependencies=[Depends(require_internal_key)])
def internal_check_apis():
    with db_cursor(commit=False) as cur:
        return run_api_health_checks(cur)


from .extras import build_scoring_context, router as extras_router  # noqa: E402

app.include_router(extras_router)

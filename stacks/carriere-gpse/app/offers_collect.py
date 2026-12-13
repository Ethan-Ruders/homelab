"""Multi-source internship collector for Radar Stages GPSE (stages only, <= 45 min around Plouedern)."""
from __future__ import annotations

import calendar
from datetime import date, timedelta
import hashlib
import html
import logging
import os
import re
import time
import unicodedata
from typing import Any

import httpx

from radar_common.http import sanitize_error as _sanitize_error
from radar_common.sources import adzuna as adzuna_src
from radar_common.sources import smartrecruiters as smartrecruiters_src
from radar_common.stage_timing import extract_stage_timing  # noqa: F401  (réexporté pour main)
from radar_common.text import clean_html as _clean_html
from radar_common.text import norm as _norm
from radar_common.text import parse_date as _parse_date

from .geo import ZONES, classify_travel_time, ensure_zones_isochrones

logger = logging.getLogger(__name__)

THALES_JOBS_URL = "https://thales.wd3.myworkdayjobs.com/wday/cxs/thales/Careers/jobs"
THALES_BASE_URL = "https://thales.wd3.myworkdayjobs.com"
SOPRA_JOBS_URL = "https://api.smartrecruiters.com/v1/companies/SopraSteria1/postings"

ZONE_CITIES: dict[str, tuple[str, ...]] = {
    "plouedern": (
        "PLOUEDERN", "LANDERNEAU", "BREST", "PLOUZANE", "GUIPAVAS", "GOUESNOU",
        "PLOUGASTEL", "RELECQ", "DAOULAS", "DIRINON", "PLABENNEC", "BOHARS",
        "GUILERS", "MILIZAC", "SAINT RENAN", "LOCMARIA", "LESNEVEN", "LANDIVISIAU",
        "MORLAIX", "SAINT MARTIN DES CHAMPS", "PENCRAN", "CHATEAULIN", "LANNILIS",
        "SAINT POL DE LEON", "FINISTERE", "29",
    ),
}

ZONE_20MIN_CITIES = (
    "PLOUEDERN", "LANDERNEAU", "GUIPAVAS", "PENCRAN", "DIRINON", "PLABENNEC",
    "LESNEVEN", "GOUESNOU", "RELECQ", "BREST", "LANDIVISIAU",
)
ZONE_30MIN_CITIES = (
    "PLOUZANE", "LOCMARIA", "PLOUGASTEL", "DAOULAS", "BOHARS", "GUILERS", "SAINT RENAN", "MILIZAC",
)

GPSE_RELEVANCE_RE = re.compile(
    r"(?:"
    r"\b(?:EMBARQU\w*|ELECTRONIQ\w*|HARDWARE|FIRMWARE|FPGA|VHDL|VERILOG|"
    r"MICROCONTROLEUR\w*|STM32|\bARM\b|RTOS|FREERTOS|PCB|ALTIUM|KICAD|"
    r"PHYSIQU\w*|OPTIQU\w*|PHOTONIQ\w*|LASER|OPTODE\w*|ACOUSTIQ\w*|SONAR|RADAR|"
    r"HYPERFREQUENC\w*|RADIOFREQUENC\w*|RF|ANTENN\w*|ELECTROMAGNET\w*|MAGNETI\w*|"
    r"CAPTEUR\w*|INSTRUMENTATION|METROLOGI\w*|MESURES?|ESSAIS?|"
    r"DSP|MATLAB|SIMULINK|LABVIEW|MECATRONIQ\w*|ROBOTIQ\w*|AUTOMATISM\w*|"
    r"DRONE\w*|AUV|ROV|SATELLIT\w*|SPATIAL|AERONAUTIQ\w*|NAVAL\w*|"
    r"THERMIQU\w*|CFD|HYDRODYNAMIQ\w*|ADCP|REFLECTIVITE|"
    r"CND|NDT|ULTRASON\w*|SEMI\s*-?\s*CONDUCTEUR\w*|ELECTROTECHNIQ\w*|"
    r"HAUTE\s+TENSION|ENERGIES?\s+MARINES?)\b|"
    r"\bBANC\s+DE\s+TEST\b|"
    r"\bTRAITEMENT\s+DU\s+SIGNAL\b|"
    r"\bCONTROLE\s*-?\s*COMMANDE\b|"
    r"\bCONTROLE\s+NON\s+DESTRUCTIF\b|"
    r"\bMODELISATION\s+NUMERIQUE\b|"
    r"\bSYSTEMES?\s+EMBARQUES?\b|"
    r"\bTEMPS\s+REEL\b|"
    r"\bBUS\s+(?:CAN|SPI|I2C)\b|"
    r"\bC\s*/\s*C\+\+|"
    r"(?<!\w)C\+\+(?!\w)"
    r")"
)

OFFER_EXCLUDE_KEYWORDS = (
    "PATHOLOGIE VEGETALE", "GENETIQUE", "BIOLOGIE", "MICRO-ALGUES", "ALGU", "LARVE",
    "PECHE", "AGRONOM", "LABORATOIRE MEDICAL", "BIOLOGIE MEDICALE", "INFIRMIER",
    "SOIGNANT", "VETERINAIRE", "COMPTABLE", "MARKETING", "COMMUNICATION",
    "RESSOURCES HUMAINES", "COMMERCIAL", "VENDEUR", "CUISIN", "RESTAURATION",
    "GENIE CIVIL", "IMMOBILIER", "JURIDIQUE", "DROIT", "BANQUE", "ASSURANCE",
    "CHAUFFEUR", "PLOMBIER", "MENUIS", "MACON", "CARISTE", "MAGASINIER",
)


def _detect_zone_and_trajet(
    lon: float | None,
    lat: float | None,
    location_text: str,
    zones: dict[str, dict[str, Any]],
) -> tuple[str | None, str | None]:
    if lon is not None and lat is not None:
        for zcode, zdata in zones.items():
            tr = classify_travel_time(
                lon, lat, zdata["iso20_geojson"], zdata["iso30_geojson"], zdata["iso45_geojson"]
            )
            if tr:
                return zcode, tr

    loc_norm = _norm(location_text)
    for kw in ZONE_CITIES["plouedern"]:
        if f" {kw} " in loc_norm or kw in loc_norm:
            if any(c in loc_norm for c in ZONE_20MIN_CITIES):
                return "plouedern", "<=20min"
            if any(c in loc_norm for c in ZONE_30MIN_CITIES):
                return "plouedern", "20-30min"
            return "plouedern", "30-45min"
    return None, None


def _classify_stage_only(title: str, raw_types: str = "") -> str | None:
    """Accept internships (stages) ONLY when explicitly indicated in the title; reject alternance/CDI."""
    alt_keys = ("ALTERNAN", "APPRENTI", "CONTRAT PRO", "PROFESSIONNALISATION")
    stage_keys = ("STAGE", "STAGIAIRE", "INTERNSHIP", " INTERN ")

    t_title = _norm(title)
    has_stage_title = any(k in t_title for k in stage_keys)
    has_alt_title = any(k in t_title for k in alt_keys)

    if not has_stage_title or has_alt_title:
        return None
    if any(k in _norm(raw_types) for k in alt_keys):
        return None
    return "stage"


def _is_relevant_domain(title: str, desc: str) -> bool:
    t = _norm(f"{title} {desc[:900]}")
    if any(bad in t for bad in OFFER_EXCLUDE_KEYWORDS):
        return False
    return bool(GPSE_RELEVANCE_RE.search(t))


def _match_company(cur, siret: str | None, name: str) -> tuple[int | None, str | None, str | None]:
    if siret and len(siret.strip()) == 14:
        cur.execute("SELECT id, description, trajet_tranche FROM entreprises WHERE siret = %s LIMIT 1", (siret.strip(),))
        r = cur.fetchone()
        if r:
            return r["id"], r["description"], r["trajet_tranche"]

    clean = re.sub(r"[^A-Z0-9 ]+", " ", _norm(name)).strip()
    if len(clean) >= 3:
        first_tok = clean.split()[0]
        if len(first_tok) >= 4:
            cur.execute(
                "SELECT id, nom, description, trajet_tranche FROM entreprises WHERE UPPER(nom) LIKE %s ORDER BY priorite ASC LIMIT 5",
                (f"%{first_tok}%",),
            )
            for cand in cur.fetchall():
                if first_tok in _norm(cand["nom"]):
                    return cand["id"], cand["description"], cand["trajet_tranche"]
    return None, None, None


def _norm_dedup_title(title: str) -> str:
    t = _norm(title)
    t = re.sub(r"\b(?:STAGE|STAGIAIRE|INTERNSHIP|H\s*/\s*F|F\s*/\s*H)\b", " ", t)
    t = re.sub(r"[^A-Z0-9]+", " ", t)
    return " ".join(t.split())


def _upsert_offer(cur, item: dict[str, Any]) -> bool:
    dedup_raw = f"{_norm(item['entreprise_nom']).strip()}|{_norm_dedup_title(item['titre'])}|{item['zone']}"
    item["dedup_hash"] = hashlib.sha256(dedup_raw.encode("utf-8")).hexdigest()
    item["type_contrat"] = "stage"

    dmin, dmax, start_dt, end_dt = extract_stage_timing(
        item["titre"],
        item.get("description"),
        item.get("date_publication"),
    )
    item["duree_semaines_min"] = dmin
    item["duree_semaines_max"] = dmax
    item["date_debut_stage"] = start_dt
    item["date_fin_stage"] = end_dt

    ent_id, ent_desc, ent_trajet = _match_company(cur, item.pop("siret", None), item["entreprise_nom"])
    item["entreprise_id"] = ent_id
    if not item.get("entreprise_resume") and ent_desc:
        item["entreprise_resume"] = ent_desc
    if not item.get("trajet_tranche") and ent_trajet:
        item["trajet_tranche"] = ent_trajet

    cur.execute(
        """
        SELECT id FROM offres
        WHERE dedup_hash = %s AND (source != %s OR external_id != %s)
        ORDER BY id ASC
        LIMIT 1
        """,
        (item["dedup_hash"], item["source"], item["external_id"]),
    )
    dup = cur.fetchone()
    if dup:
        cur.execute(
            """
            UPDATE offres SET
                entreprise_id = COALESCE(entreprise_id, %(entreprise_id)s),
                entreprise_resume = COALESCE(NULLIF(entreprise_resume, ''), %(entreprise_resume)s),
                duree_semaines_min = COALESCE(duree_semaines_min, %(duree_semaines_min)s),
                duree_semaines_max = COALESCE(duree_semaines_max, %(duree_semaines_max)s),
                date_debut_stage = COALESCE(date_debut_stage, %(date_debut_stage)s),
                date_fin_stage = COALESCE(date_fin_stage, %(date_fin_stage)s),
                trajet_tranche = COALESCE(trajet_tranche, %(trajet_tranche)s),
                description = COALESCE(NULLIF(description, ''), %(description)s),
                updated_at = NOW()
            WHERE id = %(dup_id)s
            """,
            {**item, "dup_id": dup["id"]},
        )
        return False

    cur.execute(
        """
        INSERT INTO offres (
            source, external_id, dedup_hash, entreprise_id, entreprise_nom, entreprise_resume,
            titre, type_contrat, duree_semaines_min, duree_semaines_max, date_debut_stage, date_fin_stage,
            zone, ville, trajet_tranche, url_directe, description, date_publication
        )
        VALUES (
            %(source)s, %(external_id)s, %(dedup_hash)s, %(entreprise_id)s, %(entreprise_nom)s, %(entreprise_resume)s,
            %(titre)s, %(type_contrat)s, %(duree_semaines_min)s, %(duree_semaines_max)s, %(date_debut_stage)s, %(date_fin_stage)s,
            %(zone)s, %(ville)s, %(trajet_tranche)s, %(url_directe)s, %(description)s, %(date_publication)s
        )
        ON CONFLICT (source, external_id) DO UPDATE SET
            entreprise_id = COALESCE(offres.entreprise_id, EXCLUDED.entreprise_id),
            entreprise_resume = COALESCE(NULLIF(offres.entreprise_resume, ''), EXCLUDED.entreprise_resume),
            duree_semaines_min = COALESCE(offres.duree_semaines_min, EXCLUDED.duree_semaines_min),
            duree_semaines_max = COALESCE(offres.duree_semaines_max, EXCLUDED.duree_semaines_max),
            date_debut_stage = COALESCE(offres.date_debut_stage, EXCLUDED.date_debut_stage),
            date_fin_stage = COALESCE(offres.date_fin_stage, EXCLUDED.date_fin_stage),
            trajet_tranche = COALESCE(offres.trajet_tranche, EXCLUDED.trajet_tranche),
            url_directe = EXCLUDED.url_directe,
            description = COALESCE(NULLIF(EXCLUDED.description, ''), offres.description),
            updated_at = NOW()
        RETURNING (xmax = 0) AS inserted
        """,
        item,
    )
    row = cur.fetchone()
    return bool(row and row["inserted"])


_ADZUNA_WHAT_OR = (
    "embarque electronique physique optique photonique fpga capteurs instrumentation robotique "
    "acoustique signal firmware mecatronique mesures modelisation sonar radar"
)
_ADZUNA_QUERIES: list[dict[str, Any]] = [
    {"_page": 1, "where": "Brest", "distance": 45, "what": "stage", "what_or": _ADZUNA_WHAT_OR},
    {"_page": 2, "where": "Brest", "distance": 45, "what": "stage", "what_or": _ADZUNA_WHAT_OR},
    {"_page": 1, "where": "Brest", "distance": 45, "what": "stage embarque"},
    {"_page": 1, "where": "Brest", "distance": 45, "what": "stage electronique"},
    {"_page": 1, "where": "Brest", "distance": 45, "what": "stage physique"},
    {"_page": 1, "where": "Brest", "distance": 45, "what": "stage instrumentation"},
    {"_page": 1, "where": "Morlaix", "distance": 25, "what": "stage",
     "what_or": "embarque electronique physique capteurs instrumentation robotique"},
]


def _collect_adzuna(client: httpx.Client, zones: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in adzuna_src.iter_postings(client, _ADZUNA_QUERIES, max_days_old=60, pause=0.2):
        if not _classify_stage_only(r.title, r.description[:300]):
            continue
        if not _is_relevant_domain(r.title, r.description):
            continue
        mz, trajet = _detect_zone_and_trajet(r.lon, r.lat, r.location, zones)
        if not mz:
            continue
        out.append({
            "source": "adzuna",
            "external_id": r.id,
            "siret": None,
            "entreprise_nom": r.company,
            "entreprise_resume": None,
            "titre": r.title,
            "type_contrat": "stage",
            "zone": mz,
            "ville": r.location,
            "trajet_tranche": trajet,
            "url_directe": r.url,
            "description": r.description,
            "date_publication": r.date_publication,
        })
    return out


def _collect_thales(client: httpx.Client, zones: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for query in ("Brest", "Brest stage"):
        time.sleep(1.5)
        resp = client.post(
            THALES_JOBS_URL,
            json={"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": query},
        )
        resp.raise_for_status()
        for post in resp.json().get("jobPostings") or []:
            path = post.get("externalPath") or ""
            title = (post.get("title") or "").strip()
            if not path or path in seen_paths or not title:
                continue
            if not _classify_stage_only(title):
                continue

            detail = {}
            try:
                time.sleep(1.2)
                dr = client.get(f"{THALES_BASE_URL}/wday/cxs/thales/Careers{path}")
                if dr.status_code == 200:
                    detail = dr.json().get("jobPostingInfo") or {}
            except Exception:
                pass

            full_loc = f"{detail.get('location') or ''} {post.get('locationsText') or ''} {title}"
            zcode, trajet = _detect_zone_and_trajet(None, None, full_loc, zones)
            if not zcode:
                continue
            desc = _clean_html(detail.get("jobDescription") or "")
            if not _is_relevant_domain(title, desc):
                continue

            seen_paths.add(path)
            out.append({
                "source": "thales_workday",
                "external_id": path,
                "siret": None,
                "entreprise_nom": "Thales",
                "entreprise_resume": None,
                "titre": title,
                "type_contrat": "stage",
                "zone": zcode,
                "ville": detail.get("location") or post.get("locationsText") or "Brest",
                "trajet_tranche": trajet,
                "url_directe": f"{THALES_BASE_URL}/fr-FR/Careers{path}",
                "description": desc,
                "date_publication": _parse_date(detail.get("startDate")),
            })
    return out


def _collect_sopra(client: httpx.Client, zones: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    zone_of: dict[str, tuple[str | None, str | None]] = {}

    def keep(p: smartrecruiters_src.SmartRecruitersPosting) -> bool:
        if not _classify_stage_only(p.title, p.raw_types):
            return False
        zcode, trajet = _detect_zone_and_trajet(p.lon, p.lat, f"{p.city} {p.full_location}", zones)
        zone_of[p.id] = (zcode, trajet)
        return bool(zcode)

    out: list[dict[str, Any]] = []
    for p in smartrecruiters_src.iter_postings(client, "SopraSteria1", ("Brest", "Guipavas"), keep=keep):
        desc = p.description
        if not _is_relevant_domain(p.title, desc):
            continue
        zcode, trajet = zone_of[p.id]
        out.append({
            "source": "sopra_smartrecruiters",
            "external_id": p.id,
            "siret": None,
            "entreprise_nom": "Sopra Steria",
            "entreprise_resume": None,
            "titre": p.title,
            "type_contrat": "stage",
            "zone": zcode,
            "ville": p.city or p.query,
            "trajet_tranche": trajet,
            "url_directe": p.url,
            "description": desc,
            "date_publication": p.date_publication,
        })
    return out


def collect_all_offers(cur) -> dict[str, Any]:
    """Run all configured GPSE stage collectors and upsert rows into `offres`."""
    zones = ensure_zones_isochrones(cur, force_refresh=False)
    collectors = [
        ("adzuna", _collect_adzuna),
        ("thales_workday", _collect_thales),
        ("sopra_smartrecruiters", _collect_sopra),
    ]

    summary: dict[str, Any] = {"sources": {}, "total_fetched": 0, "total_inserted": 0, "total_upserted": 0}
    with httpx.Client(timeout=25.0, follow_redirects=True, headers={"User-Agent": "Homelab-GPSE-Radar/1.0"}) as client:
        for name, fn in collectors:
            try:
                items = fn(client, zones)
                inserted = 0
                upserted = 0
                for item in items:
                    res = _upsert_offer(cur, item)
                    upserted += 1
                    if res:
                        inserted += 1
                summary["sources"][name] = {
                    "fetched": len(items),
                    "inserted": inserted,
                }
                summary["total_fetched"] += len(items)
                summary["total_inserted"] += inserted
                summary["total_upserted"] += upserted
            except Exception as exc:
                safe_err = _sanitize_error(exc)
                logger.warning("Collector %s failed: %s", name, safe_err)
                summary["sources"][name] = {"error": safe_err}

    return summary

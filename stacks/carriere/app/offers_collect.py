"""Multi-source offer collector for Homelab Career Radar."""
from __future__ import annotations

import calendar
from datetime import date, timedelta
from email.utils import parsedate_to_datetime
import hashlib
import html
import json
import logging
import os
import re
import time
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any

import httpx

from radar_common.http import BROWSER_UA as _BROWSER_UA
from radar_common.http import request_with_retry as _request_with_retry
from radar_common.http import sanitize_error as _sanitize_error
from radar_common.sources import adzuna as adzuna_src
from radar_common.sources import smartrecruiters as smartrecruiters_src
from radar_common.stage_timing import extract_stage_timing  # noqa: F401  (réexporté pour main/mail_ingest)
from radar_common.text import clean_html as _clean_html
from radar_common.text import norm as _norm
from radar_common.text import parse_date as _parse_date

from .geo import ZONES, classify_travel_time, ensure_zones_isochrones

logger = logging.getLogger(__name__)

# France Travail : API « Offres d'emploi » fermée aux nouveaux comptes (2026) ; ses offres
# d'alternance arrivent via La Bonne Alternance, les autres via les alertes mail.
LBA_SEARCH_URL = "https://api.apprentissage.beta.gouv.fr/api/job/v1/search"
THALES_SEARCH_URL = "https://careers.thalesgroup.com/fr/fr/search-results"
THALES_JOB_BASE_URL = "https://careers.thalesgroup.com/fr/fr/job/"
SOPRA_JOBS_URL = "https://api.smartrecruiters.com/v1/companies/SopraSteria1/postings"
NOKIA_JOBS_URL = "https://fa-evmr-saasfaprod1.fa.ocs.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
ARKEA_RSS_URL = "https://cmarkea-recrute.talent-soft.com/Handlers/OfferRss.ashx"
NAVAL_GROUP_RSS_URL = "https://dcns-recrute.talent-soft.com/Handlers/OfferRss.ashx"
CEA_RSS_URL = "https://www.emploi.cea.fr/Handlers/OfferRss.ashx"
ORANGE_SEARCH_URL = "https://orange.jobs/fr/fr/search-results"
# Capgemini a remplacé son API WordPress (wp-json/macs/v1/jobs, 404 depuis déc. 2026)
# par le backend « jobstream » utilisé par sa page d'offres (même schéma JSON).
CAPGEMINI_JOBS_URL = "https://cg-jobstream-api.azurewebsites.net/api/job-search"
OVH_SEARCH_URL = "https://careers.ovhcloud.com/search/"
CLOUD_TEMPLE_CAREERS_URL = "https://www.cloud-temple.com/nous-rejoindre/"

ZONE_CITIES: dict[str, tuple[str, ...]] = {
    "loperhet": (
        "LOPERHET", "BREST", "PLOUZANE", "GUIPAVAS", "GOUESNOU", "LANDERNEAU",
        "PLOUGASTEL", "RELECQ", "DAOULAS", "DIRINON", "PLABENNEC", "BOHARS",
        "GUILERS", "MILIZAC", "SAINT RENAN", "LOCMARIA", "FINISTERE", "29",
    ),
    "lannion": (
        "LANNION", "PERROS", "PLEUMEUR", "TREBEURDEN", "TREGUIER", "CAVAN",
        "BEGARD", "TONQUEDEC", "PLESTIN", "LOUANNEC", "ROSPEZ", "PLOULEC",
        "COTES D ARMOR", "COTES-D'ARMOR", "22",
    ),
    "rennes": (
        "RENNES", "CESSON", "SEVIGNE", "BRUZ", "SAINT GREGOIRE", "SAINT-GREGOIRE",
        "PACE", "BETTON", "CHANTEPIE", "VERN SUR SEICHE", "VERN-SUR-SEICHE",
        "SAINT JACQUES DE LA LANDE", "SAINT-JACQUES-DE-LA-LANDE", "THORIGNE",
        "FOUILLARD", "CHARTRES DE BRETAGNE", "MORDELLES", "LE RHEU", "VEZIN",
        "NOYAL", "ACIGNE", "CHAVAGNE", "ILLE ET VILAINE", "ILLE-ET-VILAINE", "35",
    ),
    "caen": (
        "CAEN", "COLOMBELLES", "HEROUVILLE", "MONDEVILLE", "IFS", "CARPIQUET",
        "CONTEST", "FLEURY", "CORMELLES", "OUISTREHAM", "BIEVILLE", "GIBERVILLE",
        "BRETTEVILLE", "FALAISE", "BAYEUX", "CALVADOS", "14",
    ),
}

IT_RELEVANCE_RE = re.compile(
    r"(?:"
    r"\b(?:CYBER\w*|PENTEST\w*|SOC|SIEM|DEVSECOPS|SECOPS|RSSI|IAM|GRC|CRYPTOGRAPH\w*|"
    r"INFORMATIQUE\w*|LOGICIEL\w*|SOFTWARE|FULL\s*-?\s*STACK|BACK\s*-?\s*END|FRONT\s*-?\s*END|"
    r"DEVOPS|SRE|SYSADMIN|CLOUD|KUBERNETES|K8S|DOCKER|LINUX|PYTHON|GOLANG|RUST|JAVA|TYPESCRIPT|"
    r"SYMFONY|REACT|ANGULAR|DOTNET|SQL|POSTGRESQL|ANSIBLE|TERRAFORM|GITOPS|EMBEDDED|FIRMWARE|"
    r"TELECOM\w*|TELECOMMUNICATION\w*|5G|VIRTUALISATION|VMWARE|PROXMOX|PARE\s*-?\s*FEU|FIREWALL|"
    r"IA|GENAI|LLMS?|NLP|MLOPS|BIG\s+DATA|MACHINE\s+LEARNING|DEEP\s+LEARNING|"
    r"INTELLIGENCE\s+ARTIFICIELLE|ARTIFICIAL\s+INTELLIGENCE|API\s+REST)\b|"
    r"\bISO\s*27001\b|\bNIS\s*2\b|\bCI\s*/\s*CD\b|\bQA\s+AUTOMATION\b|"
    r"\bDEVELOPP(?:EUR|EUSE)\b|"
    r"\bDEVELOPPEMENT\s+(?:WEB|LOGICIEL|INFORMATIQUE|APPLICATIF|FULL\s*-?\s*STACK|BACK\s*-?\s*END|FRONT\s*-?\s*END|PYTHON|JAVA|RUST)\b|"
    r"\bADMINISTRATEUR\s+(?:SYSTEMES?|RESEAUX?|LINUX|CLOUD|BASES?\s+DE\s+DONNEES?|SECURITE)\b|"
    r"\bINGENIEUR\s+(?:INFORMATIQUE|LOGICIEL|SYSTEMES?|RESEAUX?|CLOUD|CYBER\w*|IA|DATA|DEVOPS|SECURITE\s+INFORMATIQUE|TELECOM\w*)\b|"
    r"\b(?:SECURITY|NETWORK|SYSTEMS?|SOFTWARE|CLOUD)\s+(?:ENGINEER|ANALYST|OPERATIONS|ADMIN\w*|SECURITY)\b|"
    r"\bINFRASTRUCTURE\s+(?:IT|RESEAU\w*|CLOUD|SYSTEME\w*)\b|"
    r"\bRESEAUX?\s+(?:INFORMATIQUE|IP|TELECOM\w*|SECURIS\w*)\b|"
    r"\bSYSTEMES?\s+(?:ET\s+RESEAUX?|D\s*'?INFORMATION|LINUX|CLOUD|DISTRIBUES?|SECURISES?)\b|"
    r"\bDATA\s+(?:SCIENTIST|SCIENCE|ENGINEER|ENGINEERING|ANALYST|IA)\b|"
    r"\bAI\s+(?:ENGINEER|RESEARCH|AGENT|SECURITY|MODEL)\b|"
    r"(?<!\w)C#(?![A-Za-z0-9_])|"
    r"(?<!\w)C\+\+(?!\w)"
    r")"
)

OFFER_EXCLUDE_KEYWORDS = (
    "BOULANGER", "CUISIN", "CHAUFFEUR", "PLOMBIER", "MENUIS", "COIFFEUR",
    "CARISTE", "MAGASINIER", "VENDEUR", "CAISSIER", "MACON", "PEINTRE",
    "ASSISTANTE MATERNELLE", "SOIGNANT", "INFIRMIER", "SERVEUR RESTAURANT",
    "DENTAIRE", "OPTICIEN", "CRECHE", "AUXILIAIRE DE", "RESTAURATION",
    "HOTELLERIE", "EQUIPIER POLYVALENT", "EQUIPER POLYVALENT", "CONSEILLER DE VENTE",
    "PROSPECTION COMMERCIAL", "DEVELOPPEMENT COMMERCIAL", "CONTROLEUR DE GESTION",
    "COMPTABLE", "ASSISTANT ADV", "FROID INDUSTRIEL", "MONTEUR ELECTRICIEN",
    "GENIE CIVIL", "ENROBES", "LEASING AUTOMOBILE", "CHARGE DE COMMUNICATION",
    "CHARPENTE",
    "SERVICE SECURITE", "AGENT DE SECURITE", "GARDIENNAGE", "SURETE", "SSIAP",
    "GESTIONNAIRE DE PAIE", "ASSISTANT RH", "RESSOURCES HUMAINES", "JURISTE",
    "ACHETEUR", "APPROVISIONNEUR", "CONDUCTEUR DE TRAVAUX", "ELECTROMECANICIEN",
    "AGENT IMMOBILIER", "NEGOCIATEUR IMMOBILIER", "COMMUNITY MANAGER",
    "MARKETING DIGITAL", "GRAPHISTE", "BUSINESS DEVELOPER", "CONSEILLER CLIENTELE",
)


def _detect_zone_and_trajet(
    lon: float | None,
    lat: float | None,
    location_text: str,
    zones: dict[str, dict[str, Any]],
) -> tuple[str | None, str | None]:
    if lon is not None and lat is not None:
        for zcode, zdata in zones.items():
            tr = classify_travel_time(lon, lat, zdata["iso20_geojson"], zdata["iso30_geojson"])
            if tr:
                return zcode, tr

    loc_clean = re.sub(r"[^A-Z0-9]+", " ", _norm(location_text)).strip()
    for zcode, kws in ZONE_CITIES.items():
        for kw in kws:
            kw_norm = re.sub(r"[^A-Z0-9]+", " ", _norm(kw)).strip()
            if not kw_norm:
                continue
            if kw_norm.isdigit() and len(kw_norm) == 2:
                matched = bool(
                    re.search(rf"\b{kw_norm}\d{{3}}\b", loc_clean)
                    or re.search(rf"\(\s*{kw_norm}\s*\)", location_text)
                )
            else:
                matched = bool(re.search(rf"\b{re.escape(kw_norm)}\b", loc_clean))
            if matched:
                main_city = bool(
                    re.search(rf"\b{re.escape(kws[0])}\b", loc_clean)
                    or re.search(rf"\b{re.escape(kws[1])}\b", loc_clean)
                )
                return zcode, "<=20min" if main_city else "20-30min"
    return None, None


def _classify_contract(title: str, raw_types: str = "", *, title_only: bool = False) -> str | None:
    alt_keys = ("ALTERNAN", "APPRENTI", "APPRENTISSAGE", "CONTRAT PRO", "PROFESSIONNALISATION", "WORK-STUDY", "WORK STUDY")
    stage_keys = ("STAGE", "STAGIAIRE", "INTERNSHIP", " INTERN ")

    t_title = _norm(title)
    title_alt = any(k in t_title for k in alt_keys)
    title_stage = any(k in t_title for k in stage_keys)
    if title_alt and not title_stage:
        return "alternance"
    if title_stage and not title_alt:
        return "stage"
    if title_alt and title_stage:
        return "alternance"
    if title_only:
        return None

    t_all = _norm(f"{title} {raw_types}")
    if any(k in t_all for k in alt_keys):
        return "alternance"
    if any(k in t_all for k in stage_keys):
        return "stage"
    return None


def _is_relevant_domain(title: str, desc: str) -> bool:
    t = _norm(f"{title} {desc[:900]}")
    if any(bad in t for bad in OFFER_EXCLUDE_KEYWORDS):
        return False
    return bool(IT_RELEVANCE_RE.search(t))


_TRAINING_ORG_OR_FAIR_RE = re.compile(
    r"\b(?:CESI|ISCOD|STUDI|OPENCLASSROOMS|MYDIGITALSCHOOL|YNOV|ESGI|EPITECH|SUPINFO|"
    r"ICADEMIE|DIGITAL\s+COLLEGE|DORANCO|IPSSI|EPSI|NEXA\s+DIGITAL|PIGIER|MBWAY|"
    r"WILD\s+CODE\s+SCHOOL|2I\s+TECH|NEXTADVANCE|AFORP|CFAI|ITII|AFPA|GRETA|"
    r"FORUMS?\s+TALENTS|JOB\s*DATING|SALON\s+DE\s+L\s*EMPLOI|"
    r"CAMPUS\s+(?:CAEN|BREST|LANNION|RENNES|PARIS|NANTES)|"
    r"ECOLE\s+DE\s+COMMERCE|ECOLE\s+DU\s+NUMERIQUE|"
    r"CENTRE\s+DE\s+FORMATION|ORGANISME\s+DE\s+FORMATION)\b"
)


def is_training_org_or_fair(company_name: str | None, title: str | None = None) -> bool:
    """Reject offers posted by schools/CFAs/training centers or job fairs (not real employers)."""
    comp = _norm(company_name)
    if comp and _TRAINING_ORG_OR_FAIR_RE.search(comp):
        return True
    t = _norm(title)
    if t and re.search(r"\b(?:FORUMS?\s+TALENTS|JOB\s*DATING|SALON\s+DE\s+L\s*EMPLOI)\b", t):
        return True
    return False


STAGE_MIN_WEEKS_FLOOR = 10
STAGE_MAX_WEEKS_CAP = 12
STAGE_END_MAX_DATE = date(2027, 8, 20)


def apply_runtime_settings(cfg: dict[str, Any]) -> None:
    """Apply UI-editable stage window (table `reglages`) to the collector filters."""
    global STAGE_MIN_WEEKS_FLOOR, STAGE_MAX_WEEKS_CAP, STAGE_END_MAX_DATE
    STAGE_MIN_WEEKS_FLOOR = int(cfg.get("stage_duree_min", STAGE_MIN_WEEKS_FLOOR))
    STAGE_MAX_WEEKS_CAP = int(cfg.get("stage_duree_max", STAGE_MAX_WEEKS_CAP))
    if cfg.get("stage_fin_max"):
        STAGE_END_MAX_DATE = date.fromisoformat(str(cfg["stage_fin_max"]))

def is_stage_timing_acceptable(
    dmin: int | None,
    dmax: int | None,
    start_dt: date | None,
    end_dt: date | None,
) -> bool:
    """Reject stages > 12 weeks or ending after mid-August (rentree cutoff)."""
    if dmin is not None and dmin > STAGE_MAX_WEEKS_CAP:
        return False
    if end_dt is not None and end_dt > STAGE_END_MAX_DATE:
        return False
    if start_dt is not None:
        implied_end = start_dt + timedelta(weeks=dmin or STAGE_MIN_WEEKS_FLOOR)
        if implied_end > STAGE_END_MAX_DATE:
            return False
    return True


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
                cnorm = _norm(cand["nom"])
                if first_tok in cnorm:
                    return cand["id"], cand["description"], cand["trajet_tranche"]
    return None, None, None


_DEDUP_COMPANY_ALIASES: tuple[tuple[str, str], ...] = (
    ("THALES", "THALES"),
    ("SOPRA STERIA", "SOPRA STERIA"),
    ("SOPRA", "SOPRA STERIA"),
    ("NAVAL GROUP", "NAVAL GROUP"),
    ("ORANGE", "ORANGE"),
    ("CAPGEMINI", "CAPGEMINI"),
    ("CREDIT MUTUEL ARKEA", "ARKEA"),
    ("ARKEA", "ARKEA"),
    ("NOKIA", "NOKIA"),
    ("OVH", "OVHCLOUD"),
    ("CLOUD TEMPLE", "CLOUD TEMPLE"),
    ("CEA", "CEA"),
    ("CGI", "CGI"),
    ("SII", "SII"),
    ("EXAIL", "EXAIL"),
)


def _norm_company_dedup(name: str | None) -> str:
    n = _norm(name).strip()
    for kw, canon in _DEDUP_COMPANY_ALIASES:
        if re.search(rf"(?<![A-Z0-9]){re.escape(kw)}(?![A-Z0-9])", n):
            return canon
    n = re.sub(r"\b(?:SAS|SA|SARL|SNC|GIE|FRANCE)\b", " ", n)
    n = re.sub(r"[^A-Z0-9]+", " ", n)
    return " ".join(n.split())


def _norm_dedup_title(title: str | None) -> str:
    t = _norm(title)
    t = re.sub(
        r"\b(?:STAGE|STAGIAIRE|INTERNSHIP|INTERN|ALTERNANCE|ALTERNANT(?:E)?|"
        r"APPRENTISSAGE|APPRENTI(?:E)?|CONTRAT\s+PRO(?:FESSIONNALISATION)?|"
        r"H\s*/\s*F|F\s*/\s*H|M\s*/\s*F|H\s+F|F\s+H)\b",
        " ",
        t,
    )
    t = re.sub(r"[^A-Z0-9]+", " ", t)
    return " ".join(t.split())


def compute_dedup_hash(entreprise_nom: str | None, titre: str | None, type_contrat: str | None, zone: str | None) -> str:
    """Compute cross-source canonical deduplication hash for an offer."""
    dedup_raw = f"{_norm_company_dedup(entreprise_nom)}|{_norm_dedup_title(titre)}|{(type_contrat or '').strip().lower()}|{(zone or '').strip().lower()}"
    return hashlib.sha256(dedup_raw.encode("utf-8")).hexdigest()


def _upsert_offer(cur, item: dict[str, Any]) -> bool | None:
    if is_training_org_or_fair(item.get("entreprise_nom"), item.get("titre")):
        return None

    item["dedup_hash"] = compute_dedup_hash(
        item["entreprise_nom"], item["titre"], item.get("type_contrat"), item["zone"]
    )

    if item.get("type_contrat") == "stage":
        if item.get("zone") == "caen":
            return None
        dmin, dmax, start_dt, end_dt = extract_stage_timing(
            item["titre"],
            item.get("description"),
            item.get("date_publication"),
        )
        if not is_stage_timing_acceptable(dmin, dmax, start_dt, end_dt):
            return None
        item["duree_semaines_min"] = dmin
        item["duree_semaines_max"] = dmax
        item["date_debut_stage"] = start_dt
        item["date_fin_stage"] = end_dt
    else:
        item["duree_semaines_min"] = None
        item["duree_semaines_max"] = None
        item["date_debut_stage"] = None
        item["date_fin_stage"] = None

    ent_id, ent_desc, ent_trajet = _match_company(cur, item.pop("siret", None), item["entreprise_nom"])
    item["entreprise_id"] = ent_id
    if not item.get("entreprise_resume") and ent_desc:
        item["entreprise_resume"] = ent_desc
    if not item.get("trajet_tranche") and ent_trajet:
        item["trajet_tranche"] = ent_trajet

    cur.execute(
        """
        SELECT id, source, description
        FROM offres
        WHERE dedup_hash = %s
          AND (source != %s OR external_id != %s)
        ORDER BY CASE WHEN source != 'adzuna' THEN 0 ELSE 1 END, id ASC
        LIMIT 1
        """,
        (item["dedup_hash"], item["source"], item["external_id"]),
    )
    dup = cur.fetchone()
    if dup:
        prefer_new = (
            dup["source"] == "adzuna"
            and item["source"] != "adzuna"
            and len(item.get("description") or "") > len(dup.get("description") or "")
        )
        extra_sql = (
            "url_directe = %(url_directe)s, description = %(description)s,"
            if prefer_new
            else "description = COALESCE(NULLIF(description, ''), %(description)s),"
        )
        alt = {"source": item["source"], "url": item.get("url_directe")}
        cur.execute(
            f"""
            UPDATE offres SET
                urls_alternatives = CASE
                    WHEN %(alt_url)s IS NULL OR url_directe = %(alt_url)s
                         OR urls_alternatives @> %(alt_json)s::jsonb THEN urls_alternatives
                    ELSE urls_alternatives || %(alt_json)s::jsonb END,
                entreprise_id = COALESCE(entreprise_id, %(entreprise_id)s),
                entreprise_resume = COALESCE(NULLIF(entreprise_resume, ''), %(entreprise_resume)s),
                duree_semaines_min = COALESCE(duree_semaines_min, %(duree_semaines_min)s),
                duree_semaines_max = COALESCE(duree_semaines_max, %(duree_semaines_max)s),
                date_debut_stage = COALESCE(date_debut_stage, %(date_debut_stage)s),
                date_fin_stage = COALESCE(date_fin_stage, %(date_fin_stage)s),
                trajet_tranche = COALESCE(trajet_tranche, %(trajet_tranche)s),
                {extra_sql}
                updated_at = NOW()
            WHERE id = %(dup_id)s
            """,
            {**item, "dup_id": dup["id"], "alt_url": alt["url"], "alt_json": json.dumps([alt])},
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
            dedup_hash = EXCLUDED.dedup_hash,
            entreprise_id = COALESCE(offres.entreprise_id, EXCLUDED.entreprise_id),
            entreprise_resume = COALESCE(NULLIF(offres.entreprise_resume, ''), EXCLUDED.entreprise_resume),
            duree_semaines_min = COALESCE(offres.duree_semaines_min, EXCLUDED.duree_semaines_min),
            duree_semaines_max = COALESCE(offres.duree_semaines_max, EXCLUDED.duree_semaines_max),
            date_debut_stage = COALESCE(offres.date_debut_stage, EXCLUDED.date_debut_stage),
            date_fin_stage = COALESCE(offres.date_fin_stage, EXCLUDED.date_fin_stage),
            trajet_tranche = COALESCE(offres.trajet_tranche, EXCLUDED.trajet_tranche),
            url_directe = EXCLUDED.url_directe,
            description = CASE WHEN length(COALESCE(EXCLUDED.description, '')) > length(COALESCE(offres.description, '')) THEN EXCLUDED.description ELSE offres.description END,
            updated_at = NOW()
        RETURNING (xmax = 0) AS inserted
        """,
        item,
    )
    row = cur.fetchone()
    return bool(row and row["inserted"])


def _collect_lba(client: httpx.Client, zones: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    token = os.environ.get("LBA_API_TOKEN", "").strip()
    if not token:
        return []
    out: list[dict[str, Any]] = []
    for zcode, cfg in ZONES.items():
        params = {
            "latitude": cfg["lat"],
            "longitude": cfg["lon"],
            "radius": 35,
            "romes": "M1805,M1802,M1801,M1803,M1804,M1806,M1810,M1811,I1401,H1206",
            "caller": "homelab_career_radar",
        }
        resp = client.get(
            LBA_SEARCH_URL,
            params=params,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
        resp.raise_for_status()
        for job in resp.json().get("jobs") or []:
            ident = job.get("identifier") or {}
            wp = job.get("workplace") or {}
            apply = job.get("apply") or {}
            contract = job.get("contract") or {}
            offer = job.get("offer") or {}
            loc = wp.get("location") or {}
            coords = (loc.get("geopoint") or {}).get("coordinates") or []
            lon = float(coords[0]) if len(coords) == 2 else None
            lat = float(coords[1]) if len(coords) == 2 else None
            addr = loc.get("address") or ""

            matched_zone, trajet = _detect_zone_and_trajet(lon, lat, addr, zones)
            if not matched_zone:
                continue

            titre = (offer.get("title") or "").strip()
            desc = (offer.get("description") or "").strip()
            if not titre or not _is_relevant_domain(titre, desc):
                continue

            url = (apply.get("url") or "").strip()
            if not url:
                continue

            ext_id = str(ident.get("id") or ident.get("partner_job_id") or hashlib.md5(url.encode()).hexdigest())
            ctypes = " ".join(contract.get("type") or [])
            tcontrat = _classify_contract(titre, ctypes) or "alternance"
            emp_name = (wp.get("brand") or wp.get("legal_name") or wp.get("name") or "Entreprise").strip()
            pub_info = offer.get("publication") or {}

            out.append({
                "source": f"lba:{ident.get('partner_label') or 'lba'}"[:40],
                "external_id": ext_id,
                "siret": wp.get("siret"),
                "entreprise_nom": emp_name,
                "entreprise_resume": (wp.get("description") or "").strip() or None,
                "titre": titre,
                "type_contrat": tcontrat,
                "zone": matched_zone,
                "ville": addr,
                "trajet_tranche": trajet,
                "url_directe": url,
                "description": desc,
                "date_publication": _parse_date(pub_info.get("creation")),
            })
    return out


def _fetch_thales_job_description(client: httpx.Client, detail_url: str, fallback: str) -> str:
    try:
        time.sleep(0.35)
        dr = _request_with_retry(
            client,
            "GET",
            detail_url,
            retries=2,
            backoff_base=2.0,
            headers={"User-Agent": _BROWSER_UA, "Accept": "text/html,application/xhtml+xml"},
        )
        if dr.status_code == 200:
            m = re.search(r'<script type="application/ld\+json">\s*(\{.*?\})\s*</script>', dr.text, re.S)
            if m:
                ld = json.loads(m.group(1))
                raw_desc = ld.get("description")
                if raw_desc:
                    cleaned = _clean_html(html.unescape(str(raw_desc)))
                    if cleaned:
                        return cleaned
    except Exception:
        pass
    return fallback


def _collect_thales(
    client: httpx.Client,
    zones: dict[str, dict[str, Any]],
    known_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    headers = {"User-Agent": _BROWSER_UA, "Accept": "text/html,application/xhtml+xml"}
    queries: list[tuple[str, tuple[str, ...]]] = [
        ("stage Brest", ("0", "10")),
        ("alternance Brest", ("0",)),
        ("stage Lannion", ("0",)),
        ("alternance Lannion", ("0",)),
        ("alternance Caen", ("0",)),
    ]

    for kw, offsets in queries:
        for offset in offsets:
            time.sleep(0.45)
            params: dict[str, str] = {"keywords": kw}
            if offset != "0":
                params["from"] = offset
                params["s"] = "1"
            resp = _request_with_retry(client, "GET", THALES_SEARCH_URL, headers=headers, params=params)
            if resp.status_code != 200:
                break
            idx = resp.text.find('"eagerLoadRefineSearch":')
            if idx == -1:
                break
            try:
                obj, _ = json.JSONDecoder().raw_decode(resp.text, idx + len('"eagerLoadRefineSearch":'))
            except json.JSONDecodeError:
                break
            jobs = (obj.get("data") or {}).get("jobs") or []
            if not jobs:
                break

            new_on_page = 0
            for j in jobs:
                seq = str(j.get("jobSeqNo") or j.get("jobId") or "").strip()
                title = (j.get("title") or "").strip()
                if not seq or seq in seen_ids or not title:
                    continue
                new_on_page += 1
                tcontrat = _classify_contract(title, str(j.get("type") or ""))
                if not tcontrat:
                    continue
                try:
                    lat = float(j["latitude"]) if j.get("latitude") not in (None, "") else None
                    lon = float(j["longitude"]) if j.get("longitude") not in (None, "") else None
                except (TypeError, ValueError):
                    lat = lon = None
                city = (j.get("city") or "").strip()
                loc = (j.get("location") or j.get("cityStateCountry") or "").strip()
                zcode, trajet = _detect_zone_and_trajet(lon, lat, f"{city} {loc} {title}", zones)
                if not zcode:
                    continue

                teaser = _clean_html(j.get("descriptionTeaser") or "")
                skills = str(j.get("ml_skills") or "")
                detail_url = f"{THALES_JOB_BASE_URL}{seq}"
                is_known = bool(known_ids and seq in known_ids)
                desc = "" if is_known else _fetch_thales_job_description(client, detail_url, teaser)
                if not is_known and not _is_relevant_domain(title, f"{desc} {skills}"):
                    continue

                seen_ids.add(seq)
                out.append({
                    "source": "thales_workday",
                    "external_id": seq,
                    "siret": None,
                    "entreprise_nom": "Thales",
                    "entreprise_resume": None,
                    "titre": title,
                    "type_contrat": tcontrat,
                    "zone": zcode,
                    "ville": city or loc or "Brest",
                    "trajet_tranche": trajet,
                    "url_directe": detail_url,
                    "description": desc,
                    "date_publication": _parse_date(j.get("postedDate")),
                })
            if new_on_page == 0:
                break
    return out


def _collect_sopra(
    client: httpx.Client,
    zones: dict[str, dict[str, Any]],
    known_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    state: dict[str, tuple[str, str | None, str | None]] = {}

    def keep(p: smartrecruiters_src.SmartRecruitersPosting) -> bool:
        tcontrat = _classify_contract(p.title, p.raw_types)
        if not tcontrat:
            return False
        zcode, trajet = _detect_zone_and_trajet(p.lon, p.lat, f"{p.city} {p.full_location}", zones)
        if not zcode:
            return False
        state[p.id] = (tcontrat, zcode, trajet)
        return True

    out: list[dict[str, Any]] = []
    for p in smartrecruiters_src.iter_postings(
        client, "SopraSteria1", ("Brest", "Guipavas", "Lannion", "Caen"),
        keep=keep, fetch_detail=lambda p: not (known_ids and p.id in known_ids),
    ):
        is_known = bool(known_ids and p.id in known_ids)
        desc = p.description
        if not is_known and not _is_relevant_domain(p.title, desc):
            continue
        tcontrat, zcode, trajet = state[p.id]
        out.append({
            "source": "sopra_smartrecruiters",
            "external_id": p.id,
            "siret": None,
            "entreprise_nom": "Sopra Steria",
            "entreprise_resume": None,
            "titre": p.title,
            "type_contrat": tcontrat,
            "zone": zcode,
            "ville": p.city or p.query,
            "trajet_tranche": trajet,
            "url_directe": p.url,
            "description": desc,
            "date_publication": p.date_publication,
        })
    return out


def _collect_nokia(client: httpx.Client, zones: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for query in ("Lannion", "Brest", "Caen"):
        finder = f"findReqs;siteNumber=CX_1,keyword={query},limit=25"
        resp = client.get(
            NOKIA_JOBS_URL,
            params={"onlyData": "true", "expand": "requisitionList.secondaryLocations", "finder": finder},
        )
        resp.raise_for_status()
        reqs = (resp.json().get("items") or [{}])[0].get("requisitionList") or []
        for req in reqs:
            jid = str(req.get("Id") or "")
            title = (req.get("Title") or "").strip()
            if not jid or jid in seen_ids or not title:
                continue
            tcontrat = _classify_contract(title, str(req.get("ContractType") or ""))
            if not tcontrat:
                continue
            loc_str = f"{req.get('PrimaryLocation') or ''} {req.get('PrimaryLocationCountry') or ''} {title}"
            zcode, trajet = _detect_zone_and_trajet(None, None, loc_str, zones)
            if not zcode:
                continue
            desc = _clean_html(req.get("ShortDescriptionStr") or "")
            if not _is_relevant_domain(title, desc):
                continue
            seen_ids.add(jid)
            out.append({
                "source": "nokia_hcm",
                "external_id": jid,
                "siret": None,
                "entreprise_nom": "Nokia",
                "entreprise_resume": None,
                "titre": title,
                "type_contrat": tcontrat,
                "zone": zcode,
                "ville": req.get("PrimaryLocation") or query,
                "trajet_tranche": trajet,
                "url_directe": f"https://fa-evmr-saasfaprod1.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/{jid}",
                "description": desc,
                "date_publication": _parse_date(req.get("PostedDate")),
            })
    return out


def _parse_rss_pubdate(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return parsedate_to_datetime(raw.strip()).date()
    except (TypeError, ValueError):
        return _parse_date(raw)


def _strip_scripts_and_clean(raw_html: str) -> str:
    cleaned = re.sub(r"<(script|style|noscript)\b[^>]*>.*?</\1>", " ", raw_html, flags=re.I | re.S)
    return _clean_html(cleaned)


def _collect_talentsoft_rss(
    client: httpx.Client,
    zones: dict[str, dict[str, Any]],
    *,
    url: str,
    source: str,
    company_name: str,
    default_city: str,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    resp = _request_with_retry(
        client,
        "GET",
        url,
        headers={"Accept": "application/rss+xml, application/xml, text/xml", "User-Agent": _BROWSER_UA},
    )
    resp.raise_for_status()
    root = ET.fromstring(resp.text)
    known_cities = ("BREST", "RELECQ", "LOPERHET", "GUIPAVAS", "PLOUZANE", "LANNION", "CAEN", "LANDERNEAU", "CHERBOURG")
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        desc = _clean_html(item.findtext("description") or "")
        cats = [c.text.strip() for c in item.findall("category") if c.text]
        cat_txt = " ".join(cats)
        if not title or not link:
            continue
        tcontrat = _classify_contract(title, cat_txt)
        if not tcontrat:
            continue
        zcode, trajet = _detect_zone_and_trajet(None, None, f"{title} {cat_txt} {desc[:600]}", zones)
        if not zcode:
            continue
        if not _is_relevant_domain(title, f"{cat_txt} {desc}"):
            continue
        ext_id = hashlib.md5(link.encode("utf-8")).hexdigest()
        city = next(
            (c for c in cats if any(k in _norm(c) for k in known_cities)),
            default_city,
        )
        out.append({
            "source": source,
            "external_id": ext_id,
            "siret": None,
            "entreprise_nom": company_name,
            "entreprise_resume": None,
            "titre": title,
            "type_contrat": tcontrat,
            "zone": zcode,
            "ville": city,
            "trajet_tranche": trajet,
            "url_directe": link,
            "description": desc,
            "date_publication": _parse_rss_pubdate(item.findtext("pubDate")),
        })
    return out


def _collect_orange(client: httpx.Client, zones: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    headers = {"User-Agent": _BROWSER_UA, "Accept": "text/html,application/xhtml+xml"}
    queries = [("alternance", ("0", "10")), ("stage", ("0", "10", "20", "30", "40", "50"))]

    for kw, offsets in queries:
        for offset in offsets:
            time.sleep(0.45)
            params: dict[str, str] = {"keywords": kw}
            if offset != "0":
                params["from"] = offset
                params["s"] = "1"
            resp = _request_with_retry(client, "GET", ORANGE_SEARCH_URL, headers=headers, params=params)
            if resp.status_code != 200:
                break
            idx = resp.text.find('"eagerLoadRefineSearch":')
            if idx == -1:
                break
            try:
                obj, _ = json.JSONDecoder().raw_decode(resp.text, idx + len('"eagerLoadRefineSearch":'))
            except json.JSONDecodeError:
                break
            jobs = (obj.get("data") or {}).get("jobs") or []
            if not jobs:
                break

            new_on_page = 0
            for j in jobs:
                seq = str(j.get("jobSeqNo") or j.get("jobId") or "").strip()
                title = (j.get("title") or "").strip()
                if not seq or seq in seen_ids or not title:
                    continue
                new_on_page += 1
                ctype = str(j.get("contractType") or j.get("type") or "")
                tcontrat = _classify_contract(title, ctype)
                if not tcontrat:
                    continue
                try:
                    lat = float(j["latitude"]) if j.get("latitude") not in (None, "") else None
                    lon = float(j["longitude"]) if j.get("longitude") not in (None, "") else None
                except (TypeError, ValueError):
                    lat = lon = None
                city = (j.get("city") or "").strip()
                addr = (j.get("address") or j.get("location") or "").strip()
                zcode, trajet = _detect_zone_and_trajet(lon, lat, f"{city} {addr}", zones)
                if not zcode:
                    continue
                desc = _clean_html(j.get("descriptionTeaser") or "")
                skills = str(j.get("ml_skills") or "")
                if not _is_relevant_domain(title, f"{desc} {skills}"):
                    continue
                seen_ids.add(seq)
                apply_url = str(j.get("applyUrl") or "").strip()
                if not apply_url.startswith("http"):
                    apply_url = f"https://orange.jobs/fr/fr/job/{seq}"
                out.append({
                    "source": "orange_jobs",
                    "external_id": seq,
                    "siret": None,
                    "entreprise_nom": (j.get("company") or "Orange").strip(),
                    "entreprise_resume": None,
                    "titre": title,
                    "type_contrat": tcontrat,
                    "zone": zcode,
                    "ville": city or addr or "Zone cible",
                    "trajet_tranche": trajet,
                    "url_directe": apply_url,
                    "description": desc,
                    "date_publication": _parse_date(j.get("postedDate")),
                })
            if new_on_page == 0:
                break
    return out


def _collect_capgemini(client: httpx.Client, zones: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    page_size = 50
    for city in ("Brest", "Lannion", "Rennes", "Caen"):
        for page in range(1, 4):
            resp = _request_with_retry(
                client,
                "GET",
                CAPGEMINI_JOBS_URL,
                params={"country_code": "fr-fr", "size": page_size, "page": page, "search": city},
            )
            resp.raise_for_status()
            jobs = resp.json().get("data") or []
            for j in jobs:
                item = _capgemini_item(j, city, zones, seen_ids)
                if item:
                    out.append(item)
            if len(jobs) < page_size:
                break
    return out


def _capgemini_item(
    j: dict[str, Any],
    city: str,
    zones: dict[str, dict[str, Any]],
    seen_ids: set[str],
) -> dict[str, Any] | None:
    jid = str(j.get("id") or "").strip()
    title = (j.get("title") or "").strip()
    if not jid or jid in seen_ids or not title:
        return None
    ctype = str(j.get("contract_type") or "")
    tcontrat = _classify_contract(title, ctype)
    if not tcontrat:
        return None
    loc_str = f"{j.get('location') or ''} {city}"
    zcode, trajet = _detect_zone_and_trajet(None, None, loc_str, zones)
    if not zcode:
        return None
    desc = (j.get("description_stripped") or "").strip() or _clean_html(j.get("description") or "")
    if not _is_relevant_domain(title, desc):
        return None
    seen_ids.add(jid)
    url = (j.get("apply_job_url") or "https://www.capgemini.com/fr-fr/carrieres/").strip()
    return {
        "source": "capgemini_api",
        "external_id": jid,
        "siret": None,
        "entreprise_nom": (j.get("brand") or "Capgemini").strip(),
        "entreprise_resume": None,
        "titre": title,
        "type_contrat": tcontrat,
        "zone": zcode,
        "ville": (j.get("location") or city).strip(),
        "trajet_tranche": trajet,
        "url_directe": url,
        "description": desc,
        "date_publication": _parse_date(j.get("indexed_at")),
    }


def _collect_ovhcloud(
    client: httpx.Client,
    zones: dict[str, dict[str, Any]],
    known_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    headers = {"User-Agent": _BROWSER_UA, "Accept": "text/html,application/xhtml+xml"}

    zone_default_city = {"loperhet": "Brest", "lannion": "Lannion", "rennes": "Rennes", "caen": "Caen"}
    for q in ("stage", "alternance"):
        resp = _request_with_retry(
            client,
            "GET",
            OVH_SEARCH_URL,
            headers=headers,
            params={"createNewAlert": "false", "q": q, "locationsearch": "France"},
        )
        if resp.status_code != 200:
            continue
        for path in dict.fromkeys(re.findall(r'href="(/job/[^"]+)"', resp.text)):
            clean_path = html.unescape(path)
            if clean_path in seen_paths or (known_ids and clean_path in known_ids):
                continue
            slug_no_id = re.sub(r"/\d+/?$", "", urllib.parse.unquote(clean_path))
            slug_txt = re.sub(r"[^A-Za-z0-9]+", " ", slug_no_id).strip()
            zcode, trajet = _detect_zone_and_trajet(None, None, slug_txt, zones)
            if not zcode:
                continue
            full_url = f"https://careers.ovhcloud.com{clean_path}"
            detail_html = ""
            try:
                dr = _request_with_retry(client, "GET", full_url, headers=headers)
                if dr.status_code == 200:
                    detail_html = dr.text
            except Exception:
                pass
            m_title = re.search(r"<h1[^>]*>(.*?)</h1>", detail_html, re.S | re.I) or re.search(
                r"<title>(.*?)</title>", detail_html, re.S | re.I
            )
            title = _clean_html(m_title.group(1)) if m_title else slug_txt
            tcontrat = _classify_contract(title, slug_txt)
            if not tcontrat:
                continue
            desc = _strip_scripts_and_clean(detail_html)[:3000] if detail_html else slug_txt
            if not _is_relevant_domain(title, desc):
                continue
            slug_parts = slug_no_id.strip("/").split("/")
            city_guess = slug_parts[1].split("-")[0].title() if len(slug_parts) >= 2 and slug_parts[1] else ""
            seen_paths.add(clean_path)
            out.append({
                "source": "ovhcloud_careers",
                "external_id": clean_path,
                "siret": None,
                "entreprise_nom": "OVHcloud",
                "entreprise_resume": None,
                "titre": title[:280],
                "type_contrat": tcontrat,
                "zone": zcode,
                "ville": city_guess or zone_default_city.get(zcode, zcode),
                "trajet_tranche": trajet,
                "url_directe": full_url,
                "description": desc,
                "date_publication": None,
            })
    return out


def _collect_cloud_temple(
    client: httpx.Client,
    zones: dict[str, dict[str, Any]],
    known_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    headers = {"User-Agent": _BROWSER_UA, "Accept": "text/html,application/xhtml+xml"}
    resp = _request_with_retry(client, "GET", CLOUD_TEMPLE_CAREERS_URL, headers=headers)
    resp.raise_for_status()
    links = list(dict.fromkeys(re.findall(r'https://jobs\.world\.luccasoftware\.com/cloud-temple/[^\s"\'<>]+', resp.text)))

    for url in links:
        slug = url.rsplit("/", 1)[-1]
        if "candidatures-spontanees" in slug or url in (known_ids or set()):
            continue
        slug_txt = slug.replace("-", " ")
        tcontrat = _classify_contract(slug_txt)
        if not tcontrat:
            continue
        dr = _request_with_retry(client, "GET", url, headers=headers)
        if dr.status_code != 200:
            continue
        m_title = re.search(r"<title>(.*?)</title>", dr.text, re.S | re.I)
        title = _clean_html(m_title.group(1)) if m_title else slug_txt
        body_txt = _strip_scripts_and_clean(dr.text)[:3000]
        zcode, trajet = _detect_zone_and_trajet(None, None, f"{title} {slug_txt} {body_txt[:600]}", zones)
        if not zcode or not _is_relevant_domain(title, body_txt):
            continue
        out.append({
            "source": "cloud_temple_lucca",
            "external_id": url,
            "siret": None,
            "entreprise_nom": "Cloud Temple",
            "entreprise_resume": None,
            "titre": title[:280],
            "type_contrat": tcontrat,
            "zone": zcode,
            "ville": "Caen",
            "trajet_tranche": trajet,
            "url_directe": url,
            "description": body_txt,
            "date_publication": None,
        })
    return out


def _collect_adzuna(client: httpx.Client, zones: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    city_map = {"loperhet": "Brest", "lannion": "Lannion", "rennes": "Rennes", "caen": "Caen"}
    what_or = (
        "cybersecurite cyber securite informatique linux cloud devops python "
        "data ia reseaux systemes developpeur logiciel software engineer infrastructure telecom"
    )
    queries = [
        {"what": contract_kw, "what_or": what_or, "where": city, "distance": 35, "_zone": zcode}
        for zcode, city in city_map.items()
        for contract_kw in ("stage", "alternance", "apprentissage")
    ]
    out: list[dict[str, Any]] = []
    for r in adzuna_src.iter_postings(client, ({k: v for k, v in q.items() if k != "_zone"} for q in queries),
                                      pages=2, max_days_old=45, pause=2.5, retries=4, backoff_base=3.0):
        tcontrat = _classify_contract(r.title, title_only=True)
        if not tcontrat or not _is_relevant_domain(r.title, r.description):
            continue
        if r.lat is not None and r.lon is not None:
            mz, trajet = _detect_zone_and_trajet(r.lon, r.lat, r.location, zones)
            if not mz:
                continue
        else:
            mz, trajet = _detect_zone_and_trajet(None, None, r.location, zones)
            if not mz:
                zcode = next((z for z, c in city_map.items() if c == r.query.get("where")), None)
                if not zcode:
                    continue
                mz, trajet = zcode, "20-30min"
        out.append({
            "source": "adzuna",
            "external_id": r.id,
            "siret": None,
            "entreprise_nom": r.company,
            "entreprise_resume": None,
            "titre": r.title,
            "type_contrat": tcontrat,
            "zone": mz,
            "ville": r.location,
            "trajet_tranche": trajet,
            "url_directe": r.url,
            "description": r.description,
            "date_publication": r.date_publication,
        })
    return out


def _load_known_ids_with_desc(cur, source: str) -> set[str]:
    cur.execute(
        "SELECT external_id FROM offres WHERE source = %s AND LENGTH(COALESCE(description, '')) > 100",
        (source,),
    )
    return {r["external_id"] for r in cur.fetchall()}


def collect_all_offers(cur) -> dict[str, Any]:
    """Run all configured offer collectors and upsert normalized rows into `offres`."""
    zones = ensure_zones_isochrones(cur, force_refresh=False)
    known_thales = _load_known_ids_with_desc(cur, "thales_workday")
    known_sopra = _load_known_ids_with_desc(cur, "sopra_smartrecruiters")
    known_ovh = _load_known_ids_with_desc(cur, "ovhcloud_careers")
    known_ct = _load_known_ids_with_desc(cur, "cloud_temple_lucca")

    collectors = [
        ("lba", _collect_lba),
        ("thales_workday", lambda c, z: _collect_thales(c, z, known_thales)),
        (
            "naval_group_rss",
            lambda c, z: _collect_talentsoft_rss(
                c, z, url=NAVAL_GROUP_RSS_URL, source="naval_group_rss",
                company_name="Naval Group", default_city="Brest",
            ),
        ),
        ("orange_jobs", _collect_orange),
        ("ovhcloud_careers", lambda c, z: _collect_ovhcloud(c, z, known_ovh)),
        ("cloud_temple_lucca", lambda c, z: _collect_cloud_temple(c, z, known_ct)),
        ("capgemini_api", _collect_capgemini),
        (
            "cea_rss",
            lambda c, z: _collect_talentsoft_rss(
                c, z, url=CEA_RSS_URL, source="cea_rss",
                company_name="CEA", default_city="Caen",
            ),
        ),
        ("sopra_smartrecruiters", lambda c, z: _collect_sopra(c, z, known_sopra)),
        ("nokia_hcm", _collect_nokia),
        (
            "arkea_rss",
            lambda c, z: _collect_talentsoft_rss(
                c, z, url=ARKEA_RSS_URL, source="arkea_rss",
                company_name="Crédit Mutuel Arkéa", default_city="Brest / Relecq-Kerhuon",
            ),
        ),
        ("adzuna", _collect_adzuna),
    ]

    summary: dict[str, Any] = {"sources": {}, "total_fetched": 0, "total_inserted": 0, "total_upserted": 0}
    with httpx.Client(timeout=25.0, follow_redirects=True, headers={"User-Agent": "Homelab-Career-Radar/1.0"}) as client:
        for name, fn in collectors:
            try:
                items = fn(client, zones)
                inserted = 0
                upserted = 0
                skipped_timing = 0
                for item in items:
                    res = _upsert_offer(cur, item)
                    if res is None:
                        skipped_timing += 1
                    else:
                        upserted += 1
                        if res:
                            inserted += 1
                summary["sources"][name] = {
                    "fetched": len(items),
                    "inserted": inserted,
                    "skipped_stage_timing": skipped_timing,
                }
                summary["total_fetched"] += len(items)
                summary["total_inserted"] += inserted
                summary["total_upserted"] += upserted
            except Exception as exc:
                safe_err = _sanitize_error(exc)
                logger.warning("Collector %s failed: %s", name, safe_err)
                summary["sources"][name] = {"error": safe_err}

    return summary

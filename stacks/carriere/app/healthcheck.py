"""Read-only API, connector, IMAP, and database health watchdog for Career Radar."""
from __future__ import annotations

import imaplib
import os
import time
from typing import Any, Callable
import xml.etree.ElementTree as ET

import httpx

from .mail_ingest import _imap_config, _imap_ssl_context
from .offers_collect import (
    _BROWSER_UA,
    _sanitize_error,
    ARKEA_RSS_URL,
    CAPGEMINI_JOBS_URL,
    CEA_RSS_URL,
    CLOUD_TEMPLE_CAREERS_URL,
    LBA_SEARCH_URL,
    NAVAL_GROUP_RSS_URL,
    NOKIA_JOBS_URL,
    ORANGE_SEARCH_URL,
    OVH_SEARCH_URL,
    SOPRA_JOBS_URL,
    THALES_SEARCH_URL,
)


def _timed_check(
    check_id: str,
    label: str,
    category: str,
    fn: Callable[[], tuple[bool, int | None, str]],
) -> dict[str, Any]:
    """Run one health probe catching exceptions and sanitizing secrets."""
    t0 = time.monotonic()
    try:
        ok, status_code, detail = fn()
    except Exception as exc:
        ok = False
        status_code = getattr(getattr(exc, "response", None), "status_code", None)
        detail = _sanitize_error(exc)
    return {
        "id": check_id,
        "label": label,
        "category": category,
        "ok": bool(ok),
        "status_code": status_code,
        "latency_ms": int((time.monotonic() - t0) * 1000),
        "detail": str(detail)[:180],
    }


def _check_rss(client: httpx.Client, url: str) -> tuple[bool, int | None, str]:
    r = client.get(url, headers={"Accept": "application/rss+xml, application/xml, text/xml"})
    if r.status_code != 200:
        return False, r.status_code, f"HTTP {r.status_code}"
    root = ET.fromstring(r.text)
    items = root.findall(".//item")
    return True, r.status_code, f"RSS OK ({len(items)} items)"


def _check_imap_mailbox(mailbox: str) -> tuple[bool, int | None, str]:
    cfg = _imap_config(mailbox)
    if not cfg:
        return False, None, f"Identifiants IMAP {mailbox.upper()} absents"
    mb = cfg["mailbox"]
    conn: imaplib.IMAP4_SSL | None = None
    try:
        conn = imaplib.IMAP4_SSL(
            cfg["host"],
            cfg["port"],
            ssl_context=_imap_ssl_context(mb),
            timeout=15,
        )
        conn.login(cfg["user"], cfg["password"])
        typ, _ = conn.select("INBOX", readonly=True)
        if typ != "OK":
            return False, None, f"SELECT INBOX -> {typ}"
        if mb == "enssat":
            from_filter = cfg.get("from_filter") or "jobteaser.com"
            st, data = conn.uid("search", None, "FROM", f'"{from_filter}"')
            if st != "OK":
                return False, None, f"UID SEARCH -> {st}"
            cnt = len(data[0].split()) if data and data[0] else 0
            return True, None, f"IMAPS OK ({cnt} msg {from_filter})"
        st, _ = conn.uid("search", None, "UNSEEN")
        if st != "OK":
            return False, None, f"UID SEARCH -> {st}"
        return True, None, "IMAPS OK"
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass


def _collect_db_stats(cur) -> dict[str, Any]:
    cur.execute("SELECT COUNT(*)::int AS cnt FROM offres WHERE statut = 'À voir'")
    offres_actives = cur.fetchone()["cnt"]

    cur.execute(
        "SELECT COUNT(*)::int AS cnt FROM offres "
        "WHERE score_ia IS NULL AND statut NOT IN ('Ignorée', 'Ignoré')"
    )
    offres_non_scorees = cur.fetchone()["cnt"]

    cur.execute(
        "SELECT COUNT(*)::int AS cnt FROM offres "
        "WHERE zone = 'caen' AND type_contrat = 'stage' AND statut NOT IN ('Ignorée', 'Ignoré')"
    )
    caen_stages_actifs = cur.fetchone()["cnt"]

    cur.execute(
        """
        SELECT type, status, COUNT(*)::int AS cnt
        FROM collectes
        WHERE started_at >= NOW() - INTERVAL '7 days'
        GROUP BY type, status
        ORDER BY type, status
        """
    )
    collectes_7j = [dict(r) for r in cur.fetchall()]

    cur.execute(
        "SELECT MAX(started_at) AS ts FROM collectes "
        "WHERE status = 'success' AND type IN ('n8n_offers', 'ui_manual')"
    )
    last_radar_ts = cur.fetchone()["ts"]

    cur.execute(
        "SELECT MAX(started_at) AS ts FROM collectes "
        "WHERE status = 'success' AND type = 'mail_imap'"
    )
    last_mail_ts = cur.fetchone()["ts"]

    return {
        "offres_actives": offres_actives,
        "offres_non_scorees": offres_non_scorees,
        "caen_stages_actifs": caen_stages_actifs,
        "collectes_7j": collectes_7j,
        "last_radar_ok": last_radar_ts.isoformat() if last_radar_ts else None,
        "last_mail_ok": last_mail_ts.isoformat() if last_mail_ts else None,
    }


def run_api_health_checks(cur) -> dict[str, Any]:
    """Run read-only liveness & auth probes against all 12 job APIs, 2 IMAPs, and DB stats."""
    checks: list[dict[str, Any]] = []

    with httpx.Client(
        timeout=12.0,
        follow_redirects=True,
        headers={"User-Agent": _BROWSER_UA},
    ) as client:

        def probe_lba() -> tuple[bool, int | None, str]:
            tok = os.environ.get("LBA_API_TOKEN", "").strip()
            if not tok:
                return False, None, "LBA_API_TOKEN absent"
            r = client.get(
                LBA_SEARCH_URL,
                params={
                    "latitude": 48.3904,
                    "longitude": -4.4861,
                    "radius": 30,
                    "romes": "M1805",
                    "caller": "homelab_career_radar",
                },
                headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"},
            )
            if r.status_code != 200:
                return False, r.status_code, f"HTTP {r.status_code}"
            d = r.json()
            ok = isinstance(d, dict) and "jobs" in d and "recruiters" in d
            return ok, r.status_code, "API + JWT OK" if ok else "Structure JSON inattendue"

        def probe_adzuna() -> tuple[bool, int | None, str]:
            app_id = os.environ.get("ADZUNA_APP_ID", "").strip()
            app_key = os.environ.get("ADZUNA_APP_KEY", "").strip()
            if not app_id or not app_key:
                return False, None, "ADZUNA_APP_ID / KEY absents"
            r = client.get(
                "https://api.adzuna.com/v1/api/jobs/fr/search/1",
                params={
                    "app_id": app_id,
                    "app_key": app_key,
                    "results_per_page": 1,
                    "what": "stage",
                    "where": "Brest",
                },
            )
            if r.status_code != 200:
                return False, r.status_code, f"HTTP {r.status_code}"
            d = r.json()
            ok = isinstance(d, dict) and "results" in d
            return ok, r.status_code, f"API OK (count={d.get('count', '?')})" if ok else "JSON invalide"

        def probe_thales() -> tuple[bool, int | None, str]:
            r = client.get(
                THALES_SEARCH_URL,
                params={"keywords": "stage Brest"},
                headers={"Accept": "text/html,application/xhtml+xml"},
            )
            ok = r.status_code == 200 and "eagerLoadRefineSearch" in r.text
            return ok, r.status_code, "Phenom OK" if ok else f"HTTP {r.status_code} sans eagerLoadRefineSearch"

        def probe_orange() -> tuple[bool, int | None, str]:
            r = client.get(
                ORANGE_SEARCH_URL,
                params={"keywords": "stage"},
                headers={"Accept": "text/html,application/xhtml+xml"},
            )
            ok = r.status_code == 200 and "eagerLoadRefineSearch" in r.text
            return ok, r.status_code, "Phenom OK" if ok else f"HTTP {r.status_code} sans eagerLoadRefineSearch"

        def probe_capgemini() -> tuple[bool, int | None, str]:
            r = client.get(
                CAPGEMINI_JOBS_URL,
                params={"country_code": "fr-fr", "size": 1, "page": 1, "search": "Brest"},
                headers={"Accept": "application/json"},
            )
            if r.status_code != 200:
                return False, r.status_code, f"HTTP {r.status_code}"
            d = r.json()
            ok = isinstance(d, dict) and "data" in d
            return ok, r.status_code, "API JSON OK" if ok else "Clé data absente"

        def probe_ovh() -> tuple[bool, int | None, str]:
            r = client.get(
                OVH_SEARCH_URL,
                params={"createNewAlert": "false", "q": "stage", "locationsearch": "France"},
                headers={"Accept": "text/html,application/xhtml+xml"},
            )
            ok = r.status_code == 200 and len(r.text) > 2000
            return ok, r.status_code, f"HTML OK ({len(r.text)} car.)" if ok else f"HTTP {r.status_code} / HTML court"

        def probe_cloud_temple() -> tuple[bool, int | None, str]:
            r = client.get(
                CLOUD_TEMPLE_CAREERS_URL,
                headers={"Accept": "text/html,application/xhtml+xml"},
            )
            ok = r.status_code == 200 and len(r.text) > 2000
            return ok, r.status_code, f"HTML OK ({len(r.text)} car.)" if ok else f"HTTP {r.status_code} / HTML court"

        def probe_sopra() -> tuple[bool, int | None, str]:
            r = client.get(
                SOPRA_JOBS_URL,
                params={"q": "Brest", "limit": 1},
                headers={"Accept": "application/json"},
            )
            if r.status_code != 200:
                return False, r.status_code, f"HTTP {r.status_code}"
            d = r.json()
            ok = isinstance(d, dict) and "content" in d
            return ok, r.status_code, "SmartRecruiters OK" if ok else "Clé content absente"

        def probe_nokia() -> tuple[bool, int | None, str]:
            r = client.get(
                NOKIA_JOBS_URL,
                params={"onlyData": "true", "finder": "findReqs;siteNumber=CX_1,keyword=Lannion,limit=1"},
                headers={"Accept": "application/json"},
            )
            if r.status_code != 200:
                return False, r.status_code, f"HTTP {r.status_code}"
            d = r.json()
            ok = isinstance(d, dict) and "items" in d
            return ok, r.status_code, "Oracle HCM OK" if ok else "Clé items absente"

        http_specs: list[tuple[str, str, Callable[[], tuple[bool, int | None, str]]]] = [
            ("lba", "La bonne alternance", probe_lba),
            ("adzuna", "Adzuna FR", probe_adzuna),
            ("thales", "Thales Careers", probe_thales),
            ("naval_group_rss", "Naval Group RSS", lambda: _check_rss(client, NAVAL_GROUP_RSS_URL)),
            ("arkea_rss", "Crédit Mutuel Arkéa RSS", lambda: _check_rss(client, ARKEA_RSS_URL)),
            ("cea_rss", "CEA RSS", lambda: _check_rss(client, CEA_RSS_URL)),
            ("orange_jobs", "Orange Jobs", probe_orange),
            ("capgemini_api", "Capgemini API", probe_capgemini),
            ("ovhcloud_careers", "OVHcloud Careers", probe_ovh),
            ("cloud_temple_lucca", "Cloud Temple", probe_cloud_temple),
            ("sopra_smartrecruiters", "Sopra Steria", probe_sopra),
            ("nokia_hcm", "Nokia HCM", probe_nokia),
        ]
        for cid, label, fn in http_specs:
            checks.append(_timed_check(cid, label, "api", fn))

    checks.append(_timed_check("imap_gmail", "IMAP Gmail", "imap", lambda: _check_imap_mailbox("gmail")))
    checks.append(_timed_check("imap_enssat", "IMAP ENSSAT", "imap", lambda: _check_imap_mailbox("enssat")))

    stats = _collect_db_stats(cur)
    passed = sum(1 for c in checks if c["ok"])
    failed = len(checks) - passed

    return {
        "ok": failed == 0,
        "total": len(checks),
        "passed": passed,
        "failed": failed,
        "checks": checks,
        "stats": stats,
    }

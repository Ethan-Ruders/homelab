"""Adzuna (API v1, France) : itération brute sur les résultats de recherche."""
from __future__ import annotations

import logging
import os
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any

import httpx

from ..http import request_with_retry, sanitize_error
from ..text import clean_html, parse_date

logger = logging.getLogger(__name__)

SEARCH_URL = "https://api.adzuna.com/v1/api/jobs/fr/search/{page}"
PAGE_SIZE = 50


@dataclass
class AdzunaPosting:
    id: str
    title: str
    url: str
    description: str
    company: str
    location: str
    lat: float | None
    lon: float | None
    created: Any
    query: dict[str, Any]

    @property
    def date_publication(self):
        return parse_date(self.created)


def credentials() -> tuple[str, str] | None:
    app_id = os.environ.get("ADZUNA_APP_ID", "").strip()
    app_key = os.environ.get("ADZUNA_APP_KEY", "").strip()
    return (app_id, app_key) if app_id and app_key else None


def iter_postings(
    client: httpx.Client,
    queries: Iterable[dict[str, Any]],
    *,
    pages: int = 1,
    max_days_old: int = 45,
    pause: float = 0.35,
    retries: int = 4,
    backoff_base: float = 3.0,
) -> Iterator[AdzunaPosting]:
    """Parcourt chaque requête (where/what/what_or/distance…) sur `pages` pages, sans doublon d'id.

    Ne renvoie rien si les identifiants Adzuna sont absents de l'environnement.
    Une requête peut fixer sa propre page via la clé spéciale `_page`.
    Tolère les erreurs transitoires partielles mais relance si toutes les requêtes échouent
    ou en cas d'erreur d'authentification (401/403).
    """
    creds = credentials()
    if not creds:
        return
    app_id, app_key = creds
    seen: set[str] = set()
    req_count = 0
    succeeded = 0
    last_exc: Exception | None = None
    for q in queries:
        q = dict(q)
        fixed_page = q.pop("_page", None)
        page_list = [fixed_page] if fixed_page else range(1, pages + 1)
        for page in page_list:
            if pause and req_count > 0:
                time.sleep(pause)
            req_count += 1
            try:
                resp = request_with_retry(
                    client, "GET", SEARCH_URL.format(page=page),
                    retries=retries,
                    backoff_base=backoff_base,
                    params={"app_id": app_id, "app_key": app_key, "results_per_page": PAGE_SIZE,
                            "max_days_old": max_days_old, **q},
                )
                resp.raise_for_status()
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in (401, 403):
                    raise
                logger.warning("Requete Adzuna en echec (page=%s): %s", page, sanitize_error(exc))
                last_exc = exc
                break
            except httpx.TransportError as exc:
                logger.warning("Erreur reseau Adzuna (page=%s): %s", page, sanitize_error(exc))
                last_exc = exc
                break
            succeeded += 1
            results = resp.json().get("results") or []
            for r in results:
                aid = str(r.get("id") or "")
                title = (r.get("title") or "").strip()
                url = (r.get("redirect_url") or "").strip()
                if not aid or aid in seen or not title or not url:
                    continue
                seen.add(aid)
                lat, lon = r.get("latitude"), r.get("longitude")
                yield AdzunaPosting(
                    id=aid,
                    title=title,
                    url=url,
                    description=clean_html(r.get("description") or ""),
                    company=((r.get("company") or {}).get("display_name") or "Entreprise").strip(),
                    location=(r.get("location") or {}).get("display_name") or q.get("where") or "",
                    lat=float(lat) if lat is not None else None,
                    lon=float(lon) if lon is not None else None,
                    created=r.get("created"),
                    query=q,
                )
            if len(results) < PAGE_SIZE:
                break
    if succeeded == 0 and last_exc is not None:
        raise last_exc

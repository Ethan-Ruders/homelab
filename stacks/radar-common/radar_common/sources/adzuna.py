"""Adzuna (API v1, France) : itération brute sur les résultats de recherche."""
from __future__ import annotations

import os
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any

import httpx

from ..http import request_with_retry
from ..text import clean_html, parse_date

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
) -> Iterator[AdzunaPosting]:
    """Parcourt chaque requête (where/what/what_or/distance…) sur `pages` pages, sans doublon d'id.

    Ne renvoie rien si les identifiants Adzuna sont absents de l'environnement.
    Une requête peut fixer sa propre page via la clé spéciale `_page`.
    """
    creds = credentials()
    if not creds:
        return
    app_id, app_key = creds
    seen: set[str] = set()
    for q in queries:
        q = dict(q)
        fixed_page = q.pop("_page", None)
        page_list = [fixed_page] if fixed_page else range(1, pages + 1)
        for page in page_list:
            if pause:
                time.sleep(pause)
            resp = request_with_retry(
                client, "GET", SEARCH_URL.format(page=page),
                params={"app_id": app_id, "app_key": app_key, "results_per_page": PAGE_SIZE,
                        "max_days_old": max_days_old, **q},
            )
            resp.raise_for_status()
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

"""SmartRecruiters (ex. Sopra Steria) : itération brute sur les annonces publiques d'une entreprise."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx

from ..http import request_with_retry
from ..text import clean_html, parse_date

API_URL = "https://api.smartrecruiters.com/v1/companies/{company}/postings"


@dataclass
class SmartRecruitersPosting:
    id: str
    title: str
    raw_types: str
    city: str
    full_location: str
    lat: float | None
    lon: float | None
    released: Any
    query: str
    company_slug: str
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def date_publication(self):
        return parse_date(self.released)

    @property
    def description(self) -> str:
        secs = (self.detail.get("jobAd") or {}).get("sections") or {}
        return clean_html(
            (secs.get("jobDescription") or {}).get("text", "") + "\n" + (secs.get("qualifications") or {}).get("text", "")
        )

    @property
    def url(self) -> str:
        return (self.detail.get("postingUrl") or f"https://jobs.smartrecruiters.com/{self.company_slug}/{self.id}").strip()


def iter_postings(
    client: httpx.Client,
    company: str,
    queries: Iterable[str],
    *,
    keep: Callable[[SmartRecruitersPosting], bool] | None = None,
    fetch_detail: Callable[[SmartRecruitersPosting], bool] | None = None,
    limit: int = 50,
) -> Iterator[SmartRecruitersPosting]:
    """Annonces de `company` pour chaque requête texte (ville…), sans doublon d'id.

    `keep` filtre avant l'appel de détail (contrat, zone…) ; `fetch_detail` dit si
    la description complète doit être téléchargée (par défaut : oui).
    """
    base = API_URL.format(company=company)
    seen: set[str] = set()
    for query in queries:
        resp = request_with_retry(client, "GET", base, params={"q": query, "limit": limit})
        resp.raise_for_status()
        for post in resp.json().get("content") or []:
            pid = str(post.get("id") or "")
            title = (post.get("name") or "").strip()
            if not pid or pid in seen or not title:
                continue
            loc = post.get("location") or {}
            try:
                lat = float(loc.get("latitude")) if loc.get("latitude") else None
                lon = float(loc.get("longitude")) if loc.get("longitude") else None
            except (TypeError, ValueError):
                lat = lon = None
            p = SmartRecruitersPosting(
                id=pid,
                title=title,
                raw_types=f"{(post.get('typeOfEmployment') or {}).get('id') or ''} {(post.get('experienceLevel') or {}).get('id') or ''}",
                city=loc.get("city") or "",
                full_location=loc.get("fullLocation") or "",
                lat=lat,
                lon=lon,
                released=post.get("releasedDate"),
                query=query,
                company_slug=company,
            )
            if keep and not keep(p):
                continue
            if fetch_detail is None or fetch_detail(p):
                try:
                    dr = request_with_retry(client, "GET", f"{base}/{pid}")
                    if dr.status_code == 200:
                        p.detail = dr.json()
                except Exception:  # détail optionnel : on garde l annonce sans description
                    pass
            seen.add(pid)
            yield p

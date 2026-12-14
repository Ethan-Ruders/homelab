"""Accès HTTP communs : reprise sur erreurs transitoires et masquage des secrets."""
from __future__ import annotations

import re
import time
from typing import Any

import httpx

RETRY_STATUSES = {429, 502, 503, 504}
BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_SECRET_PARAM_RE = re.compile(r"((?:app_(?:key|id)|client_secret|api_key|token)=)[^&\s'\"]+", re.I)


def sanitize_error(exc: BaseException | str) -> str:
    """Masque les secrets qu'httpx recopie dans ses messages d'erreur (URL de la requête)."""
    return _SECRET_PARAM_RE.sub(r"\1***", str(exc))[:220]


def _retry_after_seconds(resp: httpx.Response, max_backoff: float) -> float:
    """Lit l'en-tête Retry-After (entier/flottant en secondes), borné à max_backoff."""
    raw = (resp.headers.get("Retry-After") or "").strip()
    if not raw:
        return 0.0
    try:
        val = float(raw)
    except ValueError:
        return 0.0
    return max(0.0, min(val, max_backoff))


def request_with_retry(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    retries: int = 3,
    backoff_base: float = 1.5,
    max_backoff: float = 60.0,
    **kwargs: Any,
) -> httpx.Response:
    """Requête HTTP avec backoff exponentiel sur erreurs réseau et codes 429/5xx transitoires."""
    last_resp: httpx.Response | None = None
    for attempt in range(retries):
        try:
            resp = client.request(method, url, **kwargs)
        except httpx.TransportError:
            if attempt == retries - 1:
                raise
            delay = min(backoff_base * (2**attempt), max_backoff)
            if delay > 0:
                time.sleep(delay)
            continue
        last_resp = resp
        if resp.status_code not in RETRY_STATUSES or attempt == retries - 1:
            return resp
        delay = min(backoff_base * (2**attempt), max_backoff)
        delay = max(delay, _retry_after_seconds(resp, max_backoff))
        if delay > 0:
            time.sleep(delay)
    assert last_resp is not None
    return last_resp

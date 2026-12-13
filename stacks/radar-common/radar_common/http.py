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


def request_with_retry(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    retries: int = 3,
    backoff_base: float = 1.5,
    **kwargs: Any,
) -> httpx.Response:
    """Requête HTTP avec attente croissante sur les réponses 429/5xx transitoires."""
    last_resp: httpx.Response | None = None
    for attempt in range(retries):
        resp = client.request(method, url, **kwargs)
        last_resp = resp
        if resp.status_code not in RETRY_STATUSES or attempt == retries - 1:
            return resp
        time.sleep(backoff_base * (attempt + 1))
    assert last_resp is not None
    return last_resp

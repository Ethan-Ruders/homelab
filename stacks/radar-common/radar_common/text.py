"""Petits utilitaires texte communs aux collecteurs."""
from __future__ import annotations

import html
import re
import unicodedata
from datetime import date


def norm(txt: str | None) -> str:
    """Majuscules sans accents, espaces normalisés, entouré d'espaces (pour les recherches par mot)."""
    s = unicodedata.normalize("NFKD", txt or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return " " + " ".join(s.upper().split()) + " "


def clean_html(raw: str | None) -> str:
    if not raw:
        return ""
    text = re.sub(r"<(br|p|li|h[1-6]|div)\b[^>]*>", "\n", raw, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()


def parse_date(val: str | None) -> date | None:
    """Date ISO en tête de chaîne (« 2026-12-13T… ») ou None."""
    if not val:
        return None
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", str(val).strip())
    if m:
        try:
            return date.fromisoformat(m.group(1))
        except ValueError:
            return None
    return None

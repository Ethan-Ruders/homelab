"""Gmail IMAP alert email reader and Gemini-extracted offer ingestion for Career Radar."""
from __future__ import annotations

from datetime import date, datetime
import email
from email.header import decode_header
from html.parser import HTMLParser
import hashlib
import imaplib
import logging
import os
import re
import ssl
from typing import Any

from .geo import ZONES, ensure_zones_isochrones
from .offers_collect import (
    _classify_contract,
    _detect_zone_and_trajet,
    _norm,
    _upsert_offer,
    compute_dedup_hash,
    extract_stage_timing,
    is_stage_timing_acceptable,
    is_training_org_or_fair,
)

logger = logging.getLogger(__name__)

_NOISE_LINK_RE = re.compile(
    r"(?:unsubscribe|desinscri|desabonn|optout|opt-out|preferences|manage[-_]?alerts|"
    r"privacy|confidentialite|mentions[-_]?legales|terms|conditions|"
    r"help\.|support\.|accounts\.google\.com|mailto:|javascript:|"
    r"facebook\.com|instagram\.com|youtube\.com|tiktok\.com|twitter\.com|x\.com)",
    re.I,
)
_BLOCK_TAGS = {"p", "div", "br", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article"}
_SKIP_TAGS = {"script", "style", "noscript", "head"}
_INVISIBLE_CHARS_RE = re.compile(r"[\u00ad\u034f\u200b-\u200f\u2060\u2800\ufeff]+")

_OUT_OF_ZONE_CITIES = (
    "PARIS", "LYON", "NANTES", "MARSEILLE", "TOULOUSE", "BORDEAUX",
    "LILLE", "STRASBOURG", "MONTPELLIER", "NICE", "TOURS", "ANGERS",
    "QUIMPER", "VANNES", "LORIENT", "ROUEN", "LE HAVRE", "CHERBOURG",
)

_SOURCE_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("LINKEDIN",), "mail:linkedin"),
    (("FRANCE TRAVAIL", "FRANCETRAVAIL", "POLE EMPLOI", "POLE-EMPLOI"), "mail:francetravail"),
    (("WELCOME TO THE JUNGLE", "WELCOMETOTHEJUNGLE", "WTTJ"), "mail:wttj"),
    (("HELLOWORK",), "mail:hellowork"),
    (("INDEED",), "mail:indeed"),
    (("JOBTEASER",), "mail:jobteaser"),
    (("APEC",), "mail:apec"),
    (("GLASSDOOR",), "mail:glassdoor"),
)

_SYS_SENDERS = (
    "accounts.google.com",
    "googlecommunityteam-noreply@google.com",
    "google-noreply@google.com",
    "noreply-accounts@google.com",
    "no-reply@google.com",
    "noreply@google.com",
    "no-reply@accounts.google.com",
    "mailer-daemon@",
    "postmaster@",
)
_SYS_SUBJECT_HINTS = (
    "ALERTE DE SECURITE",
    "SECURITY ALERT",
    "MOT DE PASSE D APPLICATION",
    "APP PASSWORD",
    "VALIDATION EN DEUX ETAPES",
    "2-STEP VERIFICATION",
    "BIENVENUE",
    "WELCOME TO GOOGLE",
    "NOUVEAU COMPTE GOOGLE",
    "NEW GOOGLE ACCOUNT",
    "FINISSEZ DE CONFIGURER",
    "FINISH SETTING UP",
)
_NON_OFFER_SUBJECT_HINTS = (
    "CONFIRMATION DE LA CREATION DE VOTRE ALERTE",
    "CONFIRMATION DE MODIFICATION DE VOTRE ALERTE",
    "CONFIRMATION DE SUPPRESSION DE VOTRE ALERTE",
    "EST MAINTENANT ACTIVE",
    "ALERTE EMPLOI CREEE",
    "ALERTE CREEE",
    "YOUR JOB ALERT IS NOW ACTIVE",
    "JOB ALERT CREATED",
    "BIENVENUE SUR HELLOWORK",
    "BIENVENUE SUR WELCOME TO THE JUNGLE",
    "BIENVENUE SUR INDEED",
    "BIENVENUE SUR JOBTEASER",
    "BIENVENUE SUR LINKEDIN",
    "BIENVENUE SUR FRANCE TRAVAIL",
    "WELCOME TO HELLOWORK",
    "WELCOME TO WELCOME TO THE JUNGLE",
    "WELCOME TO INDEED",
    "WELCOME TO JOBTEASER",
    "WELCOME TO LINKEDIN",
    "CONFIRMEZ VOTRE ADRESSE",
    "VERIFIEZ VOTRE ADRESSE",
    "ACTIVEZ VOTRE COMPTE",
    "ACTIVATION DE VOTRE COMPTE",
    "CONFIRM YOUR EMAIL",
    "VERIFY YOUR EMAIL",
)


class _AlertHTMLParser(HTMLParser):
    """Convert alert HTML to compact readable text keeping useful offer URLs."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth = 0
        self._link_href: str | None = None
        self._link_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t in _BLOCK_TAGS:
            self._parts.append("\n")
        if t == "a":
            attr_map = dict(attrs)
            href = (attr_map.get("href") or "").strip()
            if href.startswith(("http://", "https://")) and not _NOISE_LINK_RE.search(href):
                if "linkedin.com" in href.lower() and "/jobs/" not in href.lower() and "/comm/jobs/" not in href.lower():
                    return
                self._link_href = href
                self._link_text = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if t == "a" and self._link_href is not None:
            txt = " ".join("".join(self._link_text).split())
            if txt and not _NOISE_LINK_RE.search(txt):
                self._parts.append(f" {txt} [{self._link_href}] ")
            self._link_href = None
            self._link_text = []
        elif t in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._link_href is not None:
            self._link_text.append(data)
        else:
            self._parts.append(data)

    def get_text(self, max_chars: int = 4500) -> str:
        raw = _INVISIBLE_CHARS_RE.sub(" ", "".join(self._parts))
        lines = [" ".join(line.split()) for line in raw.splitlines()]
        compact = "\n".join(line for line in lines if line)
        return compact[:max_chars]


SCORE_SEUIL_IGNORE = 55  # mis à jour depuis les réglages par main.py


def _decode_mime_header(value: str | None) -> str:
    if not value:
        return ""
    chunks: list[str] = []
    for part, enc in decode_header(value):
        if isinstance(part, bytes):
            chunks.append(part.decode(enc or "utf-8", errors="replace"))
        else:
            chunks.append(part)
    return "".join(chunks).strip()


def _is_system_account_email(sender: str, subject: str) -> bool:
    s_low = (sender or "").lower()
    if any(tok in s_low for tok in _SYS_SENDERS):
        return True
    if "google" in s_low:
        subj_norm = _norm(subject)
        return any(hint in subj_norm for hint in _SYS_SUBJECT_HINTS)
    return False


def _is_non_offer_confirmation(subject: str) -> bool:
    subj = _norm(subject)
    if not subj:
        return False
    return any(hint in subj for hint in _NON_OFFER_SUBJECT_HINTS)


def _detect_mail_source(sender: str, subject: str, text: str) -> str:
    hay = _norm(f"{sender} {subject} {text[:600]}")
    for keywords, src in _SOURCE_RULES:
        if any(kw in hay for kw in keywords):
            return src
    return "mail:alerte"


def _extract_email_body(msg: email.message.Message) -> str:
    html_part = ""
    plain_part = ""

    for part in msg.walk() if msg.is_multipart() else [msg]:
        ctype = (part.get_content_type() or "").lower()
        disp = str(part.get("Content-Disposition") or "").lower()
        if "attachment" in disp:
            continue
        payload = part.get_payload(decode=True)
        if payload is None:
            continue
        charset = part.get_content_charset() or "utf-8"
        decoded = payload.decode(charset, errors="replace")
        if ctype == "text/html" and not html_part:
            html_part = decoded
        elif ctype == "text/plain" and not plain_part:
            plain_part = decoded

    if html_part:
        parser = _AlertHTMLParser()
        parser.feed(html_part)
        parser.close()
        txt = parser.get_text(max_chars=4500)
        if txt:
            return txt
    clean_plain = _INVISIBLE_CHARS_RE.sub(" ", plain_part)
    lines = [" ".join(line.split()) for line in clean_plain.splitlines()]
    return "\n".join(line for line in lines if line)[:4500]


def _imap_ssl_context(mailbox: str) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if mailbox == "enssat":
        # ENSSAT Cyrus IMAPS (imaps.enssat.fr) negotiates TLSv1.2 ECDHE-ECDSA-AES256-SHA
        # which OpenSSL 3 rejects under default SECLEVEL=2; keep full cert & hostname verification.
        ctx.set_ciphers("DEFAULT:@SECLEVEL=1")
    return ctx


def _imap_config(mailbox: str) -> dict[str, Any] | None:
    mb = (mailbox or "gmail").strip().lower()
    if mb == "enssat":
        user = os.environ.get("ENSSAT_IMAP_USER", "").strip()
        pwd = os.environ.get("ENSSAT_IMAP_PASSWORD", "").strip()
        if not user or not pwd:
            return None
        host = os.environ.get("ENSSAT_IMAP_HOST", "imaps.enssat.fr").strip() or "imaps.enssat.fr"
        port_raw = os.environ.get("ENSSAT_IMAP_PORT", "993").strip() or "993"
        from_filter = os.environ.get("ENSSAT_IMAP_FROM_FILTER", "jobteaser.com").strip() or "jobteaser.com"
    else:
        mb = "gmail"
        user = os.environ.get("IMAP_USER", "").strip()
        pwd = os.environ.get("IMAP_PASSWORD", "").replace(" ", "").strip()
        if not user or not pwd:
            return None
        host = os.environ.get("IMAP_HOST", "imap.gmail.com").strip() or "imap.gmail.com"
        port_raw = os.environ.get("IMAP_PORT", "993").strip() or "993"
        from_filter = None

    try:
        port = int(port_raw)
    except ValueError:
        port = 993
    return {"mailbox": mb, "host": host, "port": port, "user": user, "password": pwd, "from_filter": from_filter}


def fetch_unseen_alert_emails(limit: int = 8, mailbox: str = "gmail") -> dict[str, Any]:
    """Fetch unread alert emails without marking them seen (uses IMAP BODY.PEEK)."""
    cfg = _imap_config(mailbox)
    if not cfg:
        return {
            "mailbox": mailbox,
            "configured": False,
            "emails": [],
            "auto_dismiss_uids": [],
            "skipped_system": 0,
            "skipped_non_offer": 0,
        }

    mb = cfg["mailbox"]
    from_filter = cfg["from_filter"]
    emails: list[dict[str, Any]] = []
    auto_dismiss_uids: list[str] = []
    skipped_system = 0
    skipped_non_offer = 0
    conn: imaplib.IMAP4_SSL | None = None
    try:
        conn = imaplib.IMAP4_SSL(cfg["host"], cfg["port"], ssl_context=_imap_ssl_context(mb), timeout=20)
        conn.login(cfg["user"], cfg["password"])
        conn.select("INBOX", readonly=True)
        if from_filter:
            status, data = conn.uid("search", None, "UNSEEN", "FROM", f'"{from_filter}"')
        else:
            status, data = conn.uid("search", None, "UNSEEN")
        if status != "OK" or not data or not data[0]:
            return {
                "mailbox": mb,
                "configured": True,
                "emails": [],
                "auto_dismiss_uids": [],
                "skipped_system": 0,
                "skipped_non_offer": 0,
            }
        uids = data[0].split()
        max_scan = min(len(uids), limit + 30)
        for uid_bytes in list(reversed(uids))[:max_scan]:
            if len(emails) >= limit:
                break
            raw_uid = uid_bytes.decode("ascii", errors="ignore")
            typ, fetched = conn.uid("fetch", raw_uid, "(BODY.PEEK[])")
            if typ != "OK" or not fetched:
                continue
            raw_bytes = next((item[1] for item in fetched if isinstance(item, tuple) and len(item) >= 2), None)
            if not raw_bytes:
                continue
            msg = email.message_from_bytes(raw_bytes)
            sender = _decode_mime_header(msg.get("From"))
            subject = _decode_mime_header(msg.get("Subject"))
            date_hdr = _decode_mime_header(msg.get("Date"))
            if from_filter and from_filter.lower() not in sender.lower():
                continue
            if _is_system_account_email(sender, subject):
                skipped_system += 1
                continue
            if _is_non_offer_confirmation(subject):
                skipped_non_offer += 1
                auto_dismiss_uids.append(f"{mb}:{raw_uid}")
                continue
            body_text = _extract_email_body(msg)
            emails.append({
                "uid": f"{mb}:{raw_uid}",
                "mailbox": mb,
                "from": sender,
                "subject": subject,
                "date": date_hdr,
                "source_hint": _detect_mail_source(sender, subject, body_text),
                "body_text": body_text,
            })
    except Exception as exc:
        logger.warning("IMAP fetch failed for mailbox=%s: %s", mb, str(exc)[:180])
        return {
            "mailbox": mb,
            "configured": True,
            "error": str(exc)[:180],
            "emails": [],
            "auto_dismiss_uids": [],
            "skipped_system": 0,
            "skipped_non_offer": 0,
        }
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass

    return {
        "mailbox": mb,
        "configured": True,
        "emails": emails,
        "auto_dismiss_uids": auto_dismiss_uids,
        "skipped_system": skipped_system,
        "skipped_non_offer": skipped_non_offer,
    }


def mark_emails_seen(uids: list[str]) -> int:
    """Mark processed alert email UIDs as \\Seen in INBOX (supports 'mailbox:uid' or bare 'uid')."""
    grouped: dict[str, list[str]] = {}
    for entry in uids:
        s = str(entry).strip()
        if ":" in s:
            mb, raw_uid = s.split(":", 1)
            mb = mb.strip().lower()
        else:
            mb, raw_uid = "gmail", s
        if mb in ("gmail", "enssat") and raw_uid.isdigit():
            grouped.setdefault(mb, []).append(raw_uid)

    marked = 0
    for mb, raw_uids in grouped.items():
        cfg = _imap_config(mb)
        if not cfg:
            continue
        conn: imaplib.IMAP4_SSL | None = None
        try:
            conn = imaplib.IMAP4_SSL(cfg["host"], cfg["port"], ssl_context=_imap_ssl_context(mb), timeout=20)
            conn.login(cfg["user"], cfg["password"])
            conn.select("INBOX", readonly=False)
            for uid in raw_uids:
                typ, _ = conn.uid("store", uid, "+FLAGS", r"(\Seen)")
                if typ == "OK":
                    marked += 1
        except Exception as exc:
            logger.warning("IMAP mark_seen failed for mailbox=%s: %s", mb, str(exc)[:180])
        finally:
            if conn is not None:
                try:
                    conn.logout()
                except Exception:
                    pass
    return marked


def _has_out_of_zone_city(text: str) -> bool:
    t = re.sub(r"[^A-Z0-9]+", " ", _norm(text)).strip()
    return any(bool(re.search(rf"\b{re.escape(city)}\b", t)) for city in _OUT_OF_ZONE_CITIES)


def _parse_iso_date(val: Any) -> date | None:
    if isinstance(val, date) and not isinstance(val, datetime):
        return val
    if not val:
        return None
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", str(val).strip())
    if m:
        try:
            return date.fromisoformat(m.group(1))
        except ValueError:
            return None
    return None


def _resolve_email_offer_zone(
    offer: dict[str, Any],
    zones: dict[str, dict[str, Any]],
) -> tuple[str | None, str | None]:
    ville = (offer.get("ville") or "").strip()
    titre = (offer.get("titre") or "").strip()
    desc = (offer.get("description") or "")[:300]
    hint_zone = (offer.get("zone") or "").strip().lower()

    ville_zcode, _ = _detect_zone_and_trajet(None, None, ville, zones)
    if _has_out_of_zone_city(ville) and not ville_zcode:
        return None, None
    zcode, trajet = _detect_zone_and_trajet(None, None, f"{ville} {titre} {desc}", zones)
    if zcode:
        return zcode, trajet
    if hint_zone in ZONES and not _has_out_of_zone_city(f"{ville} {titre}"):
        return hint_zone, "20-30min"
    return None, None


def ingest_email_offers(cur, offers: list[dict[str, Any]]) -> dict[str, Any]:
    """Validate, deduplicate, insert, and score Gemini-extracted email offers in DB."""
    zones = ensure_zones_isochrones(cur, force_refresh=False)
    stats = {
        "received": len(offers),
        "inserted": 0,
        "updated_or_dup": 0,
        "skipped_zone": 0,
        "skipped_timing": 0,
        "skipped_invalid": 0,
    }

    for raw in offers:
        url = (raw.get("url_directe") or "").strip()
        titre = (raw.get("titre") or "").strip()
        ent = (raw.get("entreprise_nom") or "").strip() or "Entreprise"
        if not titre or not url.startswith(("http://", "https://")):
            stats["skipped_invalid"] += 1
            continue
        if is_training_org_or_fair(ent, titre):
            stats["skipped_invalid"] += 1
            continue

        zcode, trajet = _resolve_email_offer_zone(raw, zones)
        if not zcode:
            stats["skipped_zone"] += 1
            continue

        raw_tc = str(raw.get("type_contrat") or "").strip().lower()
        tcontrat = raw_tc if raw_tc in ("stage", "alternance") else _classify_contract(titre, str(raw.get("description") or ""))
        if tcontrat not in ("stage", "alternance"):
            stats["skipped_invalid"] += 1
            continue
        if tcontrat == "stage" and zcode == "caen":
            stats["skipped_zone"] += 1
            continue

        desc = (raw.get("description") or "").strip()
        dmin = raw.get("duree_semaines_min")
        dmax = raw.get("duree_semaines_max")
        start_dt = _parse_iso_date(raw.get("date_debut_stage"))
        end_dt = _parse_iso_date(raw.get("date_fin_stage"))
        if tcontrat == "stage":
            rx_dmin, rx_dmax, rx_start, rx_end = extract_stage_timing(titre, desc)
            dmin = dmin if dmin is not None else rx_dmin
            dmax = dmax if dmax is not None else rx_dmax
            start_dt = start_dt or rx_start
            end_dt = end_dt or rx_end
            if not is_stage_timing_acceptable(dmin, dmax, start_dt, end_dt):
                stats["skipped_timing"] += 1
                continue

        source = (raw.get("source") or "mail:alerte").strip()[:40]
        if not source.startswith("mail:"):
            source = f"mail:{source}"[:40]
        ext_id = hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]
        item = {
            "source": source,
            "external_id": ext_id,
            "siret": None,
            "entreprise_nom": ent[:200],
            "entreprise_resume": (raw.get("entreprise_resume") or "").strip() or None,
            "titre": titre[:300],
            "type_contrat": tcontrat,
            "zone": zcode,
            "ville": (raw.get("ville") or zcode).strip()[:200],
            "trajet_tranche": trajet,
            "url_directe": url[:1000],
            "description": desc,
            "date_publication": date.today(),
        }

        res = _upsert_offer(cur, item)
        if res is None:
            stats["skipped_timing"] += 1
            continue
        if res:
            stats["inserted"] += 1
        else:
            stats["updated_or_dup"] += 1

        dh = compute_dedup_hash(ent, titre, tcontrat, zcode)
        score_ia = raw.get("score_ia")
        if score_ia is not None:
            score_val = max(0, min(100, int(score_ia)))
            cur.execute(
                """
                UPDATE offres SET
                    score_ia = COALESCE(score_ia, %s),
                    domaine_ia = COALESCE(domaine_ia, %s),
                    resume_ia = COALESCE(NULLIF(resume_ia, ''), %s),
                    entreprise_resume = COALESCE(NULLIF(entreprise_resume, ''), %s),
                    duree_semaines_min = COALESCE(duree_semaines_min, %s),
                    duree_semaines_max = COALESCE(duree_semaines_max, %s),
                    date_debut_stage = COALESCE(date_debut_stage, %s),
                    date_fin_stage = COALESCE(date_fin_stage, %s),
                    statut = CASE WHEN score_ia IS NULL AND %s < %s AND statut = 'À voir' THEN 'Ignorée' ELSE statut END,
                    updated_at = NOW()
                WHERE id = (SELECT id FROM offres WHERE dedup_hash = %s ORDER BY id ASC LIMIT 1)
                """,
                (
                    score_val,
                    (raw.get("domaine_ia") or "").strip()[:60] or None,
                    (raw.get("resume_ia") or "").strip() or None,
                    (raw.get("entreprise_resume") or "").strip() or None,
                    dmin,
                    dmax,
                    start_dt,
                    end_dt,
                    score_val,
                    SCORE_SEUIL_IGNORE,
                    dh,
                ),
            )

    return stats

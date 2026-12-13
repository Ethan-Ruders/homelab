"""Extraction de la durée et des dates d'un stage à partir du texte d'une offre.

Code commun à Career Radar et au Radar Stages GPSE (extrait à l'identique des deux collecteurs).
"""
from __future__ import annotations

import calendar
import re
import unicodedata
from datetime import date, timedelta


_FRENCH_NUMS: dict[str, float] = {
    "un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6,
    "sept": 7, "huit": 8, "neuf": 9, "dix": 10, "onze": 11, "douze": 12,
}
_MONTH_MAP: dict[str, int] = {
    "janvier": 1, "janv": 1, "fevrier": 2, "fev": 2, "mars": 3, "avril": 4, "avr": 4,
    "mai": 5, "juin": 6, "juillet": 7, "juil": 7, "aout": 8,
    "septembre": 9, "sept": 9, "octobre": 10, "oct": 10, "novembre": 11, "nov": 11,
    "decembre": 12, "dec": 12,
}
_NUM_RE = r"(?:\b\d+(?:[.,]\d+)?\b|\b(?:un|une|deux|trois|quatre|cinq|six|sept|huit|neuf|dix|onze|douze)\b)"
_UNIT_RE = r"(semaines?|sem\.?|mois)(?![a-z])"
_EXPLICIT_DURATION_RE = re.compile(
    rf"(?:duree(?:\s+du\s+(?:contrat|stage)|\s+souhaitee)?(?:\s+est)?\s*(?::|de|d')?|"
    rf"pour\s+une\s+duree\s+(?:de|d')|stage\s+(?:d'une\s+duree\s+(?:de|d')|de|d'))\s*"
    rf"(?:environ\s+)?({_NUM_RE})(?:\s*(?:a|-|ou|/)\s*({_NUM_RE}))?\s*{_UNIT_RE}"
)
_GENERIC_DURATION_RE = re.compile(rf"({_NUM_RE})(?:\s*(?:a|-|ou|/)\s*({_NUM_RE}))?\s*{_UNIT_RE}")
_SKIP_DURATION_SENTENCE_RE = re.compile(
    r"\b(?:livrable|etat de l'art|preavis|periode d'essai|experience|anciennete|conges|delai)\b"
)

_MONTHS_RE = "|".join(sorted(_MONTH_MAP.keys(), key=len, reverse=True))
_DATE_EXPR_RE = (
    rf"(?:(debut|mi|fin)\s*(?:-|d'|de\s+|du\s+)?)?"
    rf"(?:(\d{{1,2}})(?:er)?\s+)?\b({_MONTHS_RE})\b(?:\s+(202[5-9]|2030))?"
)
_NUM_DATE_EXPR_RE = r"(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?(?!\s*(?:sem|mois))"
_START_TRIGGER_RE = (
    r"(?:\ba\s+partir\s+(?:du\s+|de\s+|d'\s*)|"
    r"\ba\s+compter\s+(?:du\s+|de\s+|d'\s*)|"
    r"\bdes\s+(?:(?:le|la)\s+|l'\s*)?(?!lors\b|que\b)|"
    r"\bdebut(?:\s+du\s+stage|\s+(?:souhaite|prevu)(?:\s+(?:le|en|au))?)?"
    r"(?:\s*:\s*|\s+(?:du|le|en|au)\s+|\s+(?=(?:debut|mi|fin|\d|" + _MONTHS_RE + r")))|"
    r"\bdemarrage(?:\s+du\s+stage|\s+prevu)?(?:\s*:\s*|\s+(?:du|le|en|au)\s+|\s+)|"
    r"\bprise\s+de\s+poste(?:\s*:\s*|\s+(?:du|le|en|au)\s+|\s+)|"
    r"(?:poste\s+|stage\s+)?\ba?\s*pourvoir\s+(?:a\s+partir\s+(?:du\s+|de\s+|d'\s*)|a\s+compter\s+(?:du\s+|de\s+|d'\s*)|des\s+(?:(?:le|la)\s+|l'\s*)?|(?:le|en|de)\s+|d'\s*)?|"
    r"\bcommenc(?:ant|e)\s+(?:a\s+partir\s+(?:du\s+|de\s+|d'\s*)|des\s+(?:le\s+)?|(?:le|en)\s+)?)"
)
_FLEX_WINDOW_RE = re.compile(
    rf"(?:pour\s+un\s+)?(?:debut(?:\s+du\s+stage)?|demarrage|prise\s+de\s+poste)\s+(?:prevu(?:e)?\s+)?"
    rf"entre\s+(?:le\s+)?{_DATE_EXPR_RE}\s+et\s+(?:le\s+)?{_DATE_EXPR_RE}"
)
_RANGE_NUM_RE = re.compile(rf"\b(?:du|de)\s+(?:le\s+)?{_NUM_DATE_EXPR_RE}\s+(?:au|a)\s+(?:le\s+)?{_NUM_DATE_EXPR_RE}")
_RANGE_TEXT_RE = re.compile(rf"\b(?:du|de)\s+(?:le\s+)?{_DATE_EXPR_RE}\s+(?:au|a)\s+(?:le\s+|au\s+)?{_DATE_EXPR_RE}")
_TRIGGER_NUM_DATE_RE = re.compile(rf"{_START_TRIGGER_RE}(?:le\s+)?{_NUM_DATE_EXPR_RE}")
_TRIGGER_TEXT_DATE_RE = re.compile(rf"{_START_TRIGGER_RE}(?:le\s+|au\s+|en\s+)?{_DATE_EXPR_RE}")
_PERIOD_RANGE_RE = re.compile(
    rf"\bentre\s+(?:le\s+)?{_DATE_EXPR_RE}\s+et\s+(?:le\s+)?{_DATE_EXPR_RE}"
)
_END_TRIGGER_RE = (
    r"(?:\bjusqu'?\s*(?:au|a|en)\s+(?:(?:le|la)\s+)?|"
    r"\bfin(?:\s+du\s+stage|\s+prevue)?(?:\s*:\s*|\s+(?:au|le|en)\s+)|"
    r"\bse\s+termin(?:ant|e)\s+(?:au|le|en)\s+|"
    r"\bcloture\s+(?:au|le|en)\s+)"
)
_END_TRIGGER_NUM_RE = re.compile(rf"{_END_TRIGGER_RE}(?:le\s+)?{_NUM_DATE_EXPR_RE}")
_END_TRIGGER_TEXT_RE = re.compile(rf"{_END_TRIGGER_RE}(?:le\s+|au\s+|en\s+)?{_DATE_EXPR_RE}")
_END_RENTREE_RE = re.compile(r"\bjusqu'?\s*(?:a|en)\s+(?:la\s+)?rentree\b")
_SUMMER_RE = re.compile(
    r"(?:stage\s+(?:d'|de\s+l')?ete|pour\s+l'ete|cet\s+ete|\bete\s+(202[6-9])\b|periode\s+estivale)"
)


def _norm_stage_text(raw: str | None) -> str:
    s = unicodedata.normalize("NFKD", raw or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.replace("\xa0", " ").replace("–", "-").replace("—", "-").replace("−", "-")
    s = s.replace("’", "'").replace("‘", "'")
    s = re.sub(r"[ \t]+", " ", s.lower())
    return re.sub(r" *\n *", "\n", s).strip()


def _parse_num_token(tok: str | None) -> float | None:
    if not tok:
        return None
    t = tok.strip().replace(",", ".")
    if t in _FRENCH_NUMS:
        return _FRENCH_NUMS[t]
    try:
        return float(t)
    except ValueError:
        return None


def _convert_duration_to_weeks(raw1: str, raw2: str | None, unit: str) -> tuple[int, int] | None:
    v1 = _parse_num_token(raw1)
    v2 = _parse_num_token(raw2) if raw2 else v1
    if v1 is None or v2 is None or v1 > v2 or v1 <= 0:
        return None
    if unit.startswith("sem"):
        w1, w2 = round(v1), round(v2)
        return (w1, w2) if 1 <= w1 <= w2 <= 60 else None
    if unit == "mois" and 1 <= v1 <= v2 <= 36:
        w1, w2 = int(v1 * 4), round(v2 * 4.33)
        return (w1, max(w1, w2))
    return None


def _parse_duration_weeks(norm_desc: str, norm_title: str) -> tuple[int | None, int | None]:
    combined = f"{norm_title}\n{norm_desc}"
    m = _EXPLICIT_DURATION_RE.search(combined)
    if m:
        res = _convert_duration_to_weeks(m.group(1), m.group(2), m.group(3))
        if res:
            return res

    mt = _GENERIC_DURATION_RE.search(norm_title)
    if mt:
        res = _convert_duration_to_weeks(mt.group(1), mt.group(2), mt.group(3))
        if res:
            return res

    for sentence in re.split(r"[\n.;]+", norm_desc):
        if not sentence or _SKIP_DURATION_SENTENCE_RE.search(sentence):
            continue
        ms = _GENERIC_DURATION_RE.search(sentence)
        if ms:
            res = _convert_duration_to_weeks(ms.group(1), ms.group(2), ms.group(3))
            if res:
                return res
    return None, None


def _resolve_date(day: int, month: int, year_opt: int | None, ref_date: date) -> date | None:
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    if year_opt is not None and 2025 <= year_opt <= 2030:
        max_d = calendar.monthrange(year_opt, month)[1]
        return date(year_opt, month, min(day, max_d))
    year = ref_date.year
    max_d = calendar.monthrange(year, month)[1]
    cand = date(year, month, min(day, max_d))
    if cand < ref_date - timedelta(days=35):
        year += 1
        max_d = calendar.monthrange(year, month)[1]
        cand = date(year, month, min(day, max_d))
    return cand


def _parse_numeric_date_groups(d_s: str, m_s: str, y_raw: str | None, ref_date: date) -> date | None:
    y_opt = (2000 + int(y_raw)) if (y_raw and len(y_raw) == 2) else (int(y_raw) if y_raw else None)
    return _resolve_date(int(d_s), int(m_s), y_opt, ref_date)


def _date_from_text_groups(qual: str | None, day_s: str | None, month_s: str, year_s: str | None, ref_date: date) -> date | None:
    month = _MONTH_MAP.get(month_s)
    if not month:
        return None
    if day_s:
        day = int(day_s)
    elif qual == "fin":
        day = 25 if month == 2 else 27
    elif qual == "mi":
        day = 15
    else:
        day = 1
    year_opt = int(year_s) if year_s else None
    return _resolve_date(day, month, year_opt, ref_date)


def _date_from_end_text_groups(
    qual: str | None,
    day_s: str | None,
    month_s: str,
    year_s: str | None,
    ref_date: date,
    start_dt: date | None = None,
) -> date | None:
    month = _MONTH_MAP.get(month_s)
    if not month:
        return None
    year_opt = int(year_s) if year_s else None
    if year_opt is None and start_dt is not None:
        year_opt = start_dt.year if month >= start_dt.month else start_dt.year + 1
    if day_s:
        day = int(day_s)
    elif qual == "debut":
        day = 1
    elif qual == "fin":
        base = _resolve_date(1, month, year_opt, ref_date)
        if not base:
            return None
        day = calendar.monthrange(base.year, month)[1]
    else:
        day = 15
    return _resolve_date(day, month, year_opt, ref_date)


def _infer_pair_start_year(m1: int | None, m2: int | None, y1_s: str | None, y2_s: str | None) -> str | None:
    if y1_s or not (y2_s and m1 and m2):
        return y1_s
    return str(int(y2_s) if m1 <= m2 else int(y2_s) - 1)


def _strip_pub_metadata(text: str) -> str:
    cleaned = re.sub(
        r"date\s+de\s+publication\s*:\s*(?:[a-z]+\s+\d{1,2},?\s+\d{4}(?:,?\s*\d{1,2}:\d{2}\s*(?:am|pm)?)?|\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{1,2}\s+[a-z]+\s+\d{4}|[^\n]{0,28})",
        " ",
        text,
    )
    return re.sub(
        r"publi[e]e?\s+le\s*:?\s*(?:\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{1,2}\s+[a-z]+\s+\d{4}|[^\n]{0,20})",
        " ",
        cleaned,
    )


def _parse_stage_start_date(norm_desc: str, norm_title: str, ref_date: date) -> date | None:
    clean_text = _strip_pub_metadata(f"{norm_title}\n{norm_desc}")

    mw = _FLEX_WINDOW_RE.search(clean_text)
    if mw:
        # Upper bound reflects the latest flexible start the employer accepts.
        return _date_from_text_groups(mw.group(5), mw.group(6), mw.group(7), mw.group(8), ref_date)

    mrn = _RANGE_NUM_RE.search(clean_text)
    if mrn:
        y1_s = _infer_pair_start_year(int(mrn.group(2)), int(mrn.group(5)), mrn.group(3), mrn.group(6))
        res = _parse_numeric_date_groups(mrn.group(1), mrn.group(2), y1_s, ref_date)
        if res:
            return res

    mrt = _RANGE_TEXT_RE.search(clean_text)
    if mrt:
        y1_s = _infer_pair_start_year(_MONTH_MAP.get(mrt.group(3)), _MONTH_MAP.get(mrt.group(7)), mrt.group(4), mrt.group(8))
        return _date_from_text_groups(mrt.group(1), mrt.group(2), mrt.group(3), y1_s, ref_date)

    mn = _TRIGGER_NUM_DATE_RE.search(clean_text)
    if mn:
        res = _parse_numeric_date_groups(mn.group(1), mn.group(2), mn.group(3), ref_date)
        if res:
            return res

    mt = _TRIGGER_TEXT_DATE_RE.search(clean_text)
    if mt:
        return _date_from_text_groups(mt.group(1), mt.group(2), mt.group(3), mt.group(4), ref_date)

    mp = _PERIOD_RANGE_RE.search(clean_text)
    if mp:
        y1_s = _infer_pair_start_year(_MONTH_MAP.get(mp.group(3)), _MONTH_MAP.get(mp.group(7)), mp.group(4), mp.group(8))
        return _date_from_text_groups(mp.group(1), mp.group(2), mp.group(3), y1_s, ref_date)

    ms = _SUMMER_RE.search(clean_text)
    if ms:
        y_opt = int(ms.group(1)) if ms.group(1) else None
        return _resolve_date(1, 6, y_opt, ref_date)
    return None


def _parse_stage_end_date(
    norm_desc: str,
    norm_title: str,
    ref_date: date,
    start_dt: date | None,
) -> date | None:
    clean_text = _strip_pub_metadata(f"{norm_title}\n{norm_desc}")
    clean_text = _FLEX_WINDOW_RE.sub(" ", clean_text)

    mrn = _RANGE_NUM_RE.search(clean_text)
    if mrn:
        res = _parse_numeric_date_groups(mrn.group(4), mrn.group(5), mrn.group(6), ref_date)
        if res:
            return res

    mrt = _RANGE_TEXT_RE.search(clean_text)
    if mrt:
        return _date_from_end_text_groups(mrt.group(5), mrt.group(6), mrt.group(7), mrt.group(8), ref_date, start_dt)

    mp = _PERIOD_RANGE_RE.search(clean_text)
    if mp:
        return _date_from_end_text_groups(mp.group(5), mp.group(6), mp.group(7), mp.group(8), ref_date, start_dt)

    men = _END_TRIGGER_NUM_RE.search(clean_text)
    if men:
        res = _parse_numeric_date_groups(men.group(1), men.group(2), men.group(3), ref_date)
        if res:
            return res

    met = _END_TRIGGER_TEXT_RE.search(clean_text)
    if met:
        return _date_from_end_text_groups(met.group(1), met.group(2), met.group(3), met.group(4), ref_date, start_dt)

    if _END_RENTREE_RE.search(clean_text):
        return _resolve_date(1, 9, None, ref_date)
    return None


def extract_stage_timing(
    title: str,
    description: str | None,
    date_publication: date | None = None,
) -> tuple[int | None, int | None, date | None, date | None]:
    """Extract normalized stage duration range (weeks), start date, and end date."""
    norm_title = _norm_stage_text(title)
    norm_desc = _norm_stage_text(description)
    ref_date = date_publication or date.today()
    dmin, dmax = _parse_duration_weeks(norm_desc, norm_title)
    start_dt = _parse_stage_start_date(norm_desc, norm_title, ref_date)
    end_dt = _parse_stage_end_date(norm_desc, norm_title, ref_date, start_dt)
    return dmin, dmax, start_dt, end_dt

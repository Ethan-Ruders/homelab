"""Tests du code partagé entre Career Radar et le Radar Stages GPSE (sans réseau)."""
from datetime import date

import httpx

from radar_common.http import request_with_retry, sanitize_error
from radar_common.sources import adzuna, smartrecruiters
from radar_common.stage_timing import extract_stage_timing
from radar_common.text import clean_html, norm, parse_date


def test_text_helpers():
    assert norm("Sécurité  réseau") == " SECURITE RESEAU "
    assert clean_html("<p>Bonjour&nbsp;<b>toi</b></p><br>fin") == "Bonjour\xa0 toi \nfin"
    assert parse_date("2026-12-13T08:00:00Z") == date(2026, 12, 13)
    assert parse_date("13/12/2026") is None


def test_sanitize_error_masks_secrets():
    msg = sanitize_error("GET https://x/?app_id=abc&app_key=s3cr3t&client_secret=zz&what=stage")
    assert "abc" not in msg and "s3cr3t" not in msg and "zz" not in msg and "what=stage" in msg


def test_stage_timing_duration_and_dates():
    dmin, dmax, start, end = extract_stage_timing(
        "Stage cybersécurité", "Stage de 10 à 12 semaines à partir du 2 juin 2027.", date(2026, 12, 1)
    )
    assert (dmin, dmax) == (10, 12)
    assert start == date(2027, 6, 2)
    dmin, dmax, start, end = extract_stage_timing("Stage 6 mois", "Durée : 6 mois, début février 2027", date(2026, 12, 1))
    assert dmin and dmin >= 24
    assert start is not None and start.month == 2


def test_request_with_retry_retries_on_429():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(429 if calls["n"] < 3 else 200, json={"ok": True})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        r = request_with_retry(c, "GET", "https://example.test/", backoff_base=0)
    assert r.status_code == 200 and calls["n"] == 3


def test_adzuna_iter_postings(monkeypatch):
    monkeypatch.setenv("ADZUNA_APP_ID", "id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "key")
    seen_pages = []

    def handler(request):
        seen_pages.append(request.url.path.rsplit("/", 1)[1])
        results = [
            {"id": 1, "title": "Stage SOC", "redirect_url": "https://a/1", "description": "<b>SOC</b>",
             "company": {"display_name": "Acme"}, "location": {"display_name": "Brest"}, "latitude": 48.4, "longitude": -4.5,
             "created": "2026-12-01T10:00:00Z"},
            {"id": 1, "title": "doublon", "redirect_url": "https://a/1"},
            {"id": 2, "title": "", "redirect_url": "https://a/2"},
        ]
        return httpx.Response(200, json={"results": results})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        out = list(adzuna.iter_postings(c, [{"where": "Brest", "what": "stage"}], pages=2, pause=0))
    assert len(out) == 1
    p = out[0]
    assert (p.id, p.company, p.description, p.lat, p.date_publication) == ("1", "Acme", "SOC", 48.4, date(2026, 12, 1))
    assert seen_pages == ["1"]  # moins de 50 résultats : pas de page 2


def test_adzuna_without_credentials(monkeypatch):
    monkeypatch.delenv("ADZUNA_APP_ID", raising=False)
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))) as c:
        assert list(adzuna.iter_postings(c, [{"where": "Brest"}])) == []


def test_request_with_retry_respects_retry_after(monkeypatch):
    sleeps = []
    calls = {"n": 0}
    monkeypatch.setattr("radar_common.http.time.sleep", lambda s: sleeps.append(s))

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503, headers={"Retry-After": "5"})
        return httpx.Response(200, json={"ok": True})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        r = request_with_retry(c, "GET", "https://example.test/", backoff_base=1.0)
    assert r.status_code == 200 and sleeps == [5.0]


def test_adzuna_tolerates_partial_503(monkeypatch):
    monkeypatch.setenv("ADZUNA_APP_ID", "id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "key")

    def handler(request):
        if request.url.params.get("where") == "Brest":
            return httpx.Response(503)
        return httpx.Response(200, json={"results": [
            {"id": 99, "title": "Stage cyber", "redirect_url": "https://a/99",
             "description": "SOC", "company": {"display_name": "Acme"}, "location": {"display_name": "Rennes"}},
        ]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        out = list(adzuna.iter_postings(
            c, [{"where": "Brest"}, {"where": "Rennes"}], pause=0, retries=2, backoff_base=0,
        ))
    assert [p.id for p in out] == ["99"]


def test_adzuna_raises_when_all_queries_fail(monkeypatch):
    import pytest

    monkeypatch.setenv("ADZUNA_APP_ID", "id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "key")
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503))) as c:
        with pytest.raises(httpx.HTTPStatusError):
            list(adzuna.iter_postings(
                c, [{"where": "Brest"}, {"where": "Rennes"}], pause=0, retries=2, backoff_base=0,
            ))


def test_adzuna_raises_immediately_on_401(monkeypatch):
    import pytest

    monkeypatch.setenv("ADZUNA_APP_ID", "id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "key")
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(401)

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        with pytest.raises(httpx.HTTPStatusError):
            list(adzuna.iter_postings(
                c, [{"where": "Brest"}, {"where": "Rennes"}], pause=0, retries=2, backoff_base=0,
            ))
    assert calls["n"] == 1


def test_smartrecruiters_keep_and_detail():
    detail_calls = []

    def handler(request):
        if request.url.path.endswith("/postings"):
            return httpx.Response(200, json={"content": [
                {"id": "A", "name": "Stage cyber", "location": {"city": "Brest", "latitude": "48.4", "longitude": "-4.5"},
                 "typeOfEmployment": {"id": "intern"}, "releasedDate": "2026-12-02T00:00:00Z"},
                {"id": "B", "name": "CDI senior", "location": {"city": "Brest"}},
            ]})
        detail_calls.append(request.url.path)
        return httpx.Response(200, json={"postingUrl": "https://jobs/A", "jobAd": {"sections": {
            "jobDescription": {"text": "<p>Pentest</p>"}, "qualifications": {"text": "Linux"}}}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        out = list(smartrecruiters.iter_postings(c, "SopraSteria1", ["Brest", "Brest"], keep=lambda p: "Stage" in p.title))
    assert [p.id for p in out] == ["A"]
    assert out[0].description.split() == ["Pentest", "Linux"] and out[0].url == "https://jobs/A"
    assert out[0].raw_types.startswith("intern") and out[0].lat == 48.4
    assert len(detail_calls) == 1

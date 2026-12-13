"""Tests rapides du Radar Stages GPSE après passage au code partagé (sans base ni réseau)."""
import httpx

from app import offers_collect as oc


def test_reexports_from_radar_common():
    assert oc._norm("é") == " E "
    assert callable(oc.extract_stage_timing) and callable(oc._sanitize_error)


def test_adzuna_filters_on_gpse_rules(monkeypatch):
    monkeypatch.setenv("ADZUNA_APP_ID", "id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "key")
    monkeypatch.setattr(oc, "_ADZUNA_QUERIES", [{"_page": 1, "where": "Brest", "what": "stage"}])
    monkeypatch.setattr(oc, "_detect_zone_and_trajet", lambda lon, lat, loc, zones: ("plouedern", "<=20min"))
    results = [
        {"id": 1, "title": "Stage électronique embarquée", "redirect_url": "https://a/1", "description": "FPGA, capteurs",
         "company": {"display_name": "Thales"}, "location": {"display_name": "Brest"}},
        {"id": 2, "title": "Stage comptabilité", "redirect_url": "https://a/2", "description": "bilan",
         "company": {"display_name": "X"}, "location": {"display_name": "Brest"}},
    ]
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"results": results}))) as c:
        monkeypatch.setattr("radar_common.sources.adzuna.time.sleep", lambda s: None)
        out = oc._collect_adzuna(c, {})
    assert [o["external_id"] for o in out] == ["1"]
    assert out[0]["type_contrat"] == "stage" and out[0]["zone"] == "plouedern"

"""Tests unitaires Career Radar v2 (sans base de données).

Lancer : docker run --rm -v "$PWD/tests:/app/tests:ro" -e CARRIERE_DB_PASSWORD=x \
  --entrypoint sh homelab-carriere:local -c "pip install -q --user pytest && python -m pytest -q tests"
"""
from datetime import date

from fastapi.testclient import TestClient

from app import extras, settings
from app.main import app
from app.offers_collect import _sanitize_error


def test_fill_template_keeps_unknown_placeholders():
    out = extras._fill_template("Bonjour {entreprise}, {inconnu}", {"entreprise": "Thales"})
    assert out == "Bonjour Thales, {inconnu}"


def test_assemble_lettre_has_three_body_paragraphs_in_order():
    parts = {
        "objet": "Candidature à un stage",
        "paragraphe_motivation": "MOTIVATION.",
        "paragraphe_competences": "COMPETENCES.",
        "paragraphe_qualites": "QUALITES.",
        "conclusion": "CONCLUSION.",
    }
    txt = extras.assemble_lettre({"entete": "Ethan Ruders"}, {"entreprise": "Ekinops", "lieu": "Lannion"}, parts)
    body = txt.split("Madame, Monsieur,")[1]
    assert body.index("MOTIVATION") < body.index("COMPETENCES") < body.index("QUALITES") < body.index("CONCLUSION")
    assert "Objet : Candidature à un stage" in txt
    assert txt.strip().endswith("Ethan Ruders")


def test_lettre_prompt_enforces_structure():
    p = extras.build_lettre_prompt({"cv_texte": "CV"}, {"entreprise": "X"}, "insister sur la cyber")
    assert "exactement 3 paragraphes" in p
    assert "paragraphe_motivation" in p and "paragraphe_competences" in p and "paragraphe_qualites" in p
    assert "insister sur la cyber" in p


def test_settings_coercion():
    assert settings._coerce("stage_duree_min", "9") == 9
    assert settings._coerce("stage_debut_min", "2027-06-01") == "2027-06-01"
    assert settings.stage_window(settings.DEFAULTS)[2] == date(2027, 5, 27)


def test_sanitize_error_masks_keys():
    msg = _sanitize_error(Exception("GET https://api/?app_id=abc&app_key=secret123&x=1"))
    assert "secret123" not in msg and "abc" not in msg


def test_internal_routes_hidden_behind_proxy():
    c = TestClient(app)
    r = c.get("/api/internal/check-apis", headers={"X-Forwarded-For": "1.2.3.4", "X-API-Key": "x"})
    assert r.status_code == 404
    r = c.get("/api/internal/check-apis", headers={"Host": "carriere.homelab.lan"})
    assert r.status_code == 404


def test_cross_site_write_rejected():
    c = TestClient(app)
    r = c.patch("/api/offres/1", json={"statut": "À voir"}, headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    r = c.post("/api/offres", json={}, headers={"Origin": "https://evil.example", "Host": "carriere.homelab.lan"})
    assert r.status_code == 403


def test_invalid_statut_rejected_before_db():
    c = TestClient(app)
    r = c.patch("/api/offres/1", json={"statut": "Ignoré"})
    assert r.status_code == 422


def test_static_icons_served():
    c = TestClient(app)
    assert c.get("/manifest.webmanifest").status_code == 200
    assert c.get("/apple-touch-icon.png").headers["content-type"] == "image/png"


def test_collect_job_runs_in_background(monkeypatch):
    import time as _t

    from app import main

    monkeypatch.setenv("CARRIERE_INTERNAL_API_KEY", "k")

    def fake_run(trigger):
        _t.sleep(0.3)
        return {"collect_id": 42, "run_summary": {"total_upserted": 3}, "unscored_offers": [], "pending_to_notify": [],
                "scoring_context": {}}

    monkeypatch.setattr(main, "_run_collect_offers", fake_run)
    main._collect_jobs.clear()
    c = TestClient(app)
    r1 = c.post("/api/internal/collect-offers?mode=async", headers={"X-API-Key": "k"})
    r2 = c.post("/api/internal/collect-offers?mode=async", headers={"X-API-Key": "k"})
    assert r1.status_code == 202 and r1.json()["status"] == "running"
    assert r2.json()["job_id"] == r1.json()["job_id"]  # une seule collecte à la fois
    jid = r1.json()["job_id"]
    for _ in range(50):
        st = c.get(f"/api/internal/collect-offers/{jid}", headers={"X-API-Key": "k"}).json()
        if st["status"] != "running":
            break
        _t.sleep(0.05)
    assert st["status"] == "success" and st["collect_id"] == 42 and "unscored_offers" in st
    ui = c.get(f"/api/ui/collect-offers/{jid}").json()
    assert ui["run_summary"]["total_upserted"] == 3 and "unscored_offers" not in ui
    assert c.get("/api/ui/collect-offers/inconnu").status_code == 404
    # le mode synchrone (compatibilité) renvoie directement le résultat
    assert c.post("/api/internal/collect-offers", headers={"X-API-Key": "k"}).json()["collect_id"] == 42


def test_collect_job_error_is_reported(monkeypatch):
    from app import main

    monkeypatch.setenv("CARRIERE_INTERNAL_API_KEY", "k")
    monkeypatch.setattr(main, "_run_collect_offers", lambda t: (_ for _ in ()).throw(RuntimeError("boom app_key=zz")))
    main._collect_jobs.clear()
    c = TestClient(app)
    r = c.post("/api/internal/collect-offers", headers={"X-API-Key": "k"})
    assert r.status_code == 500 and "zz" not in r.text


def test_lba_recruiter_filter():
    from app.companies_sync import _lba_recruiter_is_relevant

    assert _lba_recruiter_is_relevant("NOKIA NETWORKS FRANCE", "26.30Z", "0-0")  # taille inconnue ≠ micro
    assert _lba_recruiter_is_relevant("RTE RESEAU DE TRANSPORT D ELECTRICITE", "35.12Z", "0-0")
    assert not _lba_recruiter_is_relevant("PETITE SARL", "62.01Z", "1-2")
    assert not _lba_recruiter_is_relevant("BUREAU VALLEE", "46.66Z", "20-49")
    assert not _lba_recruiter_is_relevant("DARTY", "95.22Z", "50-99")
    assert not _lba_recruiter_is_relevant("ORAJANE", "32.13Z", "0-0")
    assert _lba_recruiter_is_relevant("SNCF RESEAU", "52.21Z", "20-49")

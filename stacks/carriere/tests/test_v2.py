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
